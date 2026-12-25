"""Abstract StorageBackend and secure LocalStorageBackend (DB-14, ETL-14)."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import UUID

from ai_service_fastapi.app.core.ids import uuid7

_SAFE_EXT_RE = re.compile(r"^[a-z0-9]{1,10}$")
_SAFE_SEGMENT_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


@dataclass(frozen=True)
class StoredFile:
    """Metadata returned after persisting an uploaded binary outside public paths."""

    storage_key: str
    sha256_hash: str
    size_bytes: int


class StorageBackend(Protocol):
    """Pluggable backend for original uploaded files (purged after 30 days per DB-14)."""

    def save(self, *, restaurant_id: UUID, file_ext: str, content: bytes) -> StoredFile: ...

    def read_bytes(self, storage_key: str) -> bytes: ...

    def delete(self, storage_key: str) -> bool: ...

    def exists(self, storage_key: str) -> bool: ...


class LocalStorageBackend:
    """Filesystem StorageBackend with random opaque keys and path-traversal guards."""

    def __init__(self, base_dir: str | Path) -> None:
        self._base_dir = Path(base_dir).resolve()
        self._base_dir.mkdir(parents=True, exist_ok=True)

    @property
    def base_dir(self) -> Path:
        return self._base_dir

    def _resolve_key(self, storage_key: str) -> Path:
        if not storage_key or "\x00" in storage_key:
            raise ValueError("Invalid storage key")
        if storage_key.startswith(("/", "\\")) or ":" in storage_key:
            raise ValueError("Absolute or drive-qualified storage keys are forbidden")
        normalized = storage_key.replace("\\", "/")
        parts = normalized.split("/")
        if any(p in ("", ".", "..") for p in parts):
            raise ValueError("Path traversal detected in storage key")
        candidate = (self._base_dir / Path(*parts)).resolve()
        if not candidate.is_relative_to(self._base_dir):
            raise ValueError("Resolved storage path escapes storage root")
        return candidate

    def save(self, *, restaurant_id: UUID, file_ext: str, content: bytes) -> StoredFile:
        ext = file_ext.strip().lower().lstrip(".")
        if not _SAFE_EXT_RE.match(ext):
            raise ValueError(f"Unsafe file extension: {file_ext!r}")
        tenant_dir = restaurant_id.hex
        if not _SAFE_SEGMENT_RE.match(tenant_dir):
            raise ValueError("Invalid tenant directory segment")

        opaque_name = f"{uuid7().hex}.{ext}"
        storage_key = f"{tenant_dir}/{opaque_name}"
        target = self._resolve_key(storage_key)
        target.parent.mkdir(parents=True, exist_ok=True)

        tmp_path = target.with_suffix(f".{ext}.tmp")
        tmp_path.write_bytes(content)
        os.replace(tmp_path, target)

        digest = hashlib.sha256(content).hexdigest()
        return StoredFile(storage_key=storage_key, sha256_hash=digest, size_bytes=len(content))

    def read_bytes(self, storage_key: str) -> bytes:
        path = self._resolve_key(storage_key)
        if not path.is_file():
            raise FileNotFoundError(f"Stored file not found: {storage_key}")
        return path.read_bytes()

    def delete(self, storage_key: str) -> bool:
        path = self._resolve_key(storage_key)
        if not path.exists():
            return False
        path.unlink()
        return True

    def exists(self, storage_key: str) -> bool:
        path = self._resolve_key(storage_key)
        return path.is_file()
