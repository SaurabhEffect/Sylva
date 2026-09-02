"""Audio file layout helpers and backup / restore utilities."""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


def backup_database(
    connection: sqlite3.Connection,
    backup_dir: Path,
    *,
    label: Optional[str] = None,
) -> Path:
    backup_dir = Path(backup_dir)
    if backup_dir.suffix == ".db":
        backup_dir.parent.mkdir(parents=True, exist_ok=True)
        backup_path = backup_dir
    else:
        backup_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        suffix = f"_{label}" if label else ""
        backup_path = backup_dir / f"sylva_backup_{timestamp}{suffix}.db"

    target = sqlite3.connect(str(backup_path))
    try:
        connection.backup(target)
    finally:
        target.close()

    return backup_path


def backup_full(
    connection: sqlite3.Connection,
    data_root: Path,
    backup_dir: Path,
    *,
    include_raw: bool = True,
    include_processed: bool = False,
    label: Optional[str] = None,
) -> dict:
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    suffix = f"_{label}" if label else ""

    db_path = backup_database(connection, backup_dir, label=label)

    audio_target = backup_dir / f"audio_{timestamp}{suffix}"
    audio_count = 0

    dirs_to_copy: list[tuple[str, Path]] = []
    raw_dir = data_root / "audio" / "raw"
    processed_dir = data_root / "audio" / "processed"

    if include_raw and raw_dir.is_dir():
        dirs_to_copy.append(("raw", raw_dir))
    if include_processed and processed_dir.is_dir():
        dirs_to_copy.append(("processed", processed_dir))

    for name, source in dirs_to_copy:
        dest = audio_target / name
        dest.mkdir(parents=True, exist_ok=True)
        for file in source.rglob("*.wav"):
            relative = file.relative_to(source)
            target = dest / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, target)
            audio_count += 1

    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "db_backup": str(db_path),
        "audio_dir": str(audio_target) if audio_count else None,
        "audio_files_copied": audio_count,
        "include_raw": include_raw,
        "include_processed": include_processed,
    }
    manifest_path = backup_dir / f"manifest_{timestamp}{suffix}.json"
    manifest_path.write_text(json.dumps(manifest, indent=2))

    return {
        "db_path": str(db_path),
        "audio_files_copied": audio_count,
        "manifest_path": str(manifest_path),
    }


def list_backups(backup_dir: Path) -> list[dict]:
    backup_dir = Path(backup_dir)
    if not backup_dir.is_dir():
        return []
    manifests = sorted(backup_dir.glob("manifest_*.json"), reverse=True)
    results = []
    for manifest_path in manifests:
        try:
            data = json.loads(manifest_path.read_text())
            data["manifest_path"] = str(manifest_path)
            results.append(data)
        except (json.JSONDecodeError, OSError):
            continue
    return results


def storage_stats(data_root: Path) -> dict:
    data_root = Path(data_root)
    raw_bytes = _dir_size(data_root / "audio" / "raw")
    processed_bytes = _dir_size(data_root / "audio" / "processed")
    db_path = data_root / "db" / "app.db"
    db_bytes = db_path.stat().st_size if db_path.exists() else 0
    return {
        "raw_audio_bytes": raw_bytes,
        "processed_audio_bytes": processed_bytes,
        "database_bytes": db_bytes,
        "total_bytes": raw_bytes + processed_bytes + db_bytes,
    }


def _dir_size(path: Path) -> int:
    if not path.is_dir():
        return 0
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
