"""Backup & Restore Drill Utility with SHA-256 verification and timing (INF-08)."""

from __future__ import annotations

import argparse
import hashlib
import json
import time
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


@dataclass(frozen=True)
class DrillResult:
    backup_zip: Path
    files_count: int
    duration_ms: float
    verified: bool


def create_backup_archive(storage_dir: Path, backup_dir: Path, tier: str = "daily") -> Path:
    tier_dir = backup_dir / tier
    tier_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y-%m-%d_%H%M%S")
    zip_path = tier_dir / f"rip_backup_{stamp}.zip"

    manifest: dict[str, str] = {}
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if storage_dir.exists():
            for file_path in sorted(storage_dir.rglob("*")):
                if file_path.is_file():
                    rel = file_path.relative_to(storage_dir).as_posix()
                    data = file_path.read_bytes()
                    manifest[rel] = hashlib.sha256(data).hexdigest()
                    zf.writestr(f"storage/{rel}", data)
        zf.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
    return zip_path


def restore_and_verify(backup_zip: Path, restore_dir: Path) -> DrillResult:
    started = time.perf_counter()
    restore_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(backup_zip, "r") as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        for rel, expected_sha in manifest.items():
            raw = zf.read(f"storage/{rel}")
            actual_sha = hashlib.sha256(raw).hexdigest()
            if actual_sha != expected_sha:
                raise ValueError(f"Checksum mismatch for restored file: {rel}")
            dest = restore_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)

    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
    return DrillResult(
        backup_zip=backup_zip,
        files_count=len(manifest),
        duration_ms=elapsed_ms,
        verified=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="RIP Backup & Restore Drill (INF-08)")
    parser.add_argument("--mode", choices=["backup", "restore"], required=True)
    parser.add_argument("--storage-dir", type=Path, default=Path("uploads"))
    parser.add_argument("--backup-dir", type=Path, default=Path("backups"))
    parser.add_argument("--backup-file", type=Path)
    parser.add_argument("--restore-dir", type=Path, default=Path("restore_verify"))
    args = parser.parse_args()

    if args.mode == "backup":
        out = create_backup_archive(args.storage_dir, args.backup_dir)
        print(f"Backup created: {out}")
        return 0
    if not args.backup_file:
        raise SystemExit("--backup-file is required for restore mode")
    res = restore_and_verify(args.backup_file, args.restore_dir)
    print(f"Restored {res.files_count} files in {res.duration_ms}ms (verified={res.verified})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
