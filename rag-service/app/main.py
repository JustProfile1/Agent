from __future__ import annotations

import hmac
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, status

from app.cache.semantic_cache import SemanticCache
from app.config import Settings, get_settings
from app.generation.pipeline import RagPipeline
from app.ingestion.indexer import IncrementalIndexer
from app.ingestion.version_manager import VersionManager
from app.retrieval.bm25_store import BaseBM25Store, create_bm25_store
from app.retrieval.embeddings import BaseEmbedder, create_embedder
from app.retrieval.ranker import CrossEncoderReranker
from app.retrieval.vector_store import BaseVectorStore, create_vector_store
from app.schemas import (
    CanaryConfigRequest,
    DocumentAclUpdateRequest,
    DocumentDeleteRequest,
    DocumentPreviewRequest,
    DocumentPreviewResponse,
    HealthResponse,
    IngestDiffStats,
    IngestJobStatus,
    IngestRequest,
    PromoteVersionRequest,
    QueryRequest,
    QueryResponse,
    RollbackVersionRequest,
    VersionRegistryResponse,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)


@dataclass
class EngineContainer:
    settings: Settings
    embedder: BaseEmbedder
    vector_store: BaseVectorStore
    bm25_store: BaseBM25Store
    reranker: CrossEncoderReranker
    version_manager: VersionManager
    semantic_cache: SemanticCache
    indexer: IncrementalIndexer
    pipeline: RagPipeline


