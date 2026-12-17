from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from typing import Any

from app.cache.semantic_cache import SemanticCache
from app.config import Settings
from app.ingestion.version_manager import VersionManager
from app.retrieval.bm25_store import BaseBM25Store
from app.retrieval.embeddings import BaseEmbedder, tokenize_mixed
from app.retrieval.ranker import (
    CrossEncoderReranker,
    RankedCandidate,
    coarse_rank,
    rrf_fuse,
)
from app.retrieval.vector_store import BaseVectorStore
from app.schemas import (
    AclContext,
    Citation,
    CitationScoreBreakdown,
    QueryRequest,
    QueryResponse,
    QueryTrace,
    StageLatenciesMs,
)

logger = logging.getLogger(__name__)

SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；\n])")


class RagPipeline:
    """
    Full-chain Multi-Tenant RAG Orchestrator:
      Version/Canary Routing -> Semantic Cache -> Native ACL Dual Recall (Vector + BM25)
      -> RRF Fusion -> Rule-Based Metadata Coarse Rank -> Cross-Encoder Rerank
      -> Dynamic Confidence Gating -> Grounded Citation Generation -> Trace & Telemetry.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        embedder: BaseEmbedder,
        vector_store: BaseVectorStore,
        bm25_store: BaseBM25Store,
        reranker: CrossEncoderReranker,
        version_manager: VersionManager,
        semantic_cache: SemanticCache,
    ) -> None:
        self.settings = settings
        self.embedder = embedder
        self.vector_store = vector_store
        self.bm25_store = bm25_store
        self.reranker = reranker
        self.version_manager = version_manager
        self.semantic_cache = semantic_cache

        self._metrics_lock = threading.RLock()
        self._recent_latencies: deque[float] = deque(maxlen=500)
        self._recent_retrieval_latencies: deque[float] = deque(maxlen=500)
        self._total_queries = 0
        self._cache_hits = 0
        self._refusals = 0

    def compute_dynamic_threshold(
        self,
        question: str,
        ranked: list[RankedCandidate],
    ) -> tuple[float, float]:
        """
        Compute dynamic confidence threshold using:
          - Base threshold
          - Score gap (top1 - top2)
          - Evidence density (fraction of candidates clearing soft confidence)
          - Query length & specificity
        Returns `(top_confidence, dynamic_threshold)`.
        """
        base = self.settings.confidence_base_threshold
        if not ranked:
            return 0.0, base

        top1 = float(ranked[0].final_score)
        top2 = float(ranked[1].final_score) if len(ranked) > 1 else 0.0
        gap = max(0.0, top1 - top2)

        q_tokens = tokenize_mixed(question)
        # Evidence density across returned candidates
        strong_count = sum(1 for c in ranked if c.final_score >= base * 0.78)
        density = strong_count / max(1, len(ranked))

        # Margin bonus: clear dominant hit slightly eases threshold
        margin_adj = -0.045 if gap >= 0.12 else (0.04 if (gap < 0.03 and density < 0.35) else 0.0)
        # Density adjustment: multiple corroborating chunks give confidence
        density_adj = -0.025 if density >= 0.4 else (0.045 if density == 0.0 else 0.0)
        # Query length adjustment: ultra-short queries require stricter grounding
        length_adj = 0.045 if len(question.strip()) <= 5 or len(q_tokens) <= 1 else (-0.015 if len(q_tokens) >= 5 else 0.0)

        dynamic_t = max(0.38, min(0.75, base + margin_adj + density_adj + length_adj))

        # Lexical & entity grounding guard: if a specific query's core terms are mostly absent
        # from the top evidence (e.g., partial-keyword trap on out-of-scope entities), tighten gate.
        if len(q_tokens) >= 2:
            top_text = f"{ranked[0].chunk.title} {ranked[0].chunk.section_path} {ranked[0].chunk.raw_text}"
            top_toks = set(tokenize_mixed(top_text))
            unique_q = [t for t in set(q_tokens) if len(t) >= 2] or list(set(q_tokens))
            overlap_ratio = len(set(unique_q) & top_toks) / max(1, len(unique_q))
            if overlap_ratio < 0.18:
                dynamic_t = max(dynamic_t, 0.72)
            elif overlap_ratio < 0.34:
                dynamic_t = max(dynamic_t, min(0.68, base + 0.12))
            elif overlap_ratio < 0.45 and len(unique_q) >= 6:
                dynamic_t = max(dynamic_t, min(0.62, base + 0.11))

        return round(top1, 4), round(dynamic_t, 4)

    def _build_citations(self, selected: list[RankedCandidate]) -> list[Citation]:
        citations: list[Citation] = []
        for idx, cand in enumerate(selected, start=1):
            c = cand.chunk
            quote = c.raw_text.strip()
            if len(quote) > 520:
                quote = quote[:517].rstrip() + "..."
            citations.append(
                Citation(
                    index=idx,
                    doc_id=c.doc_id,
                    chunk_id=c.chunk_id,
                    source=c.source,
                    title=c.title,
                    section_path=c.section_path,
                    page=c.page,
                    lines=[c.line_start, c.line_end],
                    char_range=[c.char_start, c.char_end],
                    quote=quote,
                    scores=CitationScoreBreakdown(
                        dense=round(cand.dense_score, 4),
                        bm25=round(cand.bm25_score, 4),
                        rrf=round(cand.rrf_score, 4),
                        coarse=round(cand.coarse_score, 4),
                        rerank=round(cand.rerank_score, 4),
                        final=round(cand.final_score, 4),
                    ),
                )
            )
        return citations

    def _call_llm(self, messages: list[dict[str, str]]) -> str | None:
        if not self.settings.llm_api_key:
            return None
        try:
            from openai import OpenAI

            client = OpenAI(
                api_key=self.settings.llm_api_key,
                base_url=self.settings.llm_base_url,
                timeout=self.settings.llm_timeout_seconds,
            )
            resp = client.chat.completions.create(
                model=self.settings.llm_model,
                messages=messages,  # type: ignore[arg-type]
                temperature=self.settings.llm_temperature,
            )
            content = resp.choices[0].message.content
            return content.strip() if content else None
        except Exception as exc:  # pragma: no cover
            logger.warning("LLM invocation failed (%s); falling back to grounded extractive reply", exc)
            return None

    def _synthesize_grounded_answer(
        self,
        question: str,
        citations: list[Citation],
        selected: list[RankedCandidate],
        history: list[dict[str, str]],
    ) -> str:
        # 1. Try OpenAI-compatible LLM if API key is configured
        if self.settings.llm_api_key:
            context_blocks = []
            for cit, cand in zip(citations, selected):
                context_blocks.append(
                    f"[{cit.index}] 文档: {cit.title} | 章节: {cit.section_path} | 行号: {cit.lines}\n"
                    f"{cand.chunk.raw_text}"
                )
            system_prompt = (
                "你是企业知识库智能客服助手。你必须严格依据下方提供的参考证据回答问题，"
                "禁止编造未出现在证据中的数据、金额、流程或条款。在关键结论末尾使用 [1]、[2] 标注对应引用编号。"
            )
            messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
            for turn in history[-4:]:
                messages.append({"role": turn["role"], "content": turn["content"]})
            messages.append(
                {
                    "role": "user",
                    "content": f"参考证据：\n\n" + "\n\n---\n\n".join(context_blocks) + f"\n\n用户问题：{question}",
                }
            )
            llm_reply = self._call_llm(messages)
            if llm_reply:
                return llm_reply

        # 2. Deterministic grounded extractive synthesis (0% hallucination, faithful citations)
        q_tokens = set(tokenize_mixed(question))
        q_nums = set(re.findall(r"\d+(?:\.\d+)?%?", question))
        extracted_points: list[str] = []
        used_units: set[str] = set()

        for rank_idx, (cit, cand) in enumerate(zip(citations[:3], selected[:3])):
            raw = cand.chunk.raw_text.strip()
            raw_lines = [ln.strip() for ln in raw.split("\n") if ln.strip()]
            scored_units: list[tuple[float, int, str]] = []

            unit_order = 0
            for idx_line, line in enumerate(raw_lines):
                # Skip Markdown table separator row (`| --- | --- |`)
                if line.startswith("|") and set(line.replace("|", "").replace("-", "").replace(":", "").strip()) == set():
                    continue
                if line.startswith("|"):
                    # Keep table header slightly lower than matching data rows
                    is_header = (
                        idx_line + 1 < len(raw_lines)
                        and raw_lines[idx_line + 1].startswith("|")
                        and set(raw_lines[idx_line + 1].replace("|", "").replace("-", "").replace(":", "").strip()) == set()
                    )
                    toks = set(tokenize_mixed(line))
                    overlap = len(q_tokens & toks) / max(1, len(q_tokens))
                    num_hits = sum(1 for n in q_nums if n in line)
                    score = (overlap * 0.45) if is_header else (overlap + 0.25 + 0.35 * num_hits)
                    scored_units.append((score, unit_order, line))
                    unit_order += 1
                else:
                    for sent in SENTENCE_SPLIT_RE.split(line):
                        s = sent.strip()
                        if len(s) < 5:
                            continue
                        toks = set(tokenize_mixed(s))
                        overlap = len(q_tokens & toks) / max(1, len(q_tokens))
                        num_hits = sum(1 for n in q_nums if n in s)
                        score = overlap + 0.30 * num_hits
                        scored_units.append((score, unit_order, s))
                        unit_order += 1

            # For top-1 evidence chunk, preserve up to 4 most relevant units in original reading order;
            # for corroborating chunks (rank 2-3), take top 2 relevant units.
            max_units = 4 if rank_idx == 0 else 2
            scored_units.sort(key=lambda item: item[0], reverse=True)
            picked: list[tuple[int, str]] = []
            for sc, order_i, unit in scored_units:
                if unit in used_units:
                    continue
                if len(picked) >= max_units:
                    break
                if picked and sc < (0.08 if rank_idx == 0 else 0.16):
                    continue
                used_units.add(unit)
                picked.append((order_i, unit))

            picked.sort(key=lambda item: item[0])
            chosen = [u for _, u in picked]
            if not chosen:
                chosen = [raw.replace("\n", " ")[:220].strip()]

            joined = " ".join(chosen)
            extracted_points.append(f"- {joined} [{cit.index}]")

        if not extracted_points:
            return "「未检索到有效依据」当前知识库中暂无与您问题直接匹配的条款。"

        return "根据企业知识库检索到的权威依据：\n" + "\n".join(extracted_points)

    def _generate_refusal_fallback(self, question: str) -> str:
        if self.settings.llm_api_key:
            llm_general = self._call_llm(
                [
                    {
                        "role": "system",
                        "content": (
                            "知识库未命中相关依据。请给出简明、谨慎的通用常识性参考建议，"
                            "不要编造任何具体公司内部规定，并在结尾提示联系人工客服确认。"
                        ),
                    },
                    {"role": "user", "content": question},
                ]
            )
            if llm_general:
                return llm_general
        return (
            "通用参考说明：该问题可能超出当前租户已授权的知识库范围或涉及尚未入库的最新政策。"
            "建议联系对应业务负责人或等待人工客服工单回复，以获取经审批的正式结论。"
        )

    def query(self, request: QueryRequest, *, trace_id: str) -> QueryResponse:
        t_total_start = time.perf_counter()
        lat = StageLatenciesMs()

        # Stage 0: Version & Canary routing
        index_version, canary_routed = self.version_manager.resolve_version(
            request.tenant_id,
            user_id=request.user_id,
            routing_key=trace_id,
            force_version=request.force_version,
            canary_header=request.canary_header,
        )
        acl = AclContext(
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            role=request.role,
            index_version=index_version,
        )

        # Compute query embedding once (reused by semantic cache + dense recall)
        query_vec = self.embedder.embed_query(request.question)

        # Stage 1: Semantic Cache lookup (only in full mode unless bypassed)
        t_cache_start = time.perf_counter()
        if not request.bypass_cache and request.ablation_mode == "full":
            cached_payload, match_type = self.semantic_cache.get(
                request.question, query_vec, acl
            )
            lat.cache = round((time.perf_counter() - t_cache_start) * 1000.0, 2)
            if cached_payload is not None:
                lat.total = round((time.perf_counter() - t_total_start) * 1000.0, 2)
                cached_resp = QueryResponse.model_validate(cached_payload)
                cached_resp.trace_id = trace_id
                cached_resp.trace.trace_id = trace_id
                cached_resp.trace.cache_hit = True
                cached_resp.trace.cache_match_type = match_type
                cached_resp.trace.index_version = index_version
                cached_resp.trace.canary_routed = canary_routed
                cached_resp.trace.stage_latencies_ms = lat
                self._record_metrics(lat.total, 0.0, cache_hit=True, refused=cached_resp.refused)
                return cached_resp
        else:
            lat.cache = round((time.perf_counter() - t_cache_start) * 1000.0, 2)

        # Stage 2: Native ACL Pre-Filtered Dual Recall
        dense_hits = []
        bm25_hits = []

        if request.ablation_mode != "bm25_only":
            t0 = time.perf_counter()
            dense_hits = self.vector_store.search(
                query_vec, acl, top_k=self.settings.dense_recall_k
            )
            lat.dense_recall = round((time.perf_counter() - t0) * 1000.0, 2)

        if request.ablation_mode != "dense_only":
            t0 = time.perf_counter()
            bm25_hits = self.bm25_store.search(
                request.question, acl, top_k=self.settings.bm25_recall_k
            )
            lat.bm25_recall = round((time.perf_counter() - t0) * 1000.0, 2)

        # Stage 3: Multi-stage Ranking (supports ablation modes faithfully)
        t_rrf = time.perf_counter()
        if request.ablation_mode == "dense_only":
            candidates = [
                RankedCandidate(
                    chunk=h.chunk,
                    dense_score=h.score,
                    dense_rank=h.rank,
                    final_score=max(0.0, h.score),
                )
                for h in dense_hits
            ]
            coarse_candidates = candidates[: request.top_k]
            lat.rrf_coarse = round((time.perf_counter() - t_rrf) * 1000.0, 2)
            final_candidates = coarse_candidates
        elif request.ablation_mode == "bm25_only":
            max_bm25 = max((h.score for h in bm25_hits), default=1.0) or 1.0
            candidates = [
                RankedCandidate(
                    chunk=h.chunk,
                    bm25_score=h.score,
                    bm25_rank=h.rank,
                    final_score=min(1.0, h.score / max(5.0, max_bm25)),
                )
                for h in bm25_hits
            ]
            coarse_candidates = candidates[: request.top_k]
            lat.rrf_coarse = round((time.perf_counter() - t_rrf) * 1000.0, 2)
            final_candidates = coarse_candidates
        elif request.ablation_mode == "hybrid_rrf":
            fused = rrf_fuse(
                dense_hits,
                bm25_hits,
                rrf_k=self.settings.rrf_k,
                w_dense=self.settings.rrf_dense_weight,
                w_bm25=self.settings.rrf_bm25_weight,
            )
            # Normalize RRF for display without metadata coarse ranking or reranking
            max_rrf = max((c.rrf_score for c in fused), default=1.0) or 1.0
            for c in fused:
                c.final_score = round(c.rrf_score / max_rrf * 0.65, 4)
            coarse_candidates = fused[: request.top_k]
            lat.rrf_coarse = round((time.perf_counter() - t_rrf) * 1000.0, 2)
            final_candidates = coarse_candidates
        else:
            fused = rrf_fuse(
                dense_hits,
                bm25_hits,
                rrf_k=self.settings.rrf_k,
                w_dense=self.settings.rrf_dense_weight,
                w_bm25=self.settings.rrf_bm25_weight,
            )
            coarse_candidates = coarse_rank(
                request.question,
                fused,
                top_n=max(self.settings.coarse_top_n, request.top_k * 2),
            )
            lat.rrf_coarse = round((time.perf_counter() - t_rrf) * 1000.0, 2)

            t_rerank = time.perf_counter()
            final_candidates = self.reranker.rerank(
                request.question,
                coarse_candidates,
                top_k=request.top_k,
            )
            lat.rerank = round((time.perf_counter() - t_rerank) * 1000.0, 2)

        # Stage 4: Dynamic Confidence Gating (active in full mode; uncalibrated naive cutoff in ablation baselines)
        if request.ablation_mode == "full":
            top_confidence, dynamic_threshold = self.compute_dynamic_threshold(
                request.question, final_candidates
            )
            should_refuse = (not final_candidates) or (top_confidence < dynamic_threshold)
        else:
            top_confidence = round(final_candidates[0].final_score, 4) if final_candidates else 0.0
            dynamic_threshold = 0.05
            should_refuse = (not final_candidates) or (top_confidence < dynamic_threshold)

        # Stage 5: Answer Generation or Anti-Hallucination Refusal
        t_gen = time.perf_counter()
        if should_refuse:
            refusal_reason = (
                f"最高证据置信度 ({top_confidence:.3f}) 低于动态拒答阈值 ({dynamic_threshold:.3f})"
                if final_candidates
                else "当前权限范围内未命中任何候选文档切片"
            )
            general_fallback = self._generate_refusal_fallback(request.question)
            answer = (
                f"「未检索到有效依据」{refusal_reason}，为防止模型幻觉，系统已拒绝基于知识库作答并触发人工客服复核。\n\n"
                f"【通用模型参考回复（非企业知识库依据）】\n{general_fallback}"
            )
            citations: list[Citation] = []
            refused = True
            need_human_review = True
        else:
            # Keep citations that pass relative confidence floor so noisy tail chunks are pruned
            min_keep = max(0.25, dynamic_threshold * 0.65) if request.ablation_mode == "full" else 0.0
            surviving = [
                c for i, c in enumerate(final_candidates)
                if i == 0 or c.final_score >= min_keep
            ]
            citations = self._build_citations(surviving)
            history_dicts = [t.model_dump() for t in request.history]
            answer = self._synthesize_grounded_answer(
                request.question, citations, surviving, history_dicts
            )
            refusal_reason = None
            general_fallback = None
            refused = False
            need_human_review = False

        lat.generation = round((time.perf_counter() - t_gen) * 1000.0, 2)
        lat.total = round((time.perf_counter() - t_total_start) * 1000.0, 2)

        trace = QueryTrace(
            trace_id=trace_id,
            cache_hit=False,
            cache_match_type="miss",
            index_version=index_version,
            canary_routed=canary_routed,
            stage_latencies_ms=lat,
            candidate_counts={
                "dense": len(dense_hits),
                "bm25": len(bm25_hits),
                "coarse": len(coarse_candidates),
                "final": len(citations),
            },
            top_confidence=top_confidence,
            dynamic_threshold=dynamic_threshold,
            ablation_mode=request.ablation_mode,
        )

        response = QueryResponse(
            trace_id=trace_id,
            answer=answer,
            refused=refused,
            need_human_review=need_human_review,
            refusal_reason=refusal_reason,
            general_fallback_reply=general_fallback,
            citations=citations,
            trace=trace,
        )

        # Stage 6: Populate Semantic Cache (only for full mode)
        if not request.bypass_cache and request.ablation_mode == "full":
            self.semantic_cache.set(
                request.question,
                query_vec,
                acl,
                response.model_dump(mode="json"),
            )

        retrieval_ms = lat.dense_recall + lat.bm25_recall + lat.rrf_coarse + lat.rerank
        self._record_metrics(lat.total, retrieval_ms, cache_hit=False, refused=refused)
        return response

    def _record_metrics(
        self, total_ms: float, retrieval_ms: float, *, cache_hit: bool, refused: bool
    ) -> None:
        with self._metrics_lock:
            self._total_queries += 1
            if cache_hit:
                self._cache_hits += 1
            if refused:
                self._refusals += 1
            self._recent_latencies.append(total_ms)
            self._recent_retrieval_latencies.append(retrieval_ms)

    @staticmethod
    def _percentile(values: list[float], pct: float) -> float:
        if not values:
            return 0.0
        ordered = sorted(values)
        idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
        return round(ordered[idx], 2)

    def metrics_snapshot(self) -> dict[str, Any]:
        with self._metrics_lock:
            totals = list(self._recent_latencies)
            rets = list(self._recent_retrieval_latencies)
            total_q = self._total_queries
            return {
                "total_queries": total_q,
                "cache_hit_rate": round(self._cache_hits / total_q, 4) if total_q else 0.0,
                "refusal_rate": round(self._refusals / total_q, 4) if total_q else 0.0,
                "p50_total_ms": self._percentile(totals, 50),
                "p95_total_ms": self._percentile(totals, 95),
                "avg_retrieval_rerank_ms": round(sum(rets) / len(rets), 2) if rets else 0.0,
                "p95_retrieval_rerank_ms": self._percentile(rets, 95),
                "indexed_chunks": self.vector_store.count(),
                "semantic_cache": self.semantic_cache.stats(),
            }
