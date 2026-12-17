from __future__ import annotations

import json
import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.cache.semantic_cache import SemanticCache
from app.ingestion.chunker import ChunkRecord, chunk_document
from app.ingestion.parser import (
    compute_sha256_bytes,
    compute_sha256_text,
    parse_document,
)
from app.ingestion.version_manager import VersionManager
from app.retrieval.bm25_store import BaseBM25Store
from app.retrieval.embeddings import BaseEmbedder
from app.retrieval.vector_store import BaseVectorStore
from app.schemas import (
    DocumentAclUpdateRequest,
    DocumentDeleteRequest,
    DocumentInput,
    DocumentPreviewLine,
    DocumentPreviewRequest,
    DocumentPreviewResponse,
    IngestDiffStats,
    IngestJobStatus,
    IngestRequest,
    JobState,
)

logger = logging.getLogger(__name__)


class IncrementalIndexer:
    """
    Content SHA-256 hash incremental diffing & asynchronous batch indexing engine.

    - Compares incoming document SHA-256 content hashes against persisted per-(tenant, version) manifest.
    - Skips unchanged documents (0 re-parse, 0 re-embed cost).
    - Performs metadata-only ACL updates if content_hash is identical but visibility/grants changed.
    - Upserts only added/modified documents and deletes removed documents in batches.
    - Automatically invalidates tenant semantic cache upon mutations.
    """

    def __init__(
        self,
        *,
        data_dir: Path,
        embedder: BaseEmbedder,
        vector_store: BaseVectorStore,
        bm25_store: BaseBM25Store,
        version_manager: VersionManager,
        semantic_cache: SemanticCache,
        chunk_size: int = 480,
        chunk_overlap: int = 80,
    ) -> None:
        self.data_dir = data_dir
        self.manifests_dir = data_dir / "manifests"
        self.previews_dir = data_dir / "previews"
        self.manifests_dir.mkdir(parents=True, exist_ok=True)
        self.previews_dir.mkdir(parents=True, exist_ok=True)

        self.embedder = embedder
        self.vector_store = vector_store
        self.bm25_store = bm25_store
        self.version_manager = version_manager
        self.semantic_cache = semantic_cache
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap

        self._lock = threading.RLock()
        self._jobs: dict[str, IngestJobStatus] = {}
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="rag-ingest")

    def _manifest_path(self, tenant_id: str, index_version: str) -> Path:
        safe_tenant = tenant_id.replace("/", "_").replace("\\", "_")
        safe_ver = index_version.replace("/", "_").replace("\\", "_")
        return self.manifests_dir / f"{safe_tenant}__{safe_ver}.json"

    def _load_manifest(self, tenant_id: str, index_version: str) -> dict[str, dict[str, Any]]:
        path = self._manifest_path(tenant_id, index_version)
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_manifest(
        self, tenant_id: str, index_version: str, manifest: dict[str, dict[str, Any]]
    ) -> None:
        path = self._manifest_path(tenant_id, index_version)
        path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    def _preview_path(self, tenant_id: str, doc_id: str) -> Path:
        tdir = self.previews_dir / tenant_id.replace("/", "_")
        tdir.mkdir(parents=True, exist_ok=True)
        safe_doc = doc_id.replace("/", "_").replace("\\", "_")
        return tdir / f"{safe_doc}.txt"

    @staticmethod
    def _compute_input_hash(doc: DocumentInput) -> str:
        if doc.content_hash:
            return doc.content_hash
        if doc.source_path and Path(doc.source_path).exists():
            return compute_sha256_bytes(Path(doc.source_path).read_bytes())
        if doc.content is not None:
            normalized = doc.content.replace("\r\n", "\n").replace("\r", "\n")
            return compute_sha256_text(normalized)
        raise ValueError(f"Document '{doc.doc_id}' requires either valid source_path or content.")

    @staticmethod
    def _acl_matches(entry: dict[str, Any], doc: DocumentInput) -> bool:
        return (
            entry.get("visibility") == doc.visibility.value
            and int(entry.get("owner_user_id", 0)) == doc.owner_user_id
            and sorted(int(x) for x in entry.get("granted_user_ids", []))
            == sorted(int(x) for x in doc.granted_user_ids)
            and float(entry.get("priority", 1.0)) == float(doc.priority)
            and entry.get("effective_from") == doc.effective_from
            and entry.get("effective_to") == doc.effective_to
        )

    def ingest_sync(
        self,
        request: IngestRequest,
        *,
        job: IngestJobStatus | None = None,
    ) -> IngestDiffStats:
        """Execute incremental SHA-256 diff ingestion synchronously."""
        tenant_id = request.tenant_id
        version = self.version_manager.create_or_get_version(
            tenant_id,
            target_version=request.target_version,
            create_new=request.create_new_version,
        )
        manifest = self._load_manifest(tenant_id, version)
        stats = IngestDiffStats(index_version=version)

        # Determine deletions (explicit + full_sync diff)
        to_delete: set[str] = set(request.deleted_doc_ids)
        if request.full_sync:
            incoming_ids = {d.doc_id for d in request.documents}
            for existing_id in list(manifest.keys()):
                if existing_id not in incoming_ids:
                    to_delete.add(existing_id)

        total_steps = max(1, len(request.documents) + len(to_delete))
        done_steps = 0

        # 1. Process deletions first
        for doc_id in to_delete:
            if doc_id in manifest:
                vec_del = self.vector_store.delete_document(tenant_id, doc_id, version)
                self.bm25_store.delete_document(tenant_id, doc_id, version)
                manifest.pop(doc_id, None)
                stats.deleted += 1
                stats.total_chunks_deleted += vec_del
            done_steps += 1
            if job is not None:
                job.progress_pct = round(min(99.0, 100.0 * done_steps / total_steps), 1)

        # 2. Classify incoming documents via content SHA-256 diff
        pending_chunks: list[ChunkRecord] = []
        mutated = stats.deleted > 0

        def _flush_batch() -> None:
            nonlocal pending_chunks
            if not pending_chunks:
                return
            texts = [c.text for c in pending_chunks]
            vectors = self.embedder.embed_documents(texts)
            self.vector_store.upsert(pending_chunks, vectors)
            self.bm25_store.upsert(pending_chunks)
            stats.total_chunks_upserted += len(pending_chunks)
            pending_chunks = []

        for doc in request.documents:
            content_hash = self._compute_input_hash(doc)
            existing = manifest.get(doc.doc_id)

            if existing is not None and existing.get("content_hash") == content_hash:
                if self._acl_matches(existing, doc):
                    stats.skipped_unchanged += 1
                else:
                    # Metadata-only ACL update (zero re-embedding!)
                    self.vector_store.update_acl(
                        tenant_id,
                        doc.doc_id,
                        version,
                        doc.visibility,
                        doc.owner_user_id,
                        doc.granted_user_ids,
                    )
                    self.bm25_store.update_acl(
                        tenant_id,
                        doc.doc_id,
                        version,
                        doc.visibility,
                        doc.owner_user_id,
                        doc.granted_user_ids,
                    )
                    existing["visibility"] = doc.visibility.value
                    existing["owner_user_id"] = doc.owner_user_id
                    existing["granted_user_ids"] = list(doc.granted_user_ids)
                    existing["priority"] = doc.priority
                    existing["effective_from"] = doc.effective_from
                    existing["effective_to"] = doc.effective_to
                    stats.updated += 1
                    mutated = True
            else:
                parsed = parse_document(
                    source_path=doc.source_path,
                    content=doc.content,
                    file_name=doc.file_name,
                    title=doc.title,
                )
                doc_with_hash = doc.model_copy(update={"content_hash": content_hash})
                chunks = chunk_document(
                    parsed,
                    doc_with_hash,
                    tenant_id=tenant_id,
                    index_version=version,
                    chunk_size=self.chunk_size,
                    chunk_overlap=self.chunk_overlap,
                )

                if existing is not None:
                    old_del = self.vector_store.delete_document(tenant_id, doc.doc_id, version)
                    self.bm25_store.delete_document(tenant_id, doc.doc_id, version)
                    stats.total_chunks_deleted += old_del
                    stats.updated += 1
                else:
                    stats.added += 1

                # Persist normalized text snapshot for coordinate-accurate preview
                self._preview_path(tenant_id, doc.doc_id).write_text(
                    parsed.normalized_text, encoding="utf-8"
                )

                pending_chunks.extend(chunks)
                if len(pending_chunks) >= request.batch_size:
                    _flush_batch()

                manifest[doc.doc_id] = {
                    "doc_id": doc.doc_id,
                    "content_hash": content_hash,
                    "chunk_count": len(chunks),
                    "source_path": doc.source_path or doc.file_name,
                    "title": doc.title or parsed.title,
                    "visibility": doc.visibility.value,
                    "owner_user_id": doc.owner_user_id,
                    "granted_user_ids": list(doc.granted_user_ids),
                    "priority": doc.priority,
                    "effective_from": doc.effective_from,
                    "effective_to": doc.effective_to,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
                mutated = True

            done_steps += 1
            if job is not None:
                job.progress_pct = round(min(99.0, 100.0 * done_steps / total_steps), 1)

        _flush_batch()
        self._save_manifest(tenant_id, version, manifest)

        total_chunks = sum(int(m.get("chunk_count", 0)) for m in manifest.values())
        self.version_manager.record_stats(
            tenant_id, version, doc_count=len(manifest), chunk_count=total_chunks
        )

        if mutated:
            self.semantic_cache.invalidate_tenant(tenant_id)

        return stats

    def submit_async(self, request: IngestRequest, trace_id: str = "") -> IngestJobStatus:
        """Enqueue an asynchronous batched incremental indexing job."""
        job_id = str(uuid.uuid4())
        target_ver = request.target_version or (
            "pending-new"
            if request.create_new_version
            else self.version_manager.get_active_version(request.tenant_id)
        )
        job = IngestJobStatus(
            job_id=job_id,
            tenant_id=request.tenant_id,
            status=JobState.QUEUED,
            progress_pct=0.0,
            index_version=target_ver,
            created_at=datetime.now(timezone.utc).isoformat(),
            trace_id=trace_id,
        )
        with self._lock:
            self._jobs[job_id] = job

        def _worker() -> None:
            job.status = JobState.RUNNING
            try:
                stats = self.ingest_sync(request, job=job)
                job.stats = stats
                job.index_version = stats.index_version
                job.progress_pct = 100.0
                job.status = JobState.COMPLETED
            except Exception as exc:
                logger.exception("Async ingest job %s failed", job_id)
                job.error = str(exc)
                job.status = JobState.FAILED
            finally:
                job.finished_at = datetime.now(timezone.utc).isoformat()

        self._executor.submit(_worker)
        return job

    def get_job(self, job_id: str) -> IngestJobStatus | None:
        with self._lock:
            return self._jobs.get(job_id)

    def update_document_acl(self, req: DocumentAclUpdateRequest) -> dict[str, Any]:
        versions = (
            [req.index_version]
            if req.index_version
            else self.version_manager.active_and_canary_versions(req.tenant_id)
        )
        updated_chunks = 0
        for ver in versions:
            updated_chunks += self.vector_store.update_acl(
                req.tenant_id,
                req.doc_id,
                ver,
                req.visibility,
                req.owner_user_id,
                req.granted_user_ids,
            )
            self.bm25_store.update_acl(
                req.tenant_id,
                req.doc_id,
                ver,
                req.visibility,
                req.owner_user_id,
                req.granted_user_ids,
            )
            manifest = self._load_manifest(req.tenant_id, ver)
            if req.doc_id in manifest:
                manifest[req.doc_id]["visibility"] = req.visibility.value
                manifest[req.doc_id]["owner_user_id"] = req.owner_user_id
                manifest[req.doc_id]["granted_user_ids"] = list(req.granted_user_ids)
                self._save_manifest(req.tenant_id, ver, manifest)

        self.semantic_cache.invalidate_tenant(req.tenant_id)
        return {
            "doc_id": req.doc_id,
            "tenant_id": req.tenant_id,
            "versions_updated": versions,
            "chunks_updated": updated_chunks,
        }

    def delete_document(self, req: DocumentDeleteRequest) -> dict[str, Any]:
        versions = (
            [req.index_version]
            if req.index_version
            else self.version_manager.active_and_canary_versions(req.tenant_id)
        )
        deleted_chunks = 0
        for ver in versions:
            deleted_chunks += self.vector_store.delete_document(
                req.tenant_id, req.doc_id, ver
            )
            self.bm25_store.delete_document(req.tenant_id, req.doc_id, ver)
            manifest = self._load_manifest(req.tenant_id, ver)
            if req.doc_id in manifest:
                manifest.pop(req.doc_id, None)
                self._save_manifest(req.tenant_id, ver, manifest)
                total_chunks = sum(int(m.get("chunk_count", 0)) for m in manifest.values())
                self.version_manager.record_stats(
                    req.tenant_id, ver, doc_count=len(manifest), chunk_count=total_chunks
                )

        preview_file = self._preview_path(req.tenant_id, req.doc_id)
        if preview_file.exists():
            preview_file.unlink(missing_ok=True)

        self.semantic_cache.invalidate_tenant(req.tenant_id)
        return {
            "doc_id": req.doc_id,
            "tenant_id": req.tenant_id,
            "versions_updated": versions,
            "chunks_deleted": deleted_chunks,
        }

    def preview_document(self, req: DocumentPreviewRequest) -> DocumentPreviewResponse:
        """Return coordinate-highlighted source document lines for citation verification."""
        preview_file = self._preview_path(req.tenant_id, req.doc_id)
        source_label = req.source_path or req.doc_id
        text = ""

        if preview_file.exists():
            text = preview_file.read_text(encoding="utf-8", errors="replace")
        elif req.source_path and Path(req.source_path).exists():
            parsed = parse_document(source_path=req.source_path)
            text = parsed.normalized_text
        else:
            raise FileNotFoundError(f"Preview snapshot not found for doc_id='{req.doc_id}'")

        all_lines = text.split("\n")
        total = len(all_lines)
        hl_start = max(1, min(total, req.line_start or 1))
        hl_end = max(hl_start, min(total, req.line_end or min(total, hl_start + 15)))
        win_start = max(1, hl_start - req.context_lines)
        win_end = min(total, hl_end + req.context_lines)

        lines = [
            DocumentPreviewLine(
                line_no=line_no,
                text=all_lines[line_no - 1],
                highlighted=(hl_start <= line_no <= hl_end),
            )
            for line_no in range(win_start, win_end + 1)
        ]
        return DocumentPreviewResponse(
            doc_id=req.doc_id,
            source=source_label,
            total_lines=total,
            line_start=hl_start,
            line_end=hl_end,
            lines=lines,
        )
