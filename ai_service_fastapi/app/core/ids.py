"""UUID v7 generation and Oracle RAW(16) conversion helpers (ARC-23)."""

from __future__ import annotations

import os
import time
import uuid


def uuid7(timestamp_ms: int | None = None) -> uuid.UUID:
    """Generate an RFC 9562 UUID v7 matching Oracle pkg_ids.new_id layout."""
    ms = int(time.time() * 1000) if timestamp_ms is None else timestamp_ms
    if ms < 0 or ms >= (1 << 48):
        raise ValueError("timestamp_ms out of 48-bit range")

    rand_bytes = bytearray(os.urandom(10))
    # 48-bit big-endian timestamp
    ts_bytes = ms.to_bytes(6, "big")
    # 12-bit rand_a with version 0x7 in top 4 bits of byte 6
    rand_bytes[0] = (rand_bytes[0] & 0x0F) | 0x70
    # 2-bit variant '10' in top 2 bits of byte 8 (rand_bytes[2])
    rand_bytes[2] = (rand_bytes[2] & 0x3F) | 0x80

    raw = ts_bytes + bytes(rand_bytes)
    return uuid.UUID(bytes=raw)


def uuid_to_raw16(value: uuid.UUID | str) -> bytes:
    """Convert a UUID instance or string to 16-byte RAW representation."""
    parsed = value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    return parsed.bytes


def raw16_to_uuid(raw: bytes) -> uuid.UUID:
    """Convert 16-byte Oracle RAW(16) into a UUID object."""
    if len(raw) != 16:
        raise ValueError(f"Expected 16 bytes for RAW(16), got {len(raw)}")
    return uuid.UUID(bytes=raw)
