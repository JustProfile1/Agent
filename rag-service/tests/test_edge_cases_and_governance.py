from __future__ import annotations

from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient

from app.cache.semantic_cache import SemanticCache
from app.ingestion.parser import parse_document
from app.main import EngineContainer
from app.retrieval.ranker import CrossEncoderReranker, RankedCandidate
from app.schemas import (
    AclContext,
    DocumentInput,
    IngestRequest,
    QueryRequest,
    UserRole,
    Visibility,
)


def test_semantic_cache_near_duplicate_cosine_hit_and_version_isolation() -> None:
    cache = SemanticCache(redis_enabled=False, similarity_threshold=0.95, ttl_seconds=300)
    acl_v1 = AclContext(tenant_id="t1", user_id=5, role=UserRole.USER, index_version="v1")
    acl_v2 = AclContext(tenant_id="t1", user_id=5, role=UserRole.USER, index_version="v2")

    v_base = np.zeros(16, dtype=np.float32)
    v_base[0] = 1.0
    # Slight perturbation with cosine similarity ~0.995 (>= 0.95)
    v_near = np.zeros(16, dtype=np.float32)
    v_near[0] = 0.995
    v_near[1] = 0.10

    # Orthogonal vector (cosine ~0.0)
    v_far = np.zeros(16, dtype=np.float32)
    v_far[2] = 1.0

    cache.set("一线城市住宿报销标准", v_base, acl_v1, {"answer": "650元"})

    hit, match_type = cache.get("一线城市酒店住宿限额", v_near, acl_v1)
    assert hit is not None and hit["answer"] == "650元"
    assert match_type.startswith("semantic(")

    miss_far, match_far = cache.get("完全无关问题", v_far, acl_v1)
    assert miss_far is None and match_far == "miss"

    # Version v2 MUST NOT read v1's cached answer
    miss_ver, _ = cache.get("一线城市住宿报销标准", v_base, acl_v2)
    assert miss_ver is None


def test_metadata_only_acl_change_skips_reembedding(engine: EngineContainer) -> None:
    doc = DocumentInput(
        doc_id="acl-doc",
        file_name="policy.md",
        title="报销审批",
        content="# 报销审批\n超过5000元需财务总监复核。",
        visibility=Visibility.PRIVATE,
        owner_user_id=10,
    )
    engine.indexer.ingest_sync(IngestRequest(tenant_id="t-meta", documents=[doc]))

    # Re-ingest same content with changed visibility -> embed_documents MUST NOT be called
    doc_updated_acl = doc.model_copy(
        update={"visibility": Visibility.SELECTED_USERS, "granted_user_ids": [20]}
    )
    with patch.object(engine.embedder, "embed_documents", wraps=engine.embedder.embed_documents) as spy:
        stats = engine.indexer.ingest_sync(
            IngestRequest(tenant_id="t-meta", documents=[doc_updated_acl])
        )
        assert stats.updated == 1
        assert stats.total_chunks_upserted == 0
        assert spy.call_count == 0


def test_canary_ratio_traffic_distribution(engine: EngineContainer) -> None:
    engine.version_manager.create_or_get_version("t-split", create_new=True)  # creates v2
    engine.version_manager.configure_canary("t-split", canary_version="v2", canary_ratio=0.5)

    v2_hits = 0
    for i in range(200):
        ver, routed = engine.version_manager.resolve_version(
            "t-split", user_id=i, routing_key=f"trace-{i}"
        )
        if ver == "v2":
            assert routed is True
            v2_hits += 1
        else:
            assert routed is False

    # Expect roughly 50% (+/- 15%) deterministic hash distribution
    assert 70 <= v2_hits <= 130


def test_cross_encoder_reranker_prefers_exact_evidence_over_distractor(
    engine: EngineContainer,
) -> None:
    engine.indexer.ingest_sync(
        IngestRequest(
            tenant_id="t-rr",
            documents=[
                DocumentInput(
                    doc_id="distractor",
                    file_name="d1.md",
                    title="办公用品申领",
                    content="# 办公用品申领\n员工每月可在系统申领签字笔、笔记本等常规办公耗材。",
                ),
                DocumentInput(
                    doc_id="target",
                    file_name="d2.md",
                    title="SLA可用性赔偿标准",
                    content="# SLA可用性赔偿标准\n当月服务可用性低于99.95%时，按月度订阅费用的10%发放服务抵扣金。",
                ),
            ],
        )
    )
    acl = AclContext(tenant_id="t-rr", user_id=1, role=UserRole.USER, index_version="v1")
    q = "月度服务可用性低于99.95%的SLA赔偿抵扣比例是多少？"
    hits = engine.vector_store.search(engine.embedder.embed_query(q), acl, top_k=5)
    cands = [RankedCandidate(chunk=h.chunk, dense_score=h.score, coarse_score=0.5) for h in hits]
    reranker = CrossEncoderReranker(backend="local")
    ranked = reranker.rerank(q, cands, top_k=2)

    assert ranked[0].chunk.doc_id == "target"
    assert 0.0 < ranked[0].rerank_score < 1.0
    assert ranked[0].rerank_score > ranked[-1].rerank_score


