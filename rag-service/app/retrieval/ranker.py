from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone

from app.ingestion.chunker import ChunkRecord
from app.retrieval.embeddings import extract_char_ngrams, tokenize_mixed
from app.retrieval.vector_store import RetrievalHit

logger = logging.getLogger(__name__)

NUM_ENTITY_RE = re.compile(r"\d+(?:\.\d+)?%?")


@dataclass
class RankedCandidate:
    chunk: ChunkRecord
    dense_score: float = 0.0
    bm25_score: float = 0.0
    dense_rank: int | None = None
    bm25_rank: int | None = None
    rrf_score: float = 0.0
    coarse_score: float = 0.0
    rerank_score: float = 0.0
    final_score: float = 0.0


def _parse_iso_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            return None


def rrf_fuse(
    dense_hits: list[RetrievalHit],
    bm25_hits: list[RetrievalHit],
    *,
    rrf_k: int = 60,
    w_dense: float = 1.0,
    w_bm25: float = 1.05,
) -> list[RankedCandidate]:
    """Reciprocal Rank Fusion: score = sum(weight / (k + rank))."""
    merged: dict[str, RankedCandidate] = {}

    for hit in dense_hits:
        cid = hit.chunk.chunk_id
        cand = merged.get(cid)
        if cand is None:
            cand = RankedCandidate(chunk=hit.chunk)
            merged[cid] = cand
        cand.dense_score = max(cand.dense_score, hit.score)
        cand.dense_rank = hit.rank
        cand.rrf_score += w_dense / (rrf_k + hit.rank)

    for hit in bm25_hits:
        cid = hit.chunk.chunk_id
        cand = merged.get(cid)
        if cand is None:
            cand = RankedCandidate(chunk=hit.chunk)
            merged[cid] = cand
        cand.bm25_score = max(cand.bm25_score, hit.score)
        cand.bm25_rank = hit.rank
        cand.rrf_score += w_bm25 / (rrf_k + hit.rank)

    result = sorted(merged.values(), key=lambda c: c.rrf_score, reverse=True)
    for c in result:
        c.final_score = c.rrf_score
    return result


def coarse_rank(
    question: str,
    candidates: list[RankedCandidate],
    *,
    top_n: int = 16,
    today: date | None = None,
) -> list[RankedCandidate]:
    """
    Rule-based metadata coarse ranking stage:
    - Normalized RRF base score
    - Heading / title match boost
    - Effective date window (active policy bonus, expired document penalty)
    - Authority weight (`priority`)
    - Query lexical coverage ratio
    """
    if not candidates:
        return []

    ref_date = today or datetime.now(timezone.utc).date()
    q_tokens = set(tokenize_mixed(question))
    q_clean = question.strip().lower()
    max_rrf = max(c.rrf_score for c in candidates) or 1.0

    for cand in candidates:
        norm_rrf = cand.rrf_score / max_rrf

        # 1. Title & heading match boost
        heading_text = f"{cand.chunk.title} {cand.chunk.section_path}".lower()
        heading_tokens = set(tokenize_mixed(heading_text))
        heading_overlap = (
            len(q_tokens & heading_tokens) / max(1, len(q_tokens))
            if q_tokens
            else 0.0
        )
        exact_heading_bonus = 0.08 if (len(q_clean) >= 4 and q_clean in heading_text) else 0.0

        # 2. Query lexical coverage over chunk text
        chunk_tokens = set(tokenize_mixed(cand.chunk.raw_text)) | heading_tokens
        lexical_coverage = (
            len(q_tokens & chunk_tokens) / max(1, len(q_tokens))
            if q_tokens
            else 0.0
        )

        # 3. Effective date window & recency
        eff_from = _parse_iso_date(cand.chunk.effective_from)
        eff_to = _parse_iso_date(cand.chunk.effective_to)
        timeliness_adj = 0.0
        if eff_to is not None and ref_date > eff_to:
            # Expired policy penalized strongly
            timeliness_adj = -0.18
        elif eff_from is not None and ref_date < eff_from:
            # Future not-yet-effective policy penalized slightly
            timeliness_adj = -0.08
        elif eff_from is not None or eff_to is not None:
            # Currently valid versioned policy gets bonus
            timeliness_adj = 0.05

        updated = _parse_iso_date(cand.chunk.updated_at)
        if updated is not None:
            age_days = max(0, (ref_date - updated).days)
            # Gentle recency decay up to +0.04 for docs updated within last 180 days
            timeliness_adj += 0.04 * math.exp(-age_days / 180.0)

        # 4. Authority weight (priority 1.0 is neutral; >1.0 authoritative SOP/policy)
        authority_adj = max(-0.08, min(0.14, (cand.chunk.priority - 1.0) * 0.07))

        cand.coarse_score = max(
            0.0,
            0.52 * norm_rrf
            + 0.22 * lexical_coverage
            + 0.14 * heading_overlap
            + exact_heading_bonus
            + timeliness_adj
            + authority_adj,
        )
        cand.final_score = cand.coarse_score

    ranked = sorted(candidates, key=lambda c: c.coarse_score, reverse=True)
    return ranked[:top_n]


