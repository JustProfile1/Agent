from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.schemas import IndexVersionInfo, VersionRegistryResponse


class VersionManager:
    """
    Per-tenant Index Version & Canary (灰度) Traffic Governance Manager.

    Supports:
    - Versioned index builds (v1, v2, v3, ...)
    - Canary traffic splitting by ratio (0.0-1.0), explicit user allowlist, or header override
    - Atomic promote (canary/staged -> active)
    - Instant rollback to previous_active_version or explicit archived version
    """

    def __init__(self, data_dir: Path) -> None:
        self._path = data_dir / "version_registry.json"
        self._lock = threading.RLock()
        self._state: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        if self._path.exists():
            try:
                self._state = json.loads(self._path.read_text(encoding="utf-8"))
            except Exception:
                self._state = {}

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(
            json.dumps(self._state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def ensure_tenant(self, tenant_id: str) -> dict[str, Any]:
        with self._lock:
            if tenant_id not in self._state:
                now = self._now()
                self._state[tenant_id] = {
                    "active_version": "v1",
                    "canary_version": None,
                    "canary_ratio": 0.0,
                    "canary_user_ids": [],
                    "previous_active_version": None,
                    "versions": {
                        "v1": {
                            "version": "v1",
                            "status": "ACTIVE",
                            "doc_count": 0,
                            "chunk_count": 0,
                            "created_at": now,
                            "promoted_at": now,
                        }
                    },
                }
                self._save()
            return self._state[tenant_id]

    def get_active_version(self, tenant_id: str) -> str:
        with self._lock:
            return self.ensure_tenant(tenant_id)["active_version"]

    def list_versions(self, tenant_id: str) -> VersionRegistryResponse:
        with self._lock:
            reg = self.ensure_tenant(tenant_id)
            versions = [
                IndexVersionInfo(**meta)
                for meta in sorted(
                    reg["versions"].values(), key=lambda x: x["created_at"]
                )
            ]
            return VersionRegistryResponse(
                tenant_id=tenant_id,
                active_version=reg["active_version"],
                canary_version=reg.get("canary_version"),
                canary_ratio=float(reg.get("canary_ratio", 0.0)),
                canary_user_ids=list(reg.get("canary_user_ids", [])),
                previous_active_version=reg.get("previous_active_version"),
                versions=versions,
            )

    def create_or_get_version(
        self, tenant_id: str, target_version: str | None = None, create_new: bool = False
    ) -> str:
        with self._lock:
            reg = self.ensure_tenant(tenant_id)
            if target_version:
                if target_version not in reg["versions"]:
                    reg["versions"][target_version] = {
                        "version": target_version,
                        "status": "STAGED",
                        "doc_count": 0,
                        "chunk_count": 0,
                        "created_at": self._now(),
                        "promoted_at": None,
                    }
                    self._save()
                return target_version

            if not create_new:
                return reg["active_version"]

            # Generate next incremental version vN
            max_num = 1
            for ver in reg["versions"]:
                if ver.startswith("v") and ver[1:].isdigit():
                    max_num = max(max_num, int(ver[1:]))
            new_ver = f"v{max_num + 1}"
            reg["versions"][new_ver] = {
                "version": new_ver,
                "status": "STAGED",
                "doc_count": 0,
                "chunk_count": 0,
                "created_at": self._now(),
                "promoted_at": None,
            }
            self._save()
            return new_ver

    def record_stats(
        self, tenant_id: str, version: str, doc_count: int, chunk_count: int
    ) -> None:
        with self._lock:
            reg = self.ensure_tenant(tenant_id)
            if version not in reg["versions"]:
                reg["versions"][version] = {
                    "version": version,
                    "status": "STAGED",
                    "doc_count": doc_count,
                    "chunk_count": chunk_count,
                    "created_at": self._now(),
                    "promoted_at": None,
                }
            else:
                reg["versions"][version]["doc_count"] = doc_count
                reg["versions"][version]["chunk_count"] = chunk_count
            self._save()

    def configure_canary(
        self,
        tenant_id: str,
        canary_version: str | None,
        canary_ratio: float,
        canary_user_ids: list[int] | None = None,
    ) -> VersionRegistryResponse:
        with self._lock:
            reg = self.ensure_tenant(tenant_id)
            old_canary = reg.get("canary_version")
            if old_canary and old_canary in reg["versions"] and old_canary != reg["active_version"]:
                reg["versions"][old_canary]["status"] = "STAGED"

            if not canary_version or canary_version == reg["active_version"]:
                reg["canary_version"] = None
                reg["canary_ratio"] = 0.0
                reg["canary_user_ids"] = []
            else:
                if canary_version not in reg["versions"]:
                    raise ValueError(f"Index version '{canary_version}' does not exist for tenant '{tenant_id}'")
                reg["canary_version"] = canary_version
                reg["canary_ratio"] = max(0.0, min(1.0, float(canary_ratio)))
                reg["canary_user_ids"] = list(canary_user_ids or [])
                reg["versions"][canary_version]["status"] = "CANARY"

            self._save()
            return self.list_versions(tenant_id)

    def resolve_version(
        self,
        tenant_id: str,
        *,
        user_id: int = 0,
        routing_key: str = "",
        force_version: str | None = None,
        canary_header: str | None = None,
    ) -> tuple[str, bool]:
        """Return `(selected_version, canary_routed)` for an incoming query."""
        with self._lock:
            reg = self.ensure_tenant(tenant_id)
            active = reg["active_version"]
            canary = reg.get("canary_version")

            if force_version and force_version in reg["versions"]:
                return force_version, (force_version == canary)

            if canary and canary in reg["versions"]:
                if canary_header and canary_header.lower() in {"canary", canary.lower()}:
                    return canary, True
                if user_id in reg.get("canary_user_ids", []):
                    return canary, True
                ratio = float(reg.get("canary_ratio", 0.0))
                if ratio >= 1.0:
                    return canary, True
                if ratio > 0.0:
                    bucket_seed = f"{tenant_id}:{user_id}:{routing_key}".encode("utf-8")
                    bucket = int(hashlib.sha256(bucket_seed).hexdigest()[:8], 16) / float(0xFFFFFFFF)
                    if bucket < ratio:
                        return canary, True

            return active, False

    def promote(self, tenant_id: str, version: str | None = None) -> VersionRegistryResponse:
        with self._lock:
            reg = self.ensure_tenant(tenant_id)
            target = version or reg.get("canary_version")
            if not target:
                raise ValueError("No canary or target version specified to promote.")
            if target not in reg["versions"]:
                raise ValueError(f"Index version '{target}' does not exist.")

            old_active = reg["active_version"]
            if target == old_active:
                return self.list_versions(tenant_id)

            reg["versions"][old_active]["status"] = "ARCHIVED"
            reg["previous_active_version"] = old_active
            reg["active_version"] = target
            reg["versions"][target]["status"] = "ACTIVE"
            reg["versions"][target]["promoted_at"] = self._now()
            if reg.get("canary_version") == target:
                reg["canary_version"] = None
                reg["canary_ratio"] = 0.0
                reg["canary_user_ids"] = []
            self._save()
            return self.list_versions(tenant_id)

    def rollback(
        self, tenant_id: str, target_version: str | None = None
    ) -> VersionRegistryResponse:
        with self._lock:
            reg = self.ensure_tenant(tenant_id)
            target = target_version or reg.get("previous_active_version")
            if not target:
                raise ValueError("No previous active version available for rollback.")
            if target not in reg["versions"]:
                raise ValueError(f"Rollback target version '{target}' does not exist.")

            current = reg["active_version"]
            if target == current:
                return self.list_versions(tenant_id)

            reg["versions"][current]["status"] = "ARCHIVED"
            reg["previous_active_version"] = current
            reg["active_version"] = target
            reg["versions"][target]["status"] = "ACTIVE"
            reg["versions"][target]["promoted_at"] = self._now()
            reg["canary_version"] = None
            reg["canary_ratio"] = 0.0
            reg["canary_user_ids"] = []
            self._save()
            return self.list_versions(tenant_id)

    def active_and_canary_versions(self, tenant_id: str) -> list[str]:
        with self._lock:
            reg = self.ensure_tenant(tenant_id)
            versions = [reg["active_version"]]
            if reg.get("canary_version") and reg["canary_version"] not in versions:
                versions.append(reg["canary_version"])
            return versions
