from __future__ import annotations

import logging
import threading
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

import faiss
import numpy as np

from app.ingestion.chunker import ChunkRecord
from app.schemas import AclContext, UserRole, Visibility

logger = logging.getLogger(__name__)


@dataclass
class RetrievalHit:
    chunk: ChunkRecord
    score: float
    rank: int


def acl_allows(chunk: ChunkRecord, acl: AclContext) -> bool:
    """
    Strict multi-tenant + index version + 3-level RBAC/ACL check:
    - Tenant & index_version MUST match.
    - ADMIN within the same tenant can access all tenant documents.
    - TENANT_PUBLIC is readable by all users in the tenant.
    - Owner can always read own documents.
    - SELECTED_USERS grants explicit user_id access.
    """
    if chunk.tenant_id != acl.tenant_id:
        return False
    if chunk.index_version != acl.index_version:
        return False
    if acl.role == UserRole.ADMIN:
        return True
    if chunk.visibility == Visibility.TENANT_PUBLIC:
        return True
    if chunk.owner_user_id == acl.user_id:
        return True
    if chunk.visibility == Visibility.SELECTED_USERS and acl.user_id in chunk.granted_user_ids:
        return True
    return False


class BaseVectorStore(ABC):
    @abstractmethod
    def upsert(self, chunks: list[ChunkRecord], vectors: np.ndarray) -> int:
        """Insert or replace chunks with their dense vectors."""

    @abstractmethod
    def delete_document(self, tenant_id: str, doc_id: str, index_version: str) -> int:
        """Delete all chunks belonging to (tenant_id, doc_id, index_version)."""

    @abstractmethod
    def update_acl(
        self,
        tenant_id: str,
        doc_id: str,
        index_version: str,
        visibility: Visibility,
        owner_user_id: int,
        granted_user_ids: list[int],
    ) -> int:
        """Update ACL metadata in-place without re-embedding vectors."""

    @abstractmethod
    def search(
        self, query_vector: np.ndarray, acl: AclContext, top_k: int = 20
    ) -> list[RetrievalHit]:
        """Dense search with NATIVE ACL pre-filtering (never post-filters unauthorized vectors)."""

    @abstractmethod
    def count(self, tenant_id: str | None = None, index_version: str | None = None) -> int:
        """Return active chunk count."""