def test_dynamic_threshold_adapts_to_query_specificity_and_margin(
    engine: EngineContainer,
) -> None:
    engine.indexer.ingest_sync(
        IngestRequest(
            tenant_id="t-thr",
            documents=[
                DocumentInput(
                    doc_id="doc-a",
                    file_name="a.md",
                    title="年假规定",
                    content="# 年假规定\n司龄满1年不满10年享受5天法定带薪年假。",
                )
            ],
        )
    )
    acl = AclContext(tenant_id="t-thr", user_id=1, role=UserRole.USER, index_version="v1")
    chunk = engine.vector_store.search(engine.embedder.embed_query("年假"), acl, top_k=1)[0].chunk

    # Short vague query with narrow gap gets stricter threshold than specific dominant query
    c_dominant = [
        RankedCandidate(chunk=chunk, final_score=0.82),
        RankedCandidate(chunk=chunk, final_score=0.45),
    ]
    c_flat = [
        RankedCandidate(chunk=chunk, final_score=0.42),
        RankedCandidate(chunk=chunk, final_score=0.41),
    ]
    _, t_dom = engine.pipeline.compute_dynamic_threshold("入职满1年不满10年可以享受几天法定带薪年假？", c_dominant)
    _, t_flat = engine.pipeline.compute_dynamic_threshold("年假", c_flat)
    assert t_flat > t_dom


def test_html_and_json_structured_parsing() -> None:
    html_doc = "<html><body><h1>安全规范</h1><p>禁止共享VPN账号与一次性令牌。</p></body></html>"
    parsed_html = parse_document(content=html_doc, file_name="sec.html")
    assert "禁止共享VPN账号" in parsed_html.normalized_text
    assert "<h1>" not in parsed_html.normalized_text

    json_doc = '{"sla": "99.99%", "response_minutes": 15}'
    parsed_json = parse_document(content=json_doc, file_name="sla.json")
    assert '"sla": "99.99%"' in parsed_json.normalized_text


def test_ablation_modes_return_consistent_traces(engine: EngineContainer) -> None:
    engine.indexer.ingest_sync(
        IngestRequest(
            tenant_id="t-abl",
            documents=[
                DocumentInput(
                    doc_id="doc-1",
                    file_name="kb.md",
                    title="VPN远程接入规范",
                    content="# VPN远程接入规范\n远程办公必须开启双因素认证(MFA)，默认会话有效期为8小时。",
                )
            ],
        )
    )
    for mode in ("dense_only", "bm25_only", "hybrid_rrf", "full"):
        resp = engine.pipeline.query(
            QueryRequest(
                tenant_id="t-abl",
                user_id=1,
                question="远程办公VPN会话有效期是几小时？",
                ablation_mode=mode,  # type: ignore[arg-type]
                bypass_cache=True,
            ),
            trace_id=f"tr-{mode}",
        )
        assert resp.trace.ablation_mode == mode
        assert "8小时" in resp.answer


def test_api_error_handling_for_unknown_job_and_invalid_canary(
    api_client: TestClient, auth_headers: dict[str, str]
) -> None:
    r404 = api_client.get("/api/v1/ingest/jobs/non-existent-job", headers=auth_headers)
    assert r404.status_code == 404

    r_bad_can = api_client.post(
        "/api/v1/index/canary",
        json={"tenant_id": "t-err", "canary_version": "v999", "canary_ratio": 0.2},
        headers=auth_headers,
    )
    assert r_bad_can.status_code == 400

    r_bad_rb = api_client.post(
        "/api/v1/index/rollback",
        json={"tenant_id": "t-err"},
        headers=auth_headers,
    )
    assert r_bad_rb.status_code == 400


def test_metrics_endpoint_tracks_cache_hit_and_percentiles(
    api_client: TestClient, auth_headers: dict[str, str]
) -> None:
    api_client.post(
        "/api/v1/ingest/sync",
        json={
            "tenant_id": "t-met",
            "documents": [
                {
                    "doc_id": "m1",
                    "file_name": "m1.md",
                    "title": "开票流程",
                    "content": "# 开票流程\n增值税专用发票申请后2个工作日内发送至预留邮箱。",
                }
            ],
        },
        headers=auth_headers,
    )
    q = {"tenant_id": "t-met", "user_id": 1, "question": "增值税专用发票几个工作日内发送到邮箱？"}
    api_client.post("/api/v1/query", json=q, headers=auth_headers)
    api_client.post("/api/v1/query", json=q, headers=auth_headers)  # cache hit

    r = api_client.get("/api/v1/metrics", headers=auth_headers)
    assert r.status_code == 200
    data = r.json()
    assert data["total_queries"] >= 2
    assert data["cache_hit_rate"] > 0.0
    assert data["indexed_chunks"] >= 1


def test_preview_missing_document_returns_404(
    api_client: TestClient, auth_headers: dict[str, str]
) -> None:
    r = api_client.post(
        "/api/v1/documents/preview",
        json={"tenant_id": "t-none", "doc_id": "missing-id"},
        headers=auth_headers,
    )
    assert r.status_code == 404


def test_admin_can_query_tenant_private_doc_but_not_other_tenant(
    engine: EngineContainer,
) -> None:
    engine.indexer.ingest_sync(
        IngestRequest(
            tenant_id="alpha",
            documents=[
                DocumentInput(
                    doc_id="a-priv",
                    file_name="a.md",
                    title="Alpha机密报价",
                    content="# Alpha机密报价\n大客户专属年度折扣为72折。",
                    visibility=Visibility.PRIVATE,
                    owner_user_id=55,
                )
            ],
        )
    )
    resp_alpha_admin = engine.pipeline.query(
        QueryRequest(
            tenant_id="alpha",
            user_id=1,
            role=UserRole.ADMIN,
            question="大客户专属年度折扣是多少？",
        ),
        trace_id="tr-a-admin",
    )
    assert resp_alpha_admin.refused is False
    assert "72折" in resp_alpha_admin.answer

    resp_beta_admin = engine.pipeline.query(
        QueryRequest(
            tenant_id="beta",
            user_id=1,
            role=UserRole.ADMIN,
            question="大客户专属年度折扣是多少？",
        ),
        trace_id="tr-b-admin",
    )
    assert resp_beta_admin.refused is True
    assert "72折" not in resp_beta_admin.answer
