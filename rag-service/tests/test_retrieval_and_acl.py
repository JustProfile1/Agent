from __future__ import annotations

from datetime import date

from app.ingestion.chunker import ChunkRecord
from app.main import EngineContainer
from app.retrieval.bm25_store import ElasticsearchBM25Store
from app.retrieval.ranker import RankedCandidate, coarse_rank, rrf_fuse
from app.retrieval.vector_store import QdrantVectorStore, RetrievalHit
from app.schemas import AclContext, DocumentInput, IngestRequest, UserRole, Visibility


def test_native_acl_prefiltering_across_tenants_and_visibility(
    engine: EngineContainer,
) -> None:
    # Tenant A documents: PUBLIC, PRIVATE (owner=10), SELECTED_USERS (owner=10, granted=[20])
    engine.indexer.ingest_sync(
        IngestRequest(
            tenant_id="tenant-a",
            documents=[
                DocumentInput(
                    doc_id="pub-a",
                    file_name="public.md",
                    title="公共薪酬说明",
                    content="# 公共薪酬说明\n发薪日为每月10日，遇节假日提前发放。",
                    visibility=Visibility.TENANT_PUBLIC,
                    owner_user_id=1,
                ),
                DocumentInput(
                    doc_id="priv-a",
                    file_name="private.md",
                    title="个人绩效方案",
                    content="# 个人绩效方案\n员工10的专属绩效系数为1.35，保密不可共享。",
                    visibility=Visibility.PRIVATE,
                    owner_user_id=10,
                ),
                DocumentInput(
                    doc_id="sel-a",
                    file_name="selected.md",
                    title="项目奖金池分配",
                    content="# 项目奖金池分配\n仅授权核心成员20查阅的Q4奖金池总额为80万元。",
                    visibility=Visibility.SELECTED_USERS,
                    owner_user_id=10,
                    granted_user_ids=[20],
                ),
            ],
        )
    )
    # Tenant B document with identical keywords
    engine.indexer.ingest_sync(
        IngestRequest(
            tenant_id="tenant-b",
            documents=[
                DocumentInput(
                    doc_id="pub-b",
                    file_name="b_salary.md",
                    title="租户B发薪日",
                    content="# 租户B发薪日\n租户B发薪日为每月25日，奖金池200万元。",
                    visibility=Visibility.TENANT_PUBLIC,
                    owner_user_id=99,
                )
            ],
        )
    )

    q_vec = engine.embedder.embed_query("发薪日 绩效系数 奖金池")

    # User 30 in tenant-a (not owner, not granted): MUST ONLY see pub-a in BOTH vector & BM25
    acl_u30 = AclContext(tenant_id="tenant-a", user_id=30, role=UserRole.USER, index_version="v1")
    v_hits_30 = engine.vector_store.search(q_vec, acl_u30, top_k=10)
    b_hits_30 = engine.bm25_store.search("发薪日 绩效系数 奖金池", acl_u30, top_k=10)
    assert {h.chunk.doc_id for h in v_hits_30} == {"pub-a"}
    assert {h.chunk.doc_id for h in b_hits_30} == {"pub-a"}

    # User 20 in tenant-a (granted on sel-a): sees pub-a & sel-a, NEVER priv-a or pub-b
    acl_u20 = AclContext(tenant_id="tenant-a", user_id=20, role=UserRole.EMPLOYEE, index_version="v1")
    v_ids_20 = {h.chunk.doc_id for h in engine.vector_store.search(q_vec, acl_u20, top_k=10)}
    b_ids_20 = {h.chunk.doc_id for h in engine.bm25_store.search("发薪日 绩效系数 奖金池", acl_u20, top_k=10)}
    assert v_ids_20 == {"pub-a", "sel-a"}
    assert b_ids_20 == {"pub-a", "sel-a"}

    # User 10 in tenant-a (owner of priv-a & sel-a): sees all 3 tenant-a docs, NEVER tenant-b
    acl_u10 = AclContext(tenant_id="tenant-a", user_id=10, role=UserRole.USER, index_version="v1")
    v_ids_10 = {h.chunk.doc_id for h in engine.vector_store.search(q_vec, acl_u10, top_k=10)}
    assert v_ids_10 == {"pub-a", "priv-a", "sel-a"}

    # Tenant-a ADMIN sees all tenant-a docs, NEVER tenant-b
    acl_admin_a = AclContext(tenant_id="tenant-a", user_id=1, role=UserRole.ADMIN, index_version="v1")
    v_ids_admin = {h.chunk.doc_id for h in engine.vector_store.search(q_vec, acl_admin_a, top_k=10)}
    assert v_ids_admin == {"pub-a", "priv-a", "sel-a"}