class FaissVectorStore(BaseVectorStore):
    """
    FAISS dense vector store using native C++ IDSelectorBatch pre-filtering.

    Instead of retrieving top-K globally and post-filtering unauthorized chunks,
    we resolve the exact authorized integer vector IDs from our metadata index
    BEFORE executing `index.search(..., params=SearchParameters(sel=IDSelectorBatch(...)))`.
    """

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim
        self._lock = threading.RLock()
        self._base_index = faiss.IndexFlatIP(dim)
        self._index = faiss.IndexIDMap2(self._base_index)
        self._next_id = 1
        self._id_to_chunk: dict[int, ChunkRecord] = {}
        self._chunk_key_to_id: dict[tuple[str, str, str], int] = {}
        # Secondary inverted index for O(1) tenant+version lookup
        self._scope_to_ids: dict[tuple[str, str], set[int]] = {}
        self._doc_to_ids: dict[tuple[str, str, str], set[int]] = {}

    def _remove_ids_locked(self, ids: list[int]) -> int:
        if not ids:
            return 0
        id_array = np.array(ids, dtype=np.int64)
        self._index.remove_ids(id_array)
        for vid in ids:
            chunk = self._id_to_chunk.pop(vid, None)
            if chunk is not None:
                self._chunk_key_to_id.pop(
                    (chunk.tenant_id, chunk.index_version, chunk.chunk_id), None
                )
                scope_key = (chunk.tenant_id, chunk.index_version)
                if scope_key in self._scope_to_ids:
                    self._scope_to_ids[scope_key].discard(vid)
                doc_key = (chunk.tenant_id, chunk.index_version, chunk.doc_id)
                if doc_key in self._doc_to_ids:
                    self._doc_to_ids[doc_key].discard(vid)
        return len(ids)

    def upsert(self, chunks: list[ChunkRecord], vectors: np.ndarray) -> int:
        if not chunks:
            return 0
        vecs = np.asarray(vectors, dtype=np.float32)
        if vecs.ndim == 1:
            vecs = vecs.reshape(1, -1)
        if vecs.shape[1] != self.dim:
            raise ValueError(f"Expected vector dim {self.dim}, got {vecs.shape[1]}")

        with self._lock:
            # Remove stale copies of same chunk keys first
            stale_ids: list[int] = []
            for c in chunks:
                key = (c.tenant_id, c.index_version, c.chunk_id)
                if key in self._chunk_key_to_id:
                    stale_ids.append(self._chunk_key_to_id[key])
            if stale_ids:
                self._remove_ids_locked(stale_ids)

            assigned_ids = np.arange(
                self._next_id, self._next_id + len(chunks), dtype=np.int64
            )
            self._next_id += len(chunks)
            self._index.add_with_ids(vecs, assigned_ids)

            for vid_np, chunk in zip(assigned_ids, chunks):
                vid = int(vid_np)
                self._id_to_chunk[vid] = chunk
                self._chunk_key_to_id[
                    (chunk.tenant_id, chunk.index_version, chunk.chunk_id)
                ] = vid
                self._scope_to_ids.setdefault(
                    (chunk.tenant_id, chunk.index_version), set()
                ).add(vid)
                self._doc_to_ids.setdefault(
                    (chunk.tenant_id, chunk.index_version, chunk.doc_id), set()
                ).add(vid)
            return len(chunks)

    def delete_document(self, tenant_id: str, doc_id: str, index_version: str) -> int:
        with self._lock:
            doc_key = (tenant_id, index_version, doc_id)
            ids = list(self._doc_to_ids.get(doc_key, set()))
            return self._remove_ids_locked(ids)

    def update_acl(
        self,
        tenant_id: str,
        doc_id: str,
        index_version: str,
        visibility: Visibility,
        owner_user_id: int,
        granted_user_ids: list[int],
    ) -> int:
        with self._lock:
            doc_key = (tenant_id, index_version, doc_id)
            ids = list(self._doc_to_ids.get(doc_key, set()))
            for vid in ids:
                chunk = self._id_to_chunk[vid]
                chunk.visibility = visibility
                chunk.owner_user_id = owner_user_id
                chunk.granted_user_ids = list(granted_user_ids)
            return len(ids)

    def search(
        self, query_vector: np.ndarray, acl: AclContext, top_k: int = 20
    ) -> list[RetrievalHit]:
        with self._lock:
            scope_ids = self._scope_to_ids.get((acl.tenant_id, acl.index_version))
            if not scope_ids:
                return []

            # Pre-filter authorized IDs BEFORE FAISS inner-product search
            allowed_ids = [
                vid
                for vid in scope_ids
                if acl_allows(self._id_to_chunk[vid], acl)
            ]
            if not allowed_ids:
                return []

            k = min(top_k, len(allowed_ids))
            q = np.asarray(query_vector, dtype=np.float32).reshape(1, -1)
            selector = faiss.IDSelectorBatch(np.array(allowed_ids, dtype=np.int64))
            params = faiss.SearchParameters(sel=selector)
            scores, ids = self._index.search(q, k, params=params)

            hits: list[RetrievalHit] = []
            for rank_idx, (score, vid) in enumerate(zip(scores[0], ids[0]), start=1):
                if int(vid) == -1:
                    continue
                chunk = self._id_to_chunk.get(int(vid))
                if chunk is None:
                    continue
                hits.append(RetrievalHit(chunk=chunk, score=float(score), rank=rank_idx))
            return hits

    def count(self, tenant_id: str | None = None, index_version: str | None = None) -> int:
        with self._lock:
            if tenant_id is None and index_version is None:
                return len(self._id_to_chunk)
            total = 0
            for chunk in self._id_to_chunk.values():
                if tenant_id is not None and chunk.tenant_id != tenant_id:
                    continue
                if index_version is not None and chunk.index_version != index_version:
                    continue
                total += 1
            return total


