from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class Visibility(str, Enum):
    PRIVATE = "PRIVATE"
    SELECTED_USERS = "SELECTED_USERS"
    TENANT_PUBLIC = "TENANT_PUBLIC"


class UserRole(str, Enum):
    USER = "USER"
    EMPLOYEE = "EMPLOYEE"
    ADMIN = "ADMIN"


class JobState(str, Enum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class AclContext(BaseModel):
    tenant_id: str = Field(..., min_length=1, max_length=64)
    user_id: int = Field(default=0)
    role: UserRole = Field(default=UserRole.USER)
    index_version: str = Field(default="v1")


class DocumentInput(BaseModel):
    doc_id: str = Field(..., min_length=1, max_length=128)
    source_path: str | None = None
    content: str | None = None
    file_name: str = Field(default="document.md")
    title: str | None = None
    visibility: Visibility = Field(default=Visibility.TENANT_PUBLIC)
    owner_user_id: int = Field(default=0)
    granted_user_ids: list[int] = Field(default_factory=list)
    priority: float = Field(default=1.0, ge=0.1, le=5.0)
    effective_from: str | None = None
    effective_to: str | None = None
    updated_at: str | None = None
    content_hash: str | None = None


class IngestRequest(BaseModel):
    tenant_id: str = Field(..., min_length=1, max_length=64)
    documents: list[DocumentInput] = Field(default_factory=list)
    deleted_doc_ids: list[str] = Field(default_factory=list)
    target_version: str | None = None
    create_new_version: bool = False
    full_sync: bool = False
    batch_size: int = Field(default=32, ge=1, le=256)


class IngestDiffStats(BaseModel):
    added: int = 0
    updated: int = 0
    skipped_unchanged: int = 0
    deleted: int = 0
    total_chunks_upserted: int = 0
    total_chunks_deleted: int = 0
    index_version: str = "v1"


class IngestJobStatus(BaseModel):
    job_id: str
    tenant_id: str
    status: JobState
    progress_pct: float = 0.0
    index_version: str = "v1"
    stats: IngestDiffStats = Field(default_factory=IngestDiffStats)
    error: str | None = None
    created_at: str
    finished_at: str | None = None
    trace_id: str = ""


class DocumentAclUpdateRequest(BaseModel):
    tenant_id: str = Field(..., min_length=1, max_length=64)
    doc_id: str = Field(..., min_length=1, max_length=128)
    visibility: Visibility
    owner_user_id: int
    granted_user_ids: list[int] = Field(default_factory=list)
    index_version: str | None = None


class DocumentDeleteRequest(BaseModel):
    tenant_id: str = Field(..., min_length=1, max_length=64)
    doc_id: str = Field(..., min_length=1, max_length=128)
    index_version: str | None = None


class ChatTurn(BaseModel):
    role: Literal["user", "assistant", "system"]
    content: str


class QueryRequest(BaseModel):
    tenant_id: str = Field(..., min_length=1, max_length=64)
    user_id: int = Field(default=0)
    role: UserRole = Field(default=UserRole.USER)
    question: str = Field(..., min_length=1, max_length=4000)
    top_k: int = Field(default=5, ge=1, le=20)
    history: list[ChatTurn] = Field(default_factory=list)
    force_version: str | None = None
    canary_header: str | None = None
    bypass_cache: bool = False
    ablation_mode: Literal[
        "full", "dense_only", "bm25_only", "hybrid_rrf"
    ] = "full"


class CitationScoreBreakdown(BaseModel):
    dense: float = 0.0
    bm25: float = 0.0
    rrf: float = 0.0
    coarse: float = 0.0
    rerank: float = 0.0
    final: float = 0.0


class Citation(BaseModel):
    index: int
    doc_id: str
    chunk_id: str
    source: str
    title: str
    section_path: str
    page: int | None = None
    lines: list[int] = Field(default_factory=list)
    char_range: list[int] = Field(default_factory=list)
    quote: str
    scores: CitationScoreBreakdown = Field(default_factory=CitationScoreBreakdown)


class StageLatenciesMs(BaseModel):
    cache: float = 0.0
    dense_recall: float = 0.0
    bm25_recall: float = 0.0
    rrf_coarse: float = 0.0
    rerank: float = 0.0
    generation: float = 0.0
    total: float = 0.0


class QueryTrace(BaseModel):
    trace_id: str
    cache_hit: bool = False
    cache_match_type: str = "miss"
    index_version: str = "v1"
    canary_routed: bool = False
    stage_latencies_ms: StageLatenciesMs = Field(default_factory=StageLatenciesMs)
    candidate_counts: dict[str, int] = Field(default_factory=dict)
    top_confidence: float = 0.0
    dynamic_threshold: float = 0.45
    ablation_mode: str = "full"


class QueryResponse(BaseModel):
    trace_id: str
    answer: str
    refused: bool = False
    need_human_review: bool = False
    refusal_reason: str | None = None
    general_fallback_reply: str | None = None
    citations: list[Citation] = Field(default_factory=list)
    trace: QueryTrace


class DocumentPreviewRequest(BaseModel):
    tenant_id: str = Field(..., min_length=1, max_length=64)
    doc_id: str = Field(..., min_length=1, max_length=128)
    source_path: str | None = None
    line_start: int | None = Field(default=None, ge=1)
    line_end: int | None = Field(default=None, ge=1)
    context_lines: int = Field(default=12, ge=0, le=100)


class DocumentPreviewLine(BaseModel):
    line_no: int
    text: str
    highlighted: bool = False


class DocumentPreviewResponse(BaseModel):
    doc_id: str
    source: str
    total_lines: int
    line_start: int
    line_end: int
    lines: list[DocumentPreviewLine]


class IndexVersionInfo(BaseModel):
    version: str
    status: Literal["ACTIVE", "CANARY", "STAGED", "ARCHIVED"]
    doc_count: int = 0
    chunk_count: int = 0
    created_at: str
    promoted_at: str | None = None


class VersionRegistryResponse(BaseModel):
    tenant_id: str
    active_version: str
    canary_version: str | None = None
    canary_ratio: float = 0.0
    canary_user_ids: list[int] = Field(default_factory=list)
    previous_active_version: str | None = None
    versions: list[IndexVersionInfo] = Field(default_factory=list)


class CanaryConfigRequest(BaseModel):
    tenant_id: str = Field(..., min_length=1, max_length=64)
    canary_version: str | None = None
    canary_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    canary_user_ids: list[int] = Field(default_factory=list)


class PromoteVersionRequest(BaseModel):
    tenant_id: str = Field(..., min_length=1, max_length=64)
    version: str | None = None


class RollbackVersionRequest(BaseModel):
    tenant_id: str = Field(..., min_length=1, max_length=64)
    target_version: str | None = None


class HealthResponse(BaseModel):
    status: str
    service: str
    version: str
    vector_backend: str
    bm25_backend: str
    embedding_backend: str
    reranker_backend: str
    redis_enabled: bool
    cache_stats: dict[str, Any] = Field(default_factory=dict)
