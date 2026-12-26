"""Non-public file storage backend with 30-day retention support (DB-14, ETL-14)."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol
from uuid import UUID

from ai_service_fastapi.app.core.ids import uuid7


class StorageBackend(Protocol):
    def save_upload(self, restaurant_id: UUID, ext: str, content: bytes) -> str: ...
    def read_upload(self, storage_key: str) -> bytes: ...
    def delete_upload(self, storage_key: str) -> bool: ...


class LocalStorageBackend:
    """Stores original uploads in a random non-public path outside static/web roots."""

    def __init__(self, base_dir: Path) -> None:
        self._base_dir = base_dir.resolve()
        self._base_dir.mkdir(parents=True, exist_ok=True)

    def _resolve_safe(self, storage_key: str) -> Path:
        target = (self._base_dir / storage_key).resolve()
        if self._base_dir not in target.parents:
            raise ValueError("Path traversal outside storage root is forbidden")
        return target

    def save_upload(self, restaurant_id: UUID, ext: str, content: bytes) -> str:
        safe_ext = ext if ext.startswith(".") else f".{ext}"
        key = f"{restaurant_id.hex}/{uuid7().hex}{safe_ext}"
        target = self._resolve_safe(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return key

    def read_upload(self, storage_key: str) -> bytes:
        target = self._resolve_safe(storage_key)
        return target.read_bytes()

    def delete_upload(self, storage_key: str) -> bool:
        target = self._resolve_safe(storage_key)
        if target.exists():
            target.unlink()
            return True
        return False