def test_elasticsearch_and_qdrant_native_acl_filter_builders() -> None:
    acl = AclContext(tenant_id="acme", user_id=18, role=UserRole.USER, index_version="v2")

    # Elasticsearch native bool.must + bool.filter DSL
    dsl = ElasticsearchBM25Store.build_search_dsl("报销标准", acl, top_k=15)
    flt = dsl["query"]["bool"]["filter"]
    assert {"term": {"tenant_id": "acme"}} in flt
    assert {"term": {"index_version": "v2"}} in flt
    acl_bool = [c for c in flt if "bool" in c][0]["bool"]
    assert acl_bool["minimum_should_match"] == 1
    assert {"term": {"visibility": "TENANT_PUBLIC"}} in acl_bool["should"]
    assert {"term": {"owner_user_id": 18}} in acl_bool["should"]

    # Qdrant native Filter(must=[tenant_id, index_version, Filter(should=...)])
    from qdrant_client import models

    dummy_store = QdrantVectorStore.__new__(QdrantVectorStore)
    dummy_store._models = models
    q_filter = dummy_store.build_acl_filter(acl)
    assert len(q_filter.must) == 3
    assert q_filter.must[0].key == "tenant_id"
    assert q_filter.must[1].key == "index_version"
    assert len(q_filter.must[2].should) == 3


def test_rrf_metadata_coarse_rank_and_reranker() -> None:
    expired_chunk = ChunkRecord(
        chunk_id="old:c0",
        doc_id="old",
        tenant_id="t1",
        index_version="v1",
        source="old.md",
        title="旧版差旅报销",
        section_path="旧版差旅报销",
        text="旧版一线城市住宿报销标准为500元每晚。",
        raw_text="旧版一线城市住宿报销标准为500元每晚。",
        page=1,
        line_start=1,
        line_end=3,
        char_start=0,
        char_end=25,
        visibility=Visibility.TENANT_PUBLIC,
        owner_user_id=1,
        priority=0.8,
        effective_from="2022-01-01",
        effective_to="2023-12-31",
        updated_at="2022-06-01",
    )
    active_chunk = ChunkRecord(
        chunk_id="new:c0",
        doc_id="new",
        tenant_id="t1",
        index_version="v1",
        source="new.md",
        title="2026差旅报销制度",
        section_path="2026差旅报销制度 > 住宿标准",
        text="一线城市住宿报销标准为650元每晚，需附电子专票。",
        raw_text="一线城市住宿报销标准为650元每晚，需附电子专票。",
        page=1,
        line_start=1,
        line_end=3,
        char_start=0,
        char_end=28,
        visibility=Visibility.TENANT_PUBLIC,
        owner_user_id=1,
        priority=2.0,
        effective_from="2025-01-01",
        effective_to="2027-12-31",
        updated_at="2026-03-01",
    )

    # Give identical RRF ranks to isolate metadata coarse ranking
    fused = rrf_fuse(
        [RetrievalHit(expired_chunk, 0.8, 1), RetrievalHit(active_chunk, 0.8, 2)],
        [RetrievalHit(active_chunk, 6.0, 1), RetrievalHit(expired_chunk, 6.0, 2)],
    )
    assert len(fused) == 2

    coarsed = coarse_rank(
        "一线城市住宿报销标准是多少",
        fused,
        top_n=2,
        today=date(2026, 6, 15),
    )
    # Active, higher-authority, heading-matched chunk MUST win coarse ranking
    assert coarsed[0].chunk.chunk_id == "new:c0"
    assert coarsed[0].coarse_score > coarsed[1].coarse_score