def _sigmoid(x: float) -> float:
    x = max(-20.0, min(20.0, x))
    return 1.0 / (1.0 + math.exp(-x))


class CrossEncoderReranker:
    """
    Fine-grained Cross-Encoder reranking stage:
    - `bge`: loads `BAAI/bge-reranker-base` and applies calibrated sigmoid normalization.
    - `local`: deterministic cross-interaction feature scorer (exact phrase match,
      IDF-weighted token overlap, character bigram alignment, heading interaction,
      numeric/code anchor match, dense cosine signal) calibrated via sigmoid.
    """

    def __init__(self, backend: str = "local", model_name: str = "BAAI/bge-reranker-base") -> None:
        self.backend = backend
        self.model_name = model_name
        self._cross_encoder = None
        if backend == "bge":
            try:
                from sentence_transformers import CrossEncoder

                logger.info("Loading Cross-Encoder reranker: %s", model_name)
                self._cross_encoder = CrossEncoder(model_name)
            except Exception as exc:  # pragma: no cover
                logger.warning("Failed to load BGE reranker (%s); using local cross-scorer", exc)
                self.backend = "local"

    def _local_pair_score(self, question: str, cand: RankedCandidate) -> float:
        q_tokens = tokenize_mixed(question)
        q_set = set(q_tokens)
        body_text = cand.chunk.raw_text
        full_text = f"{cand.chunk.title} {cand.chunk.section_path} {body_text}"
        c_tokens = tokenize_mixed(full_text)
        c_set = set(c_tokens)

        if not q_set or not c_set:
            return 0.05

        # Token recall & weighted precision (longer/technical tokens carry higher weight)
        overlap = q_set & c_set
        q_weight_total = sum(1.5 if len(t) >= 2 else 0.7 for t in q_set)
        hit_weight = sum(1.5 if len(t) >= 2 else 0.7 for t in overlap)
        weighted_recall = hit_weight / max(1e-6, q_weight_total)

        # Heading / section title relevance
        h_set = set(tokenize_mixed(f"{cand.chunk.title} {cand.chunk.section_path}"))
        heading_recall = len(q_set & h_set) / max(1, len(q_set))

        # Character 2-gram alignment (resilient to Chinese compound segmentation)
        q_grams = set(extract_char_ngrams(question, 2, 2))
        c_grams = set(extract_char_ngrams(full_text, 2, 2))
        bigram_recall = len(q_grams & c_grams) / max(1, len(q_grams)) if q_grams else 0.0

        # Exact substring / technical code / number anchor bonus
        q_nums = set(NUM_ENTITY_RE.findall(question))
        c_nums = set(NUM_ENTITY_RE.findall(full_text))
        num_match = (len(q_nums & c_nums) / len(q_nums)) if q_nums else 0.0

        # Check multi-character content phrases from query appearing verbatim in body
        long_terms = [t for t in q_set if len(t) >= 2]
        body_lower = body_text.lower()
        verbatim_hits = sum(1 for t in long_terms if t in body_lower) / max(1, len(long_terms))

        # Combine cross-interaction features + dense similarity into calibrated logit
        dense_sig = max(0.0, min(1.0, cand.dense_score))
        bm25_sig = min(1.0, cand.bm25_score / 10.0) if cand.bm25_score > 0 else 0.0

        raw_signal = (
            2.9 * weighted_recall
            + 1.6 * verbatim_hits
            + 1.3 * bigram_recall
            + 0.9 * heading_recall
            + 0.9 * dense_sig
            + 0.6 * bm25_sig
            + 0.5 * num_match
            - 2.65
        )
        return _sigmoid(raw_signal)

    def rerank(
        self,
        question: str,
        candidates: list[RankedCandidate],
        *,
        top_k: int = 5,
    ) -> list[RankedCandidate]:
        if not candidates:
            return []

        if self._cross_encoder is not None:
            pairs = [(question, c.chunk.text) for c in candidates]
            raw_logits = self._cross_encoder.predict(pairs)
            for cand, logit in zip(candidates, raw_logits):
                cand.rerank_score = _sigmoid(float(logit))
                # Blend calibrated cross-encoder score with coarse metadata signal
                cand.final_score = 0.82 * cand.rerank_score + 0.18 * min(1.0, cand.coarse_score)
        else:
            for cand in candidates:
                cand.rerank_score = self._local_pair_score(question, cand)
                # Blend fine cross-scorer with metadata coarse score (authority & recency)
                cand.final_score = 0.84 * cand.rerank_score + 0.16 * min(1.0, cand.coarse_score)

        candidates.sort(key=lambda c: c.final_score, reverse=True)
        return candidates[:top_k]
