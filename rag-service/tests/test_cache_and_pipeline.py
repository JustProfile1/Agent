from __future__ import annotations

from app.main import EngineContainer
from app.schemas import (
    DocumentAclUpdateRequest,
    DocumentInput,
    IngestRequest,
    QueryRequest,
    UserRole,
    Visibility,
)


def test_semantic_cache_hit_acl_isolation_and_invalidation(
    engine: EngineContainer,
) -> None:
    engine.indexer.ingest_sync(
        IngestRequest(
            tenant_id="acme",
            documents=[
                DocumentInput(
                    doc_id="sec-priv",
                    file_name="secret.md",
                    title="高管薪资机密方案",
                    content="# 高管薪资机密方案\n年度高管股权激励行权价为每股18.5美元。",
                    visibility=Visibility.PRIVATE,
                    owner_user_id=100,
                )
            ],
        )
    )

    # 1. Owner (user 100) queries -> cache miss, retrieves secret doc
    r1 = engine.pipeline.query(
        QueryRequest(tenant_id="acme", user_id=100, role=UserRole.USER, question="年度高管股权激励行权价是多少？"),
        trace_id="tr-cache-1",
    )
    assert r1.refused is False
    assert r1.trace.cache_hit is False
    assert "18.5美元" in r1.answer

    # 2. Owner (user 100) repeats identical query -> cache HIT (exact)
    r2 = engine.pipeline.query(
        QueryRequest(tenant_id="acme", user_id=100, role=UserRole.USER, question="年度高管股权激励行权价是多少？"),
        trace_id="tr-cache-2",
    )
    assert r2.trace.cache_hit is True
    assert r2.trace.cache_match_type == "exact"
    assert r2.trace_id == "tr-cache-2"

    # 3. Unauthorized user 200 asks the EXACT same question -> MUST NOT hit user 100's cache & MUST refuse!
    r3 = engine.pipeline.query(
        QueryRequest(tenant_id="acme", user_id=200, role=UserRole.USER, question="年度高管股权激励行权价是多少？"),
        trace_id="tr-cache-3",
    )
    assert r3.trace.cache_hit is False
    assert r3.refused is True
    assert "18.5" not in r3.answer

    # 4. Update ACL granting user 200 -> automatically invalidates tenant cache!
    engine.indexer.update_document_acl(
        DocumentAclUpdateRequest(
            tenant_id="acme",
            doc_id="sec-priv",
            visibility=Visibility.SELECTED_USERS,
            owner_user_id=100,
            granted_user_ids=[200],
        )
    )
    # User 100 query after ACL invalidation MUST be a cache miss (fresh fetch)
    r4 = engine.pipeline.query(
        QueryRequest(tenant_id="acme", user_id=100, role=UserRole.USER, question="年度高管股权激励行权价是多少？"),
        trace_id="tr-cache-4",
    )
    assert r4.trace.cache_hit is False
    # User 200 now gets authorized access!
    r5 = engine.pipeline.query(
        QueryRequest(tenant_id="acme", user_id=200, role=UserRole.USER, question="年度高管股权激励行权价是多少？"),
        trace_id="tr-cache-5",
    )
    assert r5.refused is False
    assert "18.5美元" in r5.answer


def test_dynamic_confidence_gating_refusal_and_citation_coordinates(
    engine: EngineContainer,
) -> None:
    content = """# 客户退款与工单升级SOP

## 退款时效标准
标准版 SaaS 订阅在购买 7 天内支持无理由全额退款，财务将在 3 个工作日内原路退回。
企业版定制合同退款需由大客户总监与法务总监双人审批。

## P1 严重故障升级流程
生产环境核心接口不可用超过 5 分钟即定级为 P1 严重故障，值班 SRE 需在 15 分钟内响应并拉起应急会议室。
"""
    engine.indexer.ingest_sync(
        IngestRequest(
            tenant_id="acme",
            documents=[
                DocumentInput(
                    doc_id="sop-01",
                    file_name="sop.md",
                    title="客户退款与工单升级SOP",
                    content=content,
                    visibility=Visibility.TENANT_PUBLIC,
                )
            ],
        )
    )

    # In-scope query -> grounded answer with exact citations & full latency trace
    ok_resp = engine.pipeline.query(
        QueryRequest(
            tenant_id="acme",
            user_id=1,
            role=UserRole.USER,
            question="标准版 SaaS 订阅无理由退款需要几个工作日退回？",
        ),
        trace_id="tr-ok",
    )
    assert ok_resp.refused is False
    assert ok_resp.need_human_review is False
    assert "[1]" in ok_resp.answer
    assert "3 个工作日" in ok_resp.answer
    assert len(ok_resp.citations) >= 1
    c0 = ok_resp.citations[0]
    assert c0.doc_id == "sop-01"
    assert c0.section_path == "客户退款与工单升级SOP > 退款时效标准"
    assert len(c0.lines) == 2 and c0.lines[0] >= 1 and c0.lines[1] >= c0.lines[0]
    assert ok_resp.trace.top_confidence >= ok_resp.trace.dynamic_threshold
    assert ok_resp.trace.stage_latencies_ms.total >= 0.0

    # Out-of-scope query -> anti-hallucination refusal + human review flag
    oos_resp = engine.pipeline.query(
        QueryRequest(
            tenant_id="acme",
            user_id=1,
            role=UserRole.USER,
            question="火星移民火箭发射燃料配比与轨道倾角参数是多少？",
        ),
        trace_id="tr-oos",
    )
    assert oos_resp.refused is True
    assert oos_resp.need_human_review is True
    assert "未检索到有效依据" in oos_resp.answer
    assert oos_resp.general_fallback_reply is not None
    assert oos_resp.citations == []