class QdrantVectorStore(BaseVectorStore):
    """
    Production Qdrant adapter using native payload Filter pre-filtering:
      Filter(
        must=[tenant_id == X, index_version == V],
        should=[visibility == TENANT_PUBLIC, owner_user_id == U, granted_user_ids contains U]
      )
    """

    def __init__(self, url: str, collection_name: str, dim: int = 384) -> None:
        from qdrant_client import QdrantClient, models

        self.url = url
        self.collection_name = collection_name
        self.dim = dim
        self._models = models
        self._client = QdrantClient(url=url, timeout=15.0)
        self._ensure_collection()

    def _ensure_collection(self) -> None:
        models = self._models
        if not self._client.collection_exists(self.collection_name):
            self._client.create_collection(
                collection_name=self.collection_name,
                vectors_config=models.VectorParams(
                    size=self.dim, distance=models.Distance.COSINE
                ),
            )
            for field_name, schema in (
                ("tenant_id", models.PayloadSchemaType.KEYWORD),
                ("index_version", models.PayloadSchemaType.KEYWORD),
                ("doc_id", models.PayloadSchemaType.KEYWORD),
                ("visibility", models.PayloadSchemaType.KEYWORD),
                ("owner_user_id", models.PayloadSchemaType.INTEGER),
                ("granted_user_ids", models.PayloadSchemaType.INTEGER),
            ):
                try:
                    self._client.create_payload_index(
                        collection_name=self.collection_name,
                        field_name=field_name,
                        field_schema=schema,
                    )
                except Exception:
                    pass

    @staticmethod
    def _point_id(chunk: ChunkRecord) -> str:
        return str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"{chunk.tenant_id}:{chunk.index_version}:{chunk.chunk_id}",
            )
        )

    def build_acl_filter(self, acl: AclContext) -> Any:
        models = self._models
        must_clauses = [
            models.FieldCondition(
                key="tenant_id", match=models.MatchValue(value=acl.tenant_id)
            ),
            models.FieldCondition(
                key="index_version", match=models.MatchValue(value=acl.index_version)
            ),
        ]
        if acl.role == UserRole.ADMIN:
            return models.Filter(must=must_clauses)

        acl_should = [
            models.FieldCondition(
                key="visibility",
                match=models.MatchValue(value=Visibility.TENANT_PUBLIC.value),
            ),
            models.FieldCondition(
                key="owner_user_id", match=models.MatchValue(value=acl.user_id)
            ),
            models.Filter(
                must=[
                    models.FieldCondition(
                        key="visibility",
                        match=models.MatchValue(value=Visibility.SELECTED_USERS.value),
                    ),
                    models.FieldCondition(
                        key="granted_user_ids",
                        match=models.MatchAny(any=[acl.user_id]),
                    ),
                ]
            ),
        ]
        must_clauses.append(models.Filter(should=acl_should))
        return models.Filter(must=must_clauses)

    def upsert(self, chunks: list[ChunkRecord], vectors: np.ndarray) -> int:
        if not chunks:
            return 0
        models = self._models
        points = [
            models.PointStruct(
                id=self._point_id(chunk),
                vector=vec.tolist(),
                payload=chunk.to_payload(),
            )
            for chunk, vec in zip(chunks, vectors)
        ]
        self._client.upsert(collection_name=self.collection_name, points=points, wait=True)
        return len(points)

    def delete_document(self, tenant_id: str, doc_id: str, index_version: str) -> int:
        models = self._models
        flt = models.Filter(
            must=[
                models.FieldCondition(
                    key="tenant_id", match=models.MatchValue(value=tenant_id)
                ),
                models.FieldCondition(
                    key="index_version", match=models.MatchValue(value=index_version)
                ),
                models.FieldCondition(
                    key="doc_id", match=models.MatchValue(value=doc_id)
                ),
            ]
        )
        self._client.delete(
            collection_name=self.collection_name,
            points_selector=models.FilterSelector(filter=flt),
            wait=True,
        )
        return 1

    def update_acl(
        self,
        tenant_id: str,
        doc_id: str,
        index_version: str,
        visibility: Visibility,
        owner_user_id: int,
        granted_user_ids: list[int],
    ) -> int:
        models = self._models
        flt = models.Filter(
            must=[
                models.FieldCondition(
                    key="tenant_id", match=models.MatchValue(value=tenant_id)
                ),
                models.FieldCondition(
                    key="index_version", match=models.MatchValue(value=index_version)
                ),
                models.FieldCondition(
                    key="doc_id", match=models.MatchValue(value=doc_id)
                ),
            ]
        )
        self._client.set_payload(
            collection_name=self.collection_name,
            payload={
                "visibility": visibility.value,
                "owner_user_id": owner_user_id,
                "granted_user_ids": list(granted_user_ids),
            },
            points=models.FilterSelector(filter=flt),
            wait=True,
        )
        return 1

    def search(
        self, query_vector: np.ndarray, acl: AclContext, top_k: int = 20
    ) -> list[RetrievalHit]:
        acl_filter = self.build_acl_filter(acl)
        response = self._client.query_points(
            collection_name=self.collection_name,
            query=query_vector.tolist(),
            query_filter=acl_filter,
            limit=top_k,
            with_payload=True,
        )
        hits: list[RetrievalHit] = []
        for rank_idx, pt in enumerate(response.points, start=1):
            if not pt.payload:
                continue
            hits.append(
                RetrievalHit(
                    chunk=ChunkRecord.from_payload(pt.payload),
                    score=float(pt.score),
                    rank=rank_idx,
                )
            )
        return hits

    def count(self, tenant_id: str | None = None, index_version: str | None = None) -> int:
        models = self._models
        must = []
        if tenant_id:
            must.append(
                models.FieldCondition(
                    key="tenant_id", match=models.MatchValue(value=tenant_id)
                )
            )
        if index_version:
            must.append(
                models.FieldCondition(
                    key="index_version", match=models.MatchValue(value=index_version)
                )
            )
        res = self._client.count(
            collection_name=self.collection_name,
            count_filter=models.Filter(must=must) if must else None,
            exact=True,
        )
        return int(res.count)


def create_vector_store(
    backend: str, qdrant_url: str, qdrant_collection: str, dim: int
) -> BaseVectorStore:
    if backend == "qdrant" and qdrant_url:
        try:
            return QdrantVectorStore(
                url=qdrant_url, collection_name=qdrant_collection, dim=dim
            )
        except Exception as exc:  # pragma: no cover
            logger.warning("Qdrant unavailable (%s); falling back to FAISS", exc)
    return FaissVectorStore(dim=dim)
