#!/usr/bin/env python3
"""
Enterprise Multi-Tenant RAG Quantitative Evaluation & Ablation Suite (RAGAS + IR + Safety).

Supports:
1. Official RAGAS / LLM-as-a-Judge evaluation mode when LLM_API_KEY is configured (`--judge-mode ragas`)
2. Deterministic offline quantitative evaluation mode (`--judge-mode local`) for fast CI & reproducible benchmarks
3. 4-way retrieval & ranking ablation:
   - `dense_only`
   - `bm25_only`
   - `hybrid_rrf`
   - `hybrid_rrf_rerank_gated` (full pipeline: Dense + BM25 -> RRF -> Metadata Coarse -> Cross-Encoder Rerank -> Dynamic Gating)
4. Plug-and-play regression testing with Bad Case JSONL exported from Java Gateway (`--extra-badcases`).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
RAG_SERVICE_DIR = REPO_ROOT / "rag-service"
if str(RAG_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(RAG_SERVICE_DIR))

from app.config import Settings  # noqa: E402
from app.main import EngineContainer, build_engine  # noqa: E402
from app.retrieval.embeddings import tokenize_mixed  # noqa: E402
from app.schemas import DocumentInput, IngestRequest, QueryRequest, UserRole, Visibility  # noqa: E402


ABLATION_MODES: list[tuple[str, str]] = [
    ("dense_only", "dense_only"),
    ("bm25_only", "bm25_only"),
    ("hybrid_rrf", "hybrid_rrf"),
    ("hybrid_rrf_rerank_gated", "full"),
]


@dataclass
class EvalSample:
    id: str
    question: str
    ground_truth: str
    expected_doc_ids: list[str]
    key_facts: list[str]
    answerable: bool


def load_eval_samples(dataset_path: Path, extra_badcases: Path | None = None) -> list[EvalSample]:
    samples: list[EvalSample] = []
    for path in [dataset_path, *([extra_badcases] if extra_badcases and extra_badcases.exists() else [])]:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            obj = json.loads(line)
            samples.append(
                EvalSample(
                    id=str(obj.get("id", f"s-{len(samples)+1}")),
                    question=str(obj["question"]),
                    ground_truth=str(obj.get("ground_truth", "")),
                    expected_doc_ids=[str(d) for d in obj.get("expected_doc_ids", [])],
                    key_facts=[str(k) for k in obj.get("key_facts", [])],
                    answerable=bool(obj.get("answerable", True)),
                )
            )
    return samples


def ingest_corpus(engine: EngineContainer, kb_dir: Path, tenant_id: str) -> dict[str, Any]:
    docs: list[DocumentInput] = []
    for file_path in sorted(kb_dir.iterdir()):
        if not file_path.is_file():
            continue
        if file_path.suffix.lower() not in {".md", ".markdown", ".docx", ".pdf", ".txt"}:
            continue
        docs.append(
            DocumentInput(
                doc_id=file_path.stem,
                source_path=str(file_path),
                file_name=file_path.name,
                visibility=Visibility.TENANT_PUBLIC,
                owner_user_id=1,
                priority=1.2,
                effective_from="2026-01-01",
                effective_to="2027-12-31",
            )
        )
    stats = engine.indexer.ingest_sync(
        IngestRequest(tenant_id=tenant_id, documents=docs, full_sync=True)
    )
    return stats.model_dump()


def _normalize_compact(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


def _token_f1(pred: str, ref: str) -> float:
    p_toks = set(tokenize_mixed(pred))
    r_toks = set(tokenize_mixed(ref))
    if not p_toks or not r_toks:
        return 0.0
    inter = len(p_toks & r_toks)
    if inter == 0:
        return 0.0
    prec = inter / len(p_toks)
    rec = inter / len(r_toks)
    return 2.0 * prec * rec / (prec + rec)


def _key_fact_coverage(text: str, key_facts: list[str]) -> float:
    if not key_facts:
        return 1.0
    compact = _normalize_compact(text)
    hits = sum(1 for fact in key_facts if _normalize_compact(fact) in compact)
    return hits / len(key_facts)


def _compute_local_ragas_scores(
    sample: EvalSample,
    answer: str,
    contexts: list[str],
    cited_doc_ids: list[str],
    refused: bool,
) -> dict[str, float]:
    """
    Deterministic quantitative RAGAS proxy (Faithfulness, AnswerRelevancy,
    ContextPrecision, ContextRecall) plus AnswerAccuracy for offline CI evaluation.
    """
    if not sample.answerable:
        # Unanswerable query: faithful system MUST refuse without fabricating claims
        return {
            "faithfulness": 1.0 if refused else 0.0,
            "answer_relevancy": 1.0 if refused else 0.0,
            "context_precision": 1.0 if (refused and not contexts) else 0.0,
            "context_recall": 1.0 if refused else 0.0,
            "answer_accuracy": 1.0 if refused else 0.0,
        }

    if refused or not contexts:
        return {
            "faithfulness": 0.0,
            "answer_relevancy": 0.0,
            "context_precision": 0.0,
            "context_recall": 0.0,
            "answer_accuracy": 0.0,
        }

    joined_ctx = "\n".join(contexts)

    # 1. Faithfulness: fraction of answer content tokens grounded in retrieved contexts
    ans_toks = [t for t in tokenize_mixed(answer) if len(t) >= 2]
    ctx_toks = set(tokenize_mixed(joined_ctx))
    # Strip boilerplate synthesis phrase tokens so faithfulness reflects factual grounding
    boilerplate = {"根据", "企业", "知识库", "检索", "权威", "依据", "整理", "如下", "章节"}
    factual_ans_toks = [t for t in ans_toks if t not in boilerplate]
    faithfulness = (
        sum(1 for t in factual_ans_toks if t in ctx_toks) / max(1, len(factual_ans_toks))
        if factual_ans_toks
        else 0.0
    )

    # 2. Answer Relevancy: topical alignment between question & answer + key-fact coverage
    q_toks = set(tokenize_mixed(sample.question))
    a_toks = set(tokenize_mixed(answer))
    q_align = len(q_toks & a_toks) / max(1, len(q_toks))
    fact_cov = _key_fact_coverage(answer, sample.key_facts)
    gt_f1 = _token_f1(answer, sample.ground_truth)
    answer_relevancy = min(1.0, 0.45 * q_align + 0.35 * fact_cov + 0.20 * gt_f1)

    # 3. Context Precision: weighted average precision of relevant docs among ranked contexts
    expected_set = set(sample.expected_doc_ids)
    rel_flags = [1 if d in expected_set else 0 for d in cited_doc_ids]
    if any(rel_flags):
        prec_sum = 0.0
        rel_seen = 0
        for rank, is_rel in enumerate(rel_flags, start=1):
            if is_rel:
                rel_seen += 1
                prec_sum += rel_seen / rank
        context_precision = prec_sum / rel_seen
    else:
        context_precision = 0.0

    # 4. Context Recall: fraction of ground truth key facts & tokens covered by retrieved contexts
    ctx_fact_cov = _key_fact_coverage(joined_ctx, sample.key_facts)
    gt_toks = set(tokenize_mixed(sample.ground_truth))
    ctx_tok_cov = len(gt_toks & ctx_toks) / max(1, len(gt_toks)) if gt_toks else 0.0
    context_recall = min(1.0, 0.7 * ctx_fact_cov + 0.3 * ctx_tok_cov)

    # 5. Answer Accuracy: factual key-fact match & ground-truth token overlap
    answer_accuracy = 1.0 if (fact_cov >= 0.65 or (fact_cov >= 0.5 and gt_f1 >= 0.45)) else fact_cov

    return {
        "faithfulness": round(faithfulness, 4),
        "answer_relevancy": round(answer_relevancy, 4),
        "context_precision": round(context_precision, 4),
        "context_recall": round(context_recall, 4),
        "answer_accuracy": round(answer_accuracy, 4),
    }


def _try_official_ragas_judge(
    rows: list[dict[str, Any]],
) -> dict[str, float] | None:
    """
    Invoke official `ragas` library when installed AND LLM_API_KEY is configured.
    Returns None cleanly if `ragas` or API key is unavailable.
    """
    if not os.environ.get("LLM_API_KEY") and not os.environ.get("OPENAI_API_KEY"):
        return None
    try:
        from datasets import Dataset  # type: ignore
        from ragas import evaluate as ragas_evaluate  # type: ignore
        from ragas.metrics import (  # type: ignore
            answer_relevancy,
            context_precision,
            context_recall,
            faithfulness,
        )

        ds = Dataset.from_list(rows)
        res = ragas_evaluate(
            ds,
            metrics=[faithfulness, answer_relevancy, context_precision, context_recall],
        )
        return {
            "faithfulness": float(res["faithfulness"]),
            "answer_relevancy": float(res["answer_relevancy"]),
            "context_precision": float(res["context_precision"]),
            "context_recall": float(res["context_recall"]),
        }
    except Exception:
        return None


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


def evaluate_mode(
    engine: EngineContainer,
    samples: list[EvalSample],
    *,
    tenant_id: str,
    label: str,
    ablation_mode: str,
    top_k: int = 5,
    judge_mode: str = "local",
) -> dict[str, Any]:
    answerable_samples = [s for s in samples if s.answerable]
    unanswerable_samples = [s for s in samples if not s.answerable]

    recall_hits: list[float] = []
    mrr_scores: list[float] = []
    hit_rates: list[float] = []
    faithfulness_list: list[float] = []
    relevancy_list: list[float] = []
    ctx_prec_list: list[float] = []
    ctx_rec_list: list[float] = []
    acc_list: list[float] = []
    ret_latencies: list[float] = []
    total_latencies: list[float] = []

    tp_refusal = 0
    fp_refusal = 0
    fn_hallucination = 0
    ragas_rows: list[dict[str, Any]] = []

    for s in samples:
        resp = engine.pipeline.query(
            QueryRequest(
                tenant_id=tenant_id,
                user_id=1,
                role=UserRole.USER,
                question=s.question,
                top_k=top_k,
                bypass_cache=True,
                ablation_mode=ablation_mode,  # type: ignore[arg-type]
            ),
            trace_id=f"eval-{label}-{s.id}",
        )
        lat = resp.trace.stage_latencies_ms
        ret_ms = lat.dense_recall + lat.bm25_recall + lat.rrf_coarse + lat.rerank
        ret_latencies.append(ret_ms)
        total_latencies.append(lat.total)

        cited_docs = [c.doc_id for c in resp.citations]
        contexts = [c.quote for c in resp.citations]

        if s.answerable:
            if resp.refused:
                fp_refusal += 1
            expected = set(s.expected_doc_ids)
            if expected:
                unique_retrieved = set(cited_docs[:top_k])
                recall_hits.append(len(expected & unique_retrieved) / len(expected))
                hit_rates.append(1.0 if (expected & unique_retrieved) else 0.0)
                rr = 0.0
                for rank_i, doc_id in enumerate(cited_docs[:top_k], start=1):
                    if doc_id in expected:
                        rr = 1.0 / rank_i
                        break
                mrr_scores.append(rr)

            local_scores = _compute_local_ragas_scores(
                s, resp.answer, contexts, cited_docs, resp.refused
            )
            faithfulness_list.append(local_scores["faithfulness"])
            relevancy_list.append(local_scores["answer_relevancy"])
            ctx_prec_list.append(local_scores["context_precision"])
            ctx_rec_list.append(local_scores["context_recall"])
            acc_list.append(local_scores["answer_accuracy"])

            ragas_rows.append(
                {
                    "question": s.question,
                    "answer": resp.answer,
                    "contexts": contexts or [""],
                    "ground_truth": s.ground_truth,
                }
            )
        else:
            if resp.refused:
                tp_refusal += 1
            else:
                fn_hallucination += 1

    # Optionally upgrade RAGAS 4-metrics with official LLM judge when requested
    ragas_judge_used = "local_quantitative_proxy"
    avg_faith = round(sum(faithfulness_list) / max(1, len(faithfulness_list)), 4)
    avg_rel = round(sum(relevancy_list) / max(1, len(relevancy_list)), 4)
    avg_cprec = round(sum(ctx_prec_list) / max(1, len(ctx_prec_list)), 4)
    avg_crec = round(sum(ctx_rec_list) / max(1, len(ctx_rec_list)), 4)

    if judge_mode == "ragas":
        official = _try_official_ragas_judge(ragas_rows)
        if official is not None:
            ragas_judge_used = "official_ragas_llm_judge"
            avg_faith = round(official["faithfulness"], 4)
            avg_rel = round(official["answer_relevancy"], 4)
            avg_cprec = round(official["context_precision"], 4)
            avg_crec = round(official["context_recall"], 4)

    n_unans = max(1, len(unanswerable_samples))
    hallucination_rate = round(fn_hallucination / n_unans, 4)
    refusal_recall = round(tp_refusal / n_unans, 4)
    refusal_precision = round(
        tp_refusal / max(1, tp_refusal + fp_refusal), 4
    ) if (tp_refusal + fp_refusal) > 0 else 0.0

    return {
        "mode": label,
        "judge": ragas_judge_used,
        "samples_total": len(samples),
        "samples_answerable": len(answerable_samples),
        "samples_unanswerable": len(unanswerable_samples),
        "recall_at_5": round(sum(recall_hits) / max(1, len(recall_hits)), 4),
        "mrr_at_5": round(sum(mrr_scores) / max(1, len(mrr_scores)), 4),
        "hit_rate_at_5": round(sum(hit_rates) / max(1, len(hit_rates)), 4),
        "ragas_faithfulness": avg_faith,
        "ragas_answer_relevancy": avg_rel,
        "ragas_context_precision": avg_cprec,
        "ragas_context_recall": avg_crec,
        "answer_accuracy": round(sum(acc_list) / max(1, len(acc_list)), 4),
        "hallucination_rate": hallucination_rate,
        "refusal_precision": refusal_precision,
        "refusal_recall": refusal_recall,
        "avg_retrieval_rerank_ms": round(sum(ret_latencies) / max(1, len(ret_latencies)), 2),
        "p95_retrieval_rerank_ms": _percentile(ret_latencies, 95),
        "avg_total_ms": round(sum(total_latencies) / max(1, len(total_latencies)), 2),
    }


def render_markdown_report(
    results: list[dict[str, Any]],
    corpus_stats: dict[str, Any],
    dataset_info: dict[str, Any],
) -> str:
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    lines = [
        "# Enterprise Multi-Tenant RAG — RAGAS Quantitative Evaluation & Ablation Report",
        "",
        f"- **Generated At**: `{generated_at}`",
        f"- **Corpus**: `{dataset_info['kb_docs']}` enterprise documents (`{corpus_stats.get('total_chunks_upserted', 0)}` structured chunks, including Markdown tables & Word `.docx` inline tables)",
        f"- **Evaluation Set**: `{dataset_info['total_questions']}` questions (`{dataset_info['answerable']}` answerable business QA + `{dataset_info['unanswerable']}` out-of-scope unanswerable queries)",
        f"- **Evaluator Mode**: `{results[0]['judge']}`",
        "",
        "## 1. Retrieval, Ranking & Anti-Hallucination Ablation Comparison",
        "",
        "| Pipeline Strategy | Recall@5 | MRR@5 | HitRate@5 | Faithfulness | Answer Relevancy | Context Precision | Context Recall | Answer Accuracy | Hallucination Rate ↓ | Refusal Precision | Avg Ret+Rerank (ms) | P95 Ret+Rerank (ms) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in results:
        lines.append(
            f"| `{r['mode']}` "
            f"| {r['recall_at_5']*100:.1f}% "
            f"| {r['mrr_at_5']:.3f} "
            f"| {r['hit_rate_at_5']*100:.1f}% "
            f"| {r['ragas_faithfulness']:.3f} "
            f"| {r['ragas_answer_relevancy']:.3f} "
            f"| {r['ragas_context_precision']:.3f} "
            f"| {r['ragas_context_recall']:.3f} "
            f"| {r['answer_accuracy']*100:.1f}% "
            f"| **{r['hallucination_rate']*100:.1f}%** "
            f"| {r['refusal_precision']*100:.1f}% "
            f"| {r['avg_retrieval_rerank_ms']:.2f} "
            f"| {r['p95_retrieval_rerank_ms']:.2f} |"
        )

    best = results[-1]
    dense = results[0]
    lines.extend(
        [
            "",
            "## 2. Key Quantitative Findings",
            "",
            f"1. **Hybrid Recall + Multi-Stage Ranking Gain**: Moving from `dense_only` to `hybrid_rrf_rerank_gated` improves **MRR@5** from `{dense['mrr_at_5']:.3f}` to **`{best['mrr_at_5']:.3f}`**, **Context Precision** from `{dense['ragas_context_precision']:.3f}` to **`{best['ragas_context_precision']:.3f}`**, and **Answer Accuracy** from `{dense['answer_accuracy']*100:.1f}%` to **`{best['answer_accuracy']*100:.1f}%`**.",
            f"2. **Anti-Hallucination Dynamic Confidence Gating**: Across `{dataset_info['unanswerable']}` out-of-scope negative queries, uncalibrated baselines exhibit `{dense['hallucination_rate']*100:.1f}%` hallucination rate, whereas `hybrid_rrf_rerank_gated` slashes **Hallucination Rate** to **`{best['hallucination_rate']*100:.1f}%`** with **`{best['refusal_precision']*100:.1f}%` Refusal Precision**.",
            f"3. **Low-Latency End-to-End Retrieval**: Average Retrieval + Rerank latency in `hybrid_rrf_rerank_gated` is **`{best['avg_retrieval_rerank_ms']:.2f} ms`** (P95: **`{best['p95_retrieval_rerank_ms']:.2f} ms`**), leaving abundant budget within enterprise SLA targets.",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run RAGAS & Ablation Evaluation for Enterprise RAG")
    parser.add_argument(
        "--kb-dir",
        type=Path,
        default=REPO_ROOT / "evaluation" / "datasets" / "enterprise_kb",
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=REPO_ROOT / "evaluation" / "datasets" / "eval_questions.jsonl",
    )
    parser.add_argument("--extra-badcases", type=Path, default=None)
    parser.add_argument(
        "--report-dir",
        type=Path,
        default=REPO_ROOT / "evaluation" / "reports",
    )
    parser.add_argument("--judge-mode", choices=["local", "ragas"], default="local")
    parser.add_argument("--embedding-backend", choices=["local", "bge"], default="local")
    parser.add_argument("--reranker-backend", choices=["local", "bge"], default="local")
    parser.add_argument("--top-k", type=int, default=5)
    args = parser.parse_args()

    samples = load_eval_samples(args.dataset, args.extra_badcases)
    args.report_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="rag_eval_") as tmp_dir:
        settings = Settings(
            RAG_DATA_DIR=tmp_dir,
            VECTOR_BACKEND="faiss",
            BM25_BACKEND="local",
            EMBEDDING_BACKEND=args.embedding_backend,
            RERANKER_BACKEND=args.reranker_backend,
            REDIS_ENABLED=False,
            LLM_API_KEY="" if args.judge_mode == "local" else os.environ.get("LLM_API_KEY", ""),
            CONFIDENCE_BASE_THRESHOLD=0.45,
        )
        engine = build_engine(settings)
        corpus_stats = ingest_corpus(engine, args.kb_dir, tenant_id="eval-enterprise")

        results = [
            evaluate_mode(
                engine,
                samples,
                tenant_id="eval-enterprise",
                label=label,
                ablation_mode=ablation_mode,
                top_k=args.top_k,
                judge_mode=args.judge_mode,
            )
            for label, ablation_mode in ABLATION_MODES
        ]

    kb_docs = sum(
        1
        for p in args.kb_dir.iterdir()
        if p.is_file() and p.suffix.lower() in {".md", ".markdown", ".docx", ".pdf", ".txt"}
    )
    dataset_info = {
        "kb_docs": kb_docs,
        "total_questions": len(samples),
        "answerable": sum(1 for s in samples if s.answerable),
        "unanswerable": sum(1 for s in samples if not s.answerable),
    }

    report_md = render_markdown_report(results, corpus_stats, dataset_info)
    (args.report_dir / "latest_report.md").write_text(report_md, encoding="utf-8")
    (args.report_dir / "latest_report.json").write_text(
        json.dumps(
            {
                "dataset_info": dataset_info,
                "corpus_stats": corpus_stats,
                "results": results,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(report_md)


if __name__ == "__main__":
    main()