def build_engine(settings: Settings) -> EngineContainer:
    embedder = create_embedder(
        backend=settings.embedding_backend,
        model_name=settings.embedding_model,
        dim=settings.embedding_dim,
    )
    vector_store = create_vector_store(
        backend=settings.vector_backend,
        qdrant_url=settings.qdrant_url,
        qdrant_collection=settings.qdrant_collection,
        dim=embedder.dim,
    )
    bm25_store = create_bm25_store(
        backend=settings.bm25_backend,
        es_url=settings.elasticsearch_url,
        es_index=settings.elasticsearch_index,
    )
    reranker = CrossEncoderReranker(
        backend=settings.reranker_backend,
        model_name=settings.reranker_model,
    )
    version_manager = VersionManager(settings.data_path)
    semantic_cache = SemanticCache(
        redis_enabled=settings.redis_enabled,
        redis_url=settings.redis_url,
        similarity_threshold=settings.semantic_cache_threshold,
        ttl_seconds=settings.semantic_cache_ttl_seconds,
        max_entries_per_bucket=settings.semantic_cache_max_entries_per_bucket,
    )
    indexer = IncrementalIndexer(
        data_dir=settings.data_path,
        embedder=embedder,
        vector_store=vector_store,
        bm25_store=bm25_store,
        version_manager=version_manager,
        semantic_cache=semantic_cache,
        chunk_size=settings.chunk_size,
        chunk_overlap=settings.chunk_overlap,
    )
    pipeline = RagPipeline(
        settings=settings,
        embedder=embedder,
        vector_store=vector_store,
        bm25_store=bm25_store,
        reranker=reranker,
        version_manager=version_manager,
        semantic_cache=semantic_cache,
    )
    return EngineContainer(
        settings=settings,
        embedder=embedder,
        vector_store=vector_store,
        bm25_store=bm25_store,
        reranker=reranker,
        version_manager=version_manager,
        semantic_cache=semantic_cache,
        indexer=indexer,
        pipeline=pipeline,
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    engine = build_engine(cfg)

    app = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        description=(
            "Production-grade Multi-Tenant RAG Inference & Incremental Indexing Service "
            "featuring native ACL pre-filtering (Qdrant/FAISS + Elasticsearch/BM25), "
            "RRF + metadata coarse ranking + Cross-Encoder reranking, Redis Hot-QA semantic cache, "
            "canary index versioning, and dynamic anti-hallucination confidence gating."
        ),
    )
    app.state.engine = engine

    @app.middleware("http")
    async def trace_id_middleware(request: Request, call_next: Any) -> Response:
        incoming = request.headers.get("X-Trace-Id", "").strip()
        trace_id = incoming if incoming else str(uuid.uuid4())
        request.state.trace_id = trace_id
        response: Response = await call_next(request)
        response.headers["X-Trace-Id"] = trace_id
        return response

    def verify_internal_key(
        x_rag_internal_key: str | None = Header(default=None, alias="X-RAG-Internal-Key")
    ) -> None:
        expected = cfg.internal_api_key
        if not expected:
            return
        if not x_rag_internal_key or not hmac.compare_digest(x_rag_internal_key, expected):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing X-RAG-Internal-Key header",
            )

    @app.get("/api/v1/health", response_model=HealthResponse, tags=["Observability"])
    def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            service=cfg.app_name,
            version=cfg.app_version,
            vector_backend=cfg.vector_backend,
            bm25_backend=cfg.bm25_backend,
            embedding_backend=cfg.embedding_backend,
            reranker_backend=engine.reranker.backend,
            redis_enabled=engine.semantic_cache.backend_name == "redis",
            cache_stats=engine.semantic_cache.stats(),
        )

    @app.get(
        "/api/v1/metrics",
        dependencies=[Depends(verify_internal_key)],
        tags=["Observability"],
    )
    def metrics() -> dict[str, Any]:
        return engine.pipeline.metrics_snapshot()

    @app.post(
        "/api/v1/ingest/sync",
        response_model=IngestDiffStats,
        dependencies=[Depends(verify_internal_key)],
        tags=["Ingestion"],
    )
    def ingest_sync(payload: IngestRequest) -> IngestDiffStats:
        try:
            return engine.indexer.ingest_sync(payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post(
        "/api/v1/ingest/async",
        response_model=IngestJobStatus,
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(verify_internal_key)],
        tags=["Ingestion"],
    )
    def ingest_async(payload: IngestRequest, request: Request) -> IngestJobStatus:
        return engine.indexer.submit_async(payload, trace_id=request.state.trace_id)

    @app.get(
        "/api/v1/ingest/jobs/{job_id}",
        response_model=IngestJobStatus,
        dependencies=[Depends(verify_internal_key)],
        tags=["Ingestion"],
    )
    def get_ingest_job(job_id: str) -> IngestJobStatus:
        job = engine.indexer.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
        return job

    @app.post(
        "/api/v1/documents/acl",
        dependencies=[Depends(verify_internal_key)],
        tags=["Documents"],
    )
    def update_document_acl(payload: DocumentAclUpdateRequest) -> dict[str, Any]:
        return engine.indexer.update_document_acl(payload)

    @app.post(
        "/api/v1/documents/delete",
        dependencies=[Depends(verify_internal_key)],
        tags=["Documents"],
    )
    def delete_document(payload: DocumentDeleteRequest) -> dict[str, Any]:
        return engine.indexer.delete_document(payload)

    @app.post(
        "/api/v1/documents/preview",
        response_model=DocumentPreviewResponse,
        dependencies=[Depends(verify_internal_key)],
        tags=["Documents"],
    )
    def preview_document(payload: DocumentPreviewRequest) -> DocumentPreviewResponse:
        try:
            return engine.indexer.preview_document(payload)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post(
        "/api/v1/query",
        response_model=QueryResponse,
        dependencies=[Depends(verify_internal_key)],
        tags=["Query"],
    )
    def query_rag(
        payload: QueryRequest,
        request: Request,
        x_rag_canary: str | None = Header(default=None, alias="X-RAG-Canary"),
    ) -> QueryResponse:
        effective_payload = payload
        if x_rag_canary and not payload.canary_header:
            effective_payload = payload.model_copy(update={"canary_header": x_rag_canary})
        return engine.pipeline.query(effective_payload, trace_id=request.state.trace_id)

    @app.get(
        "/api/v1/index/versions",
        response_model=VersionRegistryResponse,
        dependencies=[Depends(verify_internal_key)],
        tags=["Index Governance"],
    )
    def list_index_versions(tenant_id: str) -> VersionRegistryResponse:
        return engine.version_manager.list_versions(tenant_id)

    @app.post(
        "/api/v1/index/canary",
        response_model=VersionRegistryResponse,
        dependencies=[Depends(verify_internal_key)],
        tags=["Index Governance"],
    )
    def configure_canary(payload: CanaryConfigRequest) -> VersionRegistryResponse:
        try:
            res = engine.version_manager.configure_canary(
                payload.tenant_id,
                canary_version=payload.canary_version,
                canary_ratio=payload.canary_ratio,
                canary_user_ids=payload.canary_user_ids,
            )
            engine.semantic_cache.invalidate_tenant(payload.tenant_id)
            return res
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post(
        "/api/v1/index/promote",
        response_model=VersionRegistryResponse,
        dependencies=[Depends(verify_internal_key)],
        tags=["Index Governance"],
    )
    def promote_version(payload: PromoteVersionRequest) -> VersionRegistryResponse:
        try:
            res = engine.version_manager.promote(payload.tenant_id, payload.version)
            engine.semantic_cache.invalidate_tenant(payload.tenant_id)
            return res
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post(
        "/api/v1/index/rollback",
        response_model=VersionRegistryResponse,
        dependencies=[Depends(verify_internal_key)],
        tags=["Index Governance"],
    )
    def rollback_version(payload: RollbackVersionRequest) -> VersionRegistryResponse:
        try:
            res = engine.version_manager.rollback(
                payload.tenant_id, payload.target_version
            )
            engine.semantic_cache.invalidate_tenant(payload.tenant_id)
            return res
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return app


app = create_app()
