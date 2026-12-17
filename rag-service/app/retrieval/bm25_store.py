from __future__ import annotations

import json
import logging
import math
import threading
from abc import ABC, abstractmethod
from collections import Counter
from typing import Any

import httpx

from app.ingestion.chunker import ChunkRecord
from app.retrieval.embeddings import tokenize_mixed
from app.retrieval.vector_store import RetrievalHit, acl_allows
from app.schemas import AclContext, UserRole, Visibility

logger = logging.getLogger(__name__)


class BaseBM25Store(ABC):
    @abstractmethod
    def upsert(self, chunks: list[ChunkRecord]) -> int:
        """Index or replace chunks in BM25 store."""

    @abstractmethod
    def delete_document(self, tenant_id: str, doc_id: str, index_version: str) -> int:
        """Delete all chunks for a document in a tenant & version."""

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
        """Update ACL payload fields in-place."""

    @abstractmethod
    def search(
        self, query: str, acl: AclContext, top_k: int = 20
    ) -> list[RetrievalHit]:
        """BM25 lexical search with native ACL pre-filtering."""


class LocalBM25Store(BaseBM25Store):
    """
    Pure-Python Okapi BM25 inverted index with jieba mixed tokenization,
    field weighting (title/section_path/body), and native ACL pre-filtering.
    """

    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self._lock = threading.RLock()
        self._chunks: dict[tuple[str, str, str], ChunkRecord] = {}
        self._term_freqs: dict[tuple[str, str, str], Counter[str]] = {}
        self._doc_lengths: dict[tuple[str, str, str], int] = {}
        self._inverted: dict[str, set[tuple[str, str, str]]] = {}
        self._doc_keys_by_doc: dict[tuple[str, str, str], set[tuple[str, str, str]]] = {}

    @staticmethod
    def _weighted_tokens(chunk: ChunkRecord) -> list[str]:
        body_toks = tokenize_mixed(chunk.raw_text)
        title_toks = tokenize_mixed(chunk.title)
        sec_toks = tokenize_mixed(chunk.section_path)
        # Field boosts via term multiplicity (compact & faithful to ES multi_match)
        return body_toks + title_toks * 2 + sec_toks * 2

    def _remove_key_locked(self, key: tuple[str, str, str]) -> None:
        chunk = self._chunks.pop(key, None)
        if chunk is None:
            return
        tf = self._term_freqs.pop(key, Counter())
        self._doc_lengths.pop(key, None)
        for term in tf:
            postings = self._inverted.get(term)
            if postings is not None:
                postings.discard(key)
                if not postings:
                    self._inverted.pop(term, None)
        doc_group = (chunk.tenant_id, chunk.index_version, chunk.doc_id)
        if doc_group in self._doc_keys_by_doc:
            self._doc_keys_by_doc[doc_group].discard(key)

    def upsert(self, chunks: list[ChunkRecord]) -> int:
        if not chunks:
            return 0
        with self._lock:
            for chunk in chunks:
                key = (chunk.tenant_id, chunk.index_version, chunk.chunk_id)
                if key in self._chunks:
                    self._remove_key_locked(key)
                toks = self._weighted_tokens(chunk)
                tf = Counter(toks)
                self._chunks[key] = chunk
                self._term_freqs[key] = tf
                self._doc_lengths[key] = max(1, len(toks))
                for term in tf:
                    self._inverted.setdefault(term, set()).add(key)
                doc_group = (chunk.tenant_id, chunk.index_version, chunk.doc_id)
                self._doc_keys_by_doc.setdefault(doc_group, set()).add(key)
            return len(chunks)

    def delete_document(self, tenant_id: str, doc_id: str, index_version: str) -> int:
        with self._lock:
            doc_group = (tenant_id, index_version, doc_id)
            keys = list(self._doc_keys_by_doc.get(doc_group, set()))
            for k in keys:
                self._remove_key_locked(k)
            self._doc_keys_by_doc.pop(doc_group, None)
            return len(keys)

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
            doc_group = (tenant_id, index_version, doc_id)
            keys = list(self._doc_keys_by_doc.get(doc_group, set()))
            for k in keys:
                chunk = self._chunks[k]
                chunk.visibility = visibility
                chunk.owner_user_id = owner_user_id
                chunk.granted_user_ids = list(granted_user_ids)
            return len(keys)

    def search(
        self, query: str, acl: AclContext, top_k: int = 20
    ) -> list[RetrievalHit]:
        q_tokens = tokenize_mixed(query)
        if not q_tokens:
            return []

        with self._lock:
            # Determine authorized corpus slice FIRST (native pre-filter)
            authorized_keys = {
                k for k, chunk in self._chunks.items() if acl_allows(chunk, acl)
            }
            if not authorized_keys:
                return []

            n_docs = len(authorized_keys)
            avgdl = sum(self._doc_lengths[k] for k in authorized_keys) / max(1, n_docs)
            scores: dict[tuple[str, str, str], float] = {}

            for term in set(q_tokens):
                postings = self._inverted.get(term)
                if not postings:
                    continue
                valid_postings = postings & authorized_keys
                df = len(valid_postings)
                if df == 0:
                    continue
                idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
                for key in valid_postings:
                    tf = self._term_freqs[key][term]
                    dl = self._doc_lengths[key]
                    denom = tf + self.k1 * (1.0 - self.b + self.b * (dl / max(1.0, avgdl)))
                    scores[key] = scores.get(key, 0.0) + idf * ((tf * (self.k1 + 1.0)) / denom)

            ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)[:top_k]
            return [
                RetrievalHit(chunk=self._chunks[k], score=float(sc), rank=idx)
                for idx, (k, sc) in enumerate(ranked, start=1)
            ]


