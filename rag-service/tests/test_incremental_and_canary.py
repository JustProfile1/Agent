from __future__ import annotations

import time

from app.main import EngineContainer
from app.schemas import DocumentInput, IngestRequest, JobState, QueryRequest, Visibility


def test_sha256_incremental_diff_skip_update_and_delete(engine: EngineContainer) -> None:
    doc1 = DocumentInput(
        doc_id="hr-01",
        file_name="hr.md",
        title="年假制度",
        content="# 年假制度\n入职满1年享受5天年假，满10年享受10天年假。",
        visibility=Visibility.TENANT_PUBLIC,
    )
    doc2 = DocumentInput(
        doc_id="it-01",
        file_name="it.md",
        title="密码策略",
        content="# 密码策略\n办公账号密码长度不得少于12位，每90天轮换一次。",
        visibility=Visibility.TENANT_PUBLIC,
    )

    # 1. Initial sync -> 2 added
    s1 = engine.indexer.ingest_sync(
        IngestRequest(tenant_id="t1", documents=[doc1, doc2])
    )
    assert s1.added == 2
    assert s1.updated == 0
    assert s1.skipped_unchanged == 0
    assert s1.total_chunks_upserted >= 2

    # 2. Repeat identical sync -> 2 skipped unchanged, 0 upserted!
    s2 = engine.indexer.ingest_sync(
        IngestRequest(tenant_id="t1", documents=[doc1, doc2])
    )
    assert s2.added == 0
    assert s2.updated == 0
    assert s2.skipped_unchanged == 2
    assert s2.total_chunks_upserted == 0

    # 3. Modify doc1, keep doc2 unchanged, and enable full_sync deleting doc2 if omitted
    doc1_v2 = doc1.model_copy(
        update={"content": "# 年假制度\n入职满1年享受7天年假，满10年享受15天年假。"}
    )
    s3 = engine.indexer.ingest_sync(
        IngestRequest(tenant_id="t1", documents=[doc1_v2], full_sync=True)
    )
    assert s3.updated == 1
    assert s3.deleted == 1
    assert s3.skipped_unchanged == 0
    assert s3.total_chunks_upserted >= 1


def test_async_ingest_job_progress_and_completion(engine: EngineContainer) -> None:
    docs = [
        DocumentInput(
            doc_id=f"doc-{i}",
            file_name=f"doc-{i}.md",
            content=f"# 政策 {i}\n第 {i} 号企业合规审批流程说明，需要二级主管复核。",
        )
        for i in range(5)
    ]
    job = engine.indexer.submit_async(
        IngestRequest(tenant_id="t-async", documents=docs, batch_size=2),
        trace_id="trace-async-001",
    )
    assert job.trace_id == "trace-async-001"

    deadline = time.time() + 10.0
    final_job = job
    while time.time() < deadline:
        cur = engine.indexer.get_job(job.job_id)
        assert cur is not None
        final_job = cur
        if cur.status in {JobState.COMPLETED, JobState.FAILED}:
            break
        time.sleep(0.05)

    assert final_job.status == JobState.COMPLETED
    assert final_job.progress_pct == 100.0
    assert final_job.stats.added == 5


def test_index_versioning_canary_routing_promote_and_rollback(
    engine: EngineContainer,
) -> None:
    # Build v1 (active)
    engine.indexer.ingest_sync(
        IngestRequest(
            tenant_id="t-canary",
            documents=[
                DocumentInput(
                    doc_id="refund",
                    file_name="refund.md",
                    title="退款规范",
                    content="# 退款规范\n标准套餐退款周期为7个工作日原路退回。",
                )
            ],
        )
    )

    # Build v2 (staged new version with updated SLA: 3个工作日)
    stats_v2 = engine.indexer.ingest_sync(
        IngestRequest(
            tenant_id="t-canary",
            create_new_version=True,
            documents=[
                DocumentInput(
                    doc_id="refund",
                    file_name="refund.md",
                    title="退款规范",
                    content="# 退款规范\n新版极速退款周期为3个工作日原路退回。",
                )
            ],
        )
    )
    assert stats_v2.index_version == "v2"

    # Configure canary: 0% random ratio, explicit user_id=42 routed to v2
    reg = engine.version_manager.configure_canary(
        "t-canary", canary_version="v2", canary_ratio=0.0, canary_user_ids=[42]
    )
    assert reg.active_version == "v1"
    assert reg.canary_version == "v2"

    # Normal user 7 gets v1
    resp_v1 = engine.pipeline.query(
        QueryRequest(tenant_id="t-canary", user_id=7, question="标准套餐退款周期几天？"),
        trace_id="tr-v1",
    )
    assert resp_v1.trace.index_version == "v1"
    assert resp_v1.trace.canary_routed is False
    assert "7个工作日" in resp_v1.answer

    # Canary user 42 gets v2
    resp_v2 = engine.pipeline.query(
        QueryRequest(tenant_id="t-canary", user_id=42, question="退款周期几天？"),
        trace_id="tr-v2",
    )
    assert resp_v2.trace.index_version == "v2"
    assert resp_v2.trace.canary_routed is True
    assert "3个工作日" in resp_v2.answer

    # Header override routes user 7 to canary v2
    resp_hdr = engine.pipeline.query(
        QueryRequest(
            tenant_id="t-canary",
            user_id=7,
            question="退款周期几天？",
            canary_header="canary",
        ),
        trace_id="tr-hdr",
    )
    assert resp_hdr.trace.index_version == "v2"
    assert resp_hdr.trace.canary_routed is True

    # Atomic promote v2 -> active
    promoted = engine.version_manager.promote("t-canary", "v2")
    engine.semantic_cache.invalidate_tenant("t-canary")
    assert promoted.active_version == "v2"
    assert promoted.previous_active_version == "v1"

    resp_after_promote = engine.pipeline.query(
        QueryRequest(tenant_id="t-canary", user_id=7, question="退款周期几天？"),
        trace_id="tr-prom",
    )
    assert resp_after_promote.trace.index_version == "v2"
    assert "3个工作日" in resp_after_promote.answer

    # Instant rollback -> back to v1
    rolled = engine.version_manager.rollback("t-canary")
    engine.semantic_cache.invalidate_tenant("t-canary")
    assert rolled.active_version == "v1"

    resp_after_rb = engine.pipeline.query(
        QueryRequest(tenant_id="t-canary", user_id=7, question="退款周期几天？"),
        trace_id="tr-rb",
    )
    assert resp_after_rb.trace.index_version == "v1"
    assert "7个工作日" in resp_after_rb.answer
