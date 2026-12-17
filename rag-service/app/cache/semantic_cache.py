from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Any

import numpy as np

from app.schemas import AclContext, UserRole

logger = logging.getLogger(__name__)

WS_RE = re.compile(r"\s+")


def normalize_query(query: str) -> str:
    return WS_RE.sub(" ", query.strip().lower())


@dataclass
class _CacheEntry:
    query_norm: str
    embedding: list[float]
    payload: dict[str, Any]
    expires_at: float


class SemanticCache:
    """
    Hot-QA Semantic Cache backed by Redis (with clean thread-safe in-memory fallback).

    Security & Isolation Guarantees:
    - Every entry is strictly partitioned by `(tenant_id, acl_fingerprint, index_version)`.
    - Exact normalized query hit is O(1); semantic hit requires cosine similarity >= threshold (0.95).
    - Any document ingest, update, delete, ACL change, or index version promotion/rollback
      invokes `invalidate_tenant(tenant_id)` to prevent stale or unauthorized leakage.
    """

    KEY_PREFIX = "rag:semcache"

    def __init__(
        self,
        *,
        redis_enabled: bool = False,
        redis_url: str = "redis://127.0.0.1:6379/0",
        similarity_threshold: float = 0.95,
        ttl_seconds: int = 3600,
        max_entries_per_bucket: int = 200,
    ) -> None:
        self.similarity_threshold = similarity_threshold
        self.ttl_seconds = ttl_seconds
        self.max_entries_per_bucket = max_entries_per_bucket
        self._lock = threading.RLock()
        self._redis = None
        self._memory_buckets: dict[str, dict[str, _CacheEntry]] = {}
        self._tenant_epochs: dict[str, int] = {}
        self._stats = {
            "hits": 0,
            "exact_hits": 0,
            "semantic_hits": 0,
            "misses": 0,
            "invalidations": 0,
        }

        if redis_enabled and redis_url:
            try:
                import redis

                client = redis.Redis.from_url(redis_url, decode_responses=True, socket_timeout=2.0)
                client.ping()
                self._redis = client
                logger.info("SemanticCache connected to Redis at %s", redis_url)
            except Exception as exc:  # pragma: no cover
                logger.warning("Redis unavailable (%s); SemanticCache using in-memory backend", exc)
                self._redis = None

    @property
    def backend_name(self) -> str:
        return "redis" if self._redis is not None else "memory"

    def _get_epoch(self, tenant_id: str) -> int:
        if self._redis is not None:
            try:
                val = self._redis.get(f"{self.KEY_PREFIX}:epoch:{tenant_id}")
                return int(val) if val else 1
            except Exception:
                pass
        return self._tenant_epochs.get(tenant_id, 1)

    def build_acl_fingerprint(self, acl: AclContext) -> str:
        """
        Compute deterministic isolation fingerprint for (tenant, role, user, tenant_acl_epoch).
        Admins within a tenant share admin scope; non-admin users are strictly user-isolated
        so PRIVATE / SELECTED_USERS answers can never leak across users.
        """
        epoch = self._get_epoch(acl.tenant_id)
        if acl.role == UserRole.ADMIN:
            raw = f"{acl.tenant_id}|ADMIN|epoch:{epoch}"
        else:
            raw = f"{acl.tenant_id}|{acl.role.value}|uid:{acl.user_id}|epoch:{epoch}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    def _bucket_key(self, acl: AclContext) -> str:
        fp = self.build_acl_fingerprint(acl)
        return f"{self.KEY_PREFIX}:{acl.tenant_id}:{fp}:{acl.index_version}"

    @staticmethod
    def _query_hash(norm_q: str) -> str:
        return hashlib.sha256(norm_q.encode("utf-8")).hexdigest()[:24]

    def get(
        self,
        question: str,
        query_embedding: np.ndarray,
        acl: AclContext,
    ) -> tuple[dict[str, Any] | None, str]:
        """Look up exact or semantic (>= threshold) cached response within ACL bucket."""
        norm_q = normalize_query(question)
        q_hash = self._query_hash(norm_q)
        bucket = self._bucket_key(acl)
        q_vec = np.asarray(query_embedding, dtype=np.float32)
        q_norm = float(np.linalg.norm(q_vec))
        if q_norm > 1e-12:
            q_vec = q_vec / q_norm

        if self._redis is not None:
            try:
                return self._get_redis(bucket, q_hash, q_vec)
            except Exception as exc:  # pragma: no cover
                logger.warning("Redis cache get failed (%s); falling back to memory", exc)

        return self._get_memory(bucket, q_hash, q_vec)

    def _get_redis(
        self, bucket: str, q_hash: str, q_vec: np.ndarray
    ) -> tuple[dict[str, Any] | None, str]:
        assert self._redis is not None
        exact_raw = self._redis.hget(bucket, q_hash)
        if exact_raw:
            entry = json.loads(exact_raw)
            with self._lock:
                self._stats["hits"] += 1
                self._stats["exact_hits"] += 1
            return entry["payload"], "exact"

        all_entries = self._redis.hgetall(bucket)
        best_sim = -1.0
        best_payload: dict[str, Any] | None = None
        for raw_val in all_entries.values():
            entry = json.loads(raw_val)
            emb = np.asarray(entry["embedding"], dtype=np.float32)
            if emb.shape != q_vec.shape:
                continue
            sim = float(np.dot(q_vec, emb))
            if sim > best_sim:
                best_sim = sim
                best_payload = entry["payload"]

        if best_payload is not None and best_sim >= self.similarity_threshold:
            with self._lock:
                self._stats["hits"] += 1
                self._stats["semantic_hits"] += 1
            return best_payload, f"semantic({best_sim:.3f})"

        with self._lock:
            self._stats["misses"] += 1
        return None, "miss"

    def _get_memory(
        self, bucket: str, q_hash: str, q_vec: np.ndarray
    ) -> tuple[dict[str, Any] | None, str]:
        now = time.time()
        with self._lock:
            entries = self._memory_buckets.get(bucket)
            if not entries:
                self._stats["misses"] += 1
                return None, "miss"

            # Evict expired
            expired = [k for k, e in entries.items() if e.expires_at <= now]
            for k in expired:
                entries.pop(k, None)

            exact = entries.get(q_hash)
            if exact is not None:
                self._stats["hits"] += 1
                self._stats["exact_hits"] += 1
                return json.loads(json.dumps(exact.payload)), "exact"

            best_sim = -1.0
            best_entry: _CacheEntry | None = None
            for entry in entries.values():
                emb = np.asarray(entry.embedding, dtype=np.float32)
                if emb.shape != q_vec.shape:
                    continue
                sim = float(np.dot(q_vec, emb))
                if sim > best_sim:
                    best_sim = sim
                    best_entry = entry

            if best_entry is not None and best_sim >= self.similarity_threshold:
                self._stats["hits"] += 1
                self._stats["semantic_hits"] += 1
                return json.loads(json.dumps(best_entry.payload)), f"semantic({best_sim:.3f})"

            self._stats["misses"] += 1
            return None, "miss"

    def set(
        self,
        question: str,
        query_embedding: np.ndarray,
        acl: AclContext,
        payload: dict[str, Any],
    ) -> None:
        norm_q = normalize_query(question)
        q_hash = self._query_hash(norm_q)
        bucket = self._bucket_key(acl)
        q_vec = np.asarray(query_embedding, dtype=np.float32)
        q_norm = float(np.linalg.norm(q_vec))
        if q_norm > 1e-12:
            q_vec = q_vec / q_norm
        emb_list = q_vec.tolist()

        if self._redis is not None:
            try:
                serialized = json.dumps(
                    {"query_norm": norm_q, "embedding": emb_list, "payload": payload},
                    ensure_ascii=False,
                )
                pipe = self._redis.pipeline()
                pipe.hset(bucket, q_hash, serialized)
                pipe.expire(bucket, self.ttl_seconds)
                pipe.execute()
                return
            except Exception as exc:  # pragma: no cover
                logger.warning("Redis cache set failed (%s); falling back to memory", exc)

        with self._lock:
            entries = self._memory_buckets.setdefault(bucket, {})
            if len(entries) >= self.max_entries_per_bucket:
                oldest_key = min(entries.items(), key=lambda kv: kv[1].expires_at)[0]
                entries.pop(oldest_key, None)
            entries[q_hash] = _CacheEntry(
                query_norm=norm_q,
                embedding=emb_list,
                payload=json.loads(json.dumps(payload)),
                expires_at=time.time() + self.ttl_seconds,
            )

    def invalidate_tenant(self, tenant_id: str) -> None:
        """Atomically invalidate all cached entries belonging to `tenant_id`."""
        with self._lock:
            self._tenant_epochs[tenant_id] = self._tenant_epochs.get(tenant_id, 1) + 1
            prefix = f"{self.KEY_PREFIX}:{tenant_id}:"
            for key in list(self._memory_buckets.keys()):
                if key.startswith(prefix):
                    self._memory_buckets.pop(key, None)
            self._stats["invalidations"] += 1

        if self._redis is not None:
            try:
                self._redis.incr(f"{self.KEY_PREFIX}:epoch:{tenant_id}")
                pattern = f"{self.KEY_PREFIX}:{tenant_id}:*"
                keys = list(self._redis.scan_iter(match=pattern, count=200))
                if keys:
                    self._redis.delete(*keys)
            except Exception as exc:  # pragma: no cover
                logger.warning("Redis invalidation warning: %s", exc)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total = self._stats["hits"] + self._stats["misses"]
            return {
                "backend": self.backend_name,
                "threshold": self.similarity_threshold,
                "ttl_seconds": self.ttl_seconds,
                "hit_rate": round(self._stats["hits"] / total, 4) if total else 0.0,
                "memory_buckets": len(self._memory_buckets),
                **self._stats,
            }