class ElasticsearchBM25Store(BaseBM25Store):
    """
    Production Elasticsearch 8 BM25 adapter using native `bool.must` + `bool.filter`
    ACL pre-filtering so unauthorized tenant/private documents are excluded at inverted-index level.
    """

    def __init__(self, base_url: str, index_name: str = "enterprise_rag_bm25") -> None:
        self.base_url = base_url.rstrip("/")
        self.index_name = index_name
        self._client = httpx.Client(base_url=self.base_url, timeout=15.0)
        self._ensure_index()

    def _ensure_index(self) -> None:
        resp = self._client.head(f"/{self.index_name}")
        if resp.status_code == 404:
            mapping = {
                "settings": {"number_of_shards": 1, "number_of_replicas": 0},
                "mappings": {
                    "properties": {
                        "chunk_id": {"type": "keyword"},
                        "doc_id": {"type": "keyword"},
                        "tenant_id": {"type": "keyword"},
                        "index_version": {"type": "keyword"},
                        "visibility": {"type": "keyword"},
                        "owner_user_id": {"type": "long"},
                        "granted_user_ids": {"type": "long"},
                        "title": {"type": "text"},
                        "section_path": {"type": "text"},
                        "raw_text": {"type": "text"},
                        "text": {"type": "text"},
                        "priority": {"type": "float"},
                        "effective_from": {"type": "keyword"},
                        "effective_to": {"type": "keyword"},
                        "updated_at": {"type": "keyword"},
                    }
                },
            }
            self._client.put(f"/{self.index_name}", json=mapping).raise_for_status()

    @staticmethod
    def build_search_dsl(query: str, acl: AclContext, top_k: int = 20) -> dict[str, Any]:
        filter_clauses: list[dict[str, Any]] = [
            {"term": {"tenant_id": acl.tenant_id}},
            {"term": {"index_version": acl.index_version}},
        ]
        if acl.role != UserRole.ADMIN:
            filter_clauses.append(
                {
                    "bool": {
                        "minimum_should_match": 1,
                        "should": [
                            {"term": {"visibility": Visibility.TENANT_PUBLIC.value}},
                            {"term": {"owner_user_id": acl.user_id}},
                            {
                                "bool": {
                                    "must": [
                                        {"term": {"visibility": Visibility.SELECTED_USERS.value}},
                                        {"term": {"granted_user_ids": acl.user_id}},
                                    ]
                                }
                            },
                        ],
                    }
                }
            )
        return {
            "size": top_k,
            "query": {
                "bool": {
                    "must": [
                        {
                            "multi_match": {
                                "query": query,
                                "fields": ["title^2.5", "section_path^2.0", "raw_text^1.0"],
                                "type": "best_fields",
                            }
                        }
                    ],
                    "filter": filter_clauses,
                }
            },
        }

    def upsert(self, chunks: list[ChunkRecord]) -> int:
        if not chunks:
            return 0
        lines: list[str] = []
        for c in chunks:
            es_id = f"{c.tenant_id}:{c.index_version}:{c.chunk_id}"
            lines.append(json.dumps({"index": {"_index": self.index_name, "_id": es_id}}))
            lines.append(json.dumps(c.to_payload(), ensure_ascii=False))
        body = "\n".join(lines) + "\n"
        self._client.post(
            "/_bulk?refresh=true",
            content=body.encode("utf-8"),
            headers={"Content-Type": "application/x-ndjson"},
        ).raise_for_status()
        return len(chunks)

    def delete_document(self, tenant_id: str, doc_id: str, index_version: str) -> int:
        dsl = {
            "query": {
                "bool": {
                    "filter": [
                        {"term": {"tenant_id": tenant_id}},
                        {"term": {"index_version": index_version}},
                        {"term": {"doc_id": doc_id}},
                    ]
                }
            }
        }
        resp = self._client.post(f"/{self.index_name}/_delete_by_query?refresh=true", json=dsl)
        resp.raise_for_status()
        return int(resp.json().get("deleted", 0))

    def update_acl(
        self,
        tenant_id: str,
        doc_id: str,
        index_version: str,
        visibility: Visibility,
        owner_user_id: int,
        granted_user_ids: list[int],
    ) -> int:
        dsl = {
            "script": {
                "lang": "painless",
                "source": (
                    "ctx._source.visibility = params.visibility; "
                    "ctx._source.owner_user_id = params.owner_user_id; "
                    "ctx._source.granted_user_ids = params.granted_user_ids;"
                ),
                "params": {
                    "visibility": visibility.value,
                    "owner_user_id": owner_user_id,
                    "granted_user_ids": list(granted_user_ids),
                },
            },
            "query": {
                "bool": {
                    "filter": [
                        {"term": {"tenant_id": tenant_id}},
                        {"term": {"index_version": index_version}},
                        {"term": {"doc_id": doc_id}},
                    ]
                }
            },
        }
        resp = self._client.post(f"/{self.index_name}/_update_by_query?refresh=true", json=dsl)
        resp.raise_for_status()
        return int(resp.json().get("updated", 0))

    def search(
        self, query: str, acl: AclContext, top_k: int = 20
    ) -> list[RetrievalHit]:
        dsl = self.build_search_dsl(query, acl, top_k=top_k)
        resp = self._client.post(f"/{self.index_name}/_search", json=dsl)
        resp.raise_for_status()
        hits_raw = resp.json().get("hits", {}).get("hits", [])
        hits: list[RetrievalHit] = []
        for rank_idx, item in enumerate(hits_raw, start=1):
            src = item.get("_source")
            if not src:
                continue
            hits.append(
                RetrievalHit(
                    chunk=ChunkRecord.from_payload(src),
                    score=float(item.get("_score") or 0.0),
                    rank=rank_idx,
                )
            )
        return hits


def create_bm25_store(backend: str, es_url: str, es_index: str) -> BaseBM25Store:
    if backend == "elasticsearch" and es_url:
        try:
            return ElasticsearchBM25Store(base_url=es_url, index_name=es_index)
        except Exception as exc:  # pragma: no cover
            logger.warning("Elasticsearch unavailable (%s); falling back to LocalBM25Store", exc)
    return LocalBM25Store()
