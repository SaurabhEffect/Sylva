"""Audio file layout helpers, backups and restore."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from engine.audio.preprocess import SUPPORTED_EXTENSIONS
from engine.errors import SylvaError, SylvaErrorCode, free_space_mb

logger = logging.getLogger(__name__)

AUDIO_SUFFIXES = SUPPORTED_EXTENSIONS
BACKUP_PREFIX = "sylva_backup_"
MANIFEST_PREFIX = "manifest_"
DEFAULT_KEEP = 10

_LABEL_RE = re.compile(r"[^A-Za-z0-9_-]+")
_STAMP_RE = re.compile(
    r"^(?:sylva_backup|manifest)_(\d{8}T\d{6}Z)(?:_(.*))?\.(?:db|json)$"
)


def resolve_audio_path(stored: str | None, data_root: Path | str) -> Path | None:
    """Find the audio file a recording points at, or ``None`` if it is gone.
    The database stores absolute paths. If the data folder was moved or restored
    from a backup the file name is looked up in the current audio folders instead.
    """
    if not stored:
        return None
    candidate = Path(stored)
    try:
        if candidate.is_file():
            return candidate
    except OSError:
        return None
    root = Path(data_root)
    for folder in ("raw", "processed"):
        moved = root / "audio" / folder / candidate.name
        if moved.is_file():
            return moved
    return None


def is_inside(path: Path, folder: Path) -> bool:
    """True if ``path`` resolves to a location inside ``folder``."""
    try:
        path.resolve().relative_to(folder.resolve())
        return True
    except (ValueError, OSError):
        return False


def remove_audio_files(paths: Iterable[str | None], data_root: Path | str) -> int:
    """Delete audio files, but only inside ``<data_root>/audio``. Returns how many were removed."""
    audio_root = Path(data_root) / "audio"
    removed = 0
    for stored in paths:
        if not stored:
            continue
        for candidate in {
            Path(stored),
            audio_root / "raw" / Path(stored).name,
            audio_root / "processed" / Path(stored).name,
        }:
            if candidate.is_file() and is_inside(candidate, audio_root):
                try:
                    candidate.unlink()
                    removed += 1
                except OSError as error:
                    logger.warning("Could not delete %s: %s", candidate, error)
    return removed


def _safe_label(label: str | None) -> str:
    if not label:
        return ""
    cleaned = _LABEL_RE.sub("-", str(label)).strip("-_")[:40]
    return f"_{cleaned}" if cleaned else ""


def _timestamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(2, 1000):
        candidate = path.with_name(f"{path.stem}-{index}{path.suffix}")
        if not candidate.exists():
            return candidate
    raise SylvaError(
        SylvaErrorCode.BACKUP_FAILED, "Too many backups with the same name"
    )


def backup_database(
    connection: sqlite3.Connection,
    backup_dir: Path,
    *,
    label: str | None = None,
    keep: int | None = None,
    lock=None,
) -> Path:
    """Write a consistent copy of the database.
    ``backup_dir`` is a folder (a time-stamped file is created in it) or a path
    ending in ``.db``. With ``keep`` set, older automatic backups in the folder are
    pruned. The label is reduced to ``[A-Za-z0-9_-]``.
    """
    backup_dir = Path(backup_dir)
    if backup_dir.suffix == ".db":
        backup_path = backup_dir
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        folder = backup_path.parent
    else:
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup_path = _unique(
            backup_dir / f"{BACKUP_PREFIX}{_timestamp()}{_safe_label(label)}.db"
        )
        folder = backup_dir

    temporary = backup_path.with_name(backup_path.name + ".partial")
    target = sqlite3.connect(str(temporary))
    try:
        with lock if lock is not None else contextlib.nullcontext():
            connection.backup(target)
    except (sqlite3.Error, OSError) as error:
        target.close()
        temporary.unlink(missing_ok=True)
        raise SylvaError(
            SylvaErrorCode.BACKUP_FAILED,
            f"Could not write the backup: {error}",
            original_error=error,
        ) from error
    else:
        target.close()
        temporary.replace(backup_path)

    if keep:
        prune_backups(folder, keep=keep)
    return backup_path


def backup_full(
    connection: sqlite3.Connection,
    data_root: Path,
    backup_dir: Path,
    *,
    include_raw: bool = True,
    include_processed: bool = False,
    label: str | None = None,
    keep: int | None = None,
    lock=None,
) -> dict:
    """Back up the database and (incrementally) the audio files.
    Audio is stored once in ``<backup_dir>/audio/{raw,processed}`` and only copied
    when missing, so repeated full backups are cheap. A manifest records what the
    backup contains.
    """
    data_root = Path(data_root)
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)

    sources: list[tuple[str, Path]] = []
    if include_raw:
        sources.append(("raw", data_root / "audio" / "raw"))
    if include_processed:
        sources.append(("processed", data_root / "audio" / "processed"))

    plan: list[tuple[Path, Path]] = []
    total_files = 0
    for name, source in sources:
        if not source.is_dir():
            continue
        for file in sorted(source.rglob("*")):
            if file.is_file() and file.suffix.lower() in AUDIO_SUFFIXES:
                total_files += 1
                target = backup_dir / "audio" / name / file.relative_to(source)
                if not target.exists() or target.stat().st_size != file.stat().st_size:
                    plan.append((file, target))

    needed_mb = sum(file.stat().st_size for file, _ in plan) // (1024 * 1024) + 64
    available_mb = free_space_mb(backup_dir)
    if 0 <= available_mb < needed_mb:
        raise SylvaError(
            SylvaErrorCode.DISK_FULL,
            f"Not enough free space for the backup: need about {needed_mb} MB, {available_mb} MB free.",
            {"needed_mb": needed_mb, "free_space_mb": available_mb},
        )

    db_path = backup_database(connection, backup_dir, label=label, lock=lock)
    stamp_label = db_path.name[
        len(BACKUP_PREFIX) : -len(".db")
    ]  # "<timestamp>[_label][-n]"

    copied = 0
    for file, target in plan:
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".partial")
        try:
            shutil.copy2(file, partial)
            partial.replace(target)
            copied += 1
        except OSError as error:
            partial.unlink(missing_ok=True)
            raise SylvaError(
                SylvaErrorCode.BACKUP_FAILED,
                f"Could not copy {file.name}: {error}",
                original_error=error,
            ) from error

    manifest = {
        "created_at": datetime.now(UTC).isoformat(),
        "db_backup": str(db_path),
        "audio_dir": str(backup_dir / "audio") if total_files else None,
        "audio_files_copied": copied,
        "audio_files_total": total_files,
        "include_raw": include_raw,
        "include_processed": include_processed,
    }
    manifest_path = backup_dir / f"{MANIFEST_PREFIX}{stamp_label}.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    if keep:
        prune_backups(backup_dir, keep=keep)
    return {
        "db_path": str(db_path),
        "audio_files_copied": copied,
        "audio_files_total": total_files,
        "manifest_path": str(manifest_path),
    }


def prune_backups(backup_dir: Path, *, keep: int = DEFAULT_KEEP) -> int:
    """Delete the oldest ``sylva_backup_*.db`` files (and their manifests) beyond ``keep``."""
    backup_dir = Path(backup_dir)
    if keep < 1 or not backup_dir.is_dir():
        return 0
    databases = sorted(backup_dir.glob(f"{BACKUP_PREFIX}*.db"), reverse=True)
    removed = 0
    for old in databases[keep:]:
        match = _STAMP_RE.match(old.name)
        old.unlink(missing_ok=True)
        if match:
            manifest = (
                backup_dir / f"{MANIFEST_PREFIX}{old.name[len(BACKUP_PREFIX):-3]}.json"
            )
            manifest.unlink(missing_ok=True)
        removed += 1
    return removed


def list_backups(backup_dir: Path) -> list[dict]:
    """All backups in ``backup_dir``, newest first (database-only and full ones)."""
    backup_dir = Path(backup_dir)
    if not backup_dir.is_dir():
        return []
    entries: dict[str, dict] = {}
    for database in backup_dir.glob(f"{BACKUP_PREFIX}*.db"):
        stat = database.stat()
        entries[database.name] = {
            "name": database.name,
            "db_path": str(database),
            "created_at": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
            "size_bytes": stat.st_size,
            "kind": "database",
            "audio_files_copied": 0,
            "manifest_path": None,
        }
    for manifest_path in backup_dir.glob(f"{MANIFEST_PREFIX}*.json"):
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        db_name = f"{BACKUP_PREFIX}{manifest_path.name[len(MANIFEST_PREFIX):-5]}.db"
        entry = entries.get(db_name)
        if entry is None:
            continue
        entry.update(
            kind="full",
            manifest_path=str(manifest_path),
            created_at=data.get("created_at", entry["created_at"]),
            audio_files_copied=data.get(
                "audio_files_total", data.get("audio_files_copied", 0)
            ),
            audio_dir=data.get("audio_dir"),
            include_raw=data.get("include_raw"),
            include_processed=data.get("include_processed"),
        )
    return sorted(entries.values(), key=lambda item: item["name"], reverse=True)


def find_backup(backup_dir: Path, name_or_path: str) -> Path:
    """Resolve a backup chosen in the UI. Only files inside ``backup_dir`` are allowed."""
    backup_dir = Path(backup_dir)
    candidate = Path(name_or_path)
    if not candidate.is_absolute():
        candidate = backup_dir / candidate.name
    if (
        candidate.suffix != ".db"
        or not candidate.is_file()
        or not is_inside(candidate, backup_dir)
    ):
        raise SylvaError(
            SylvaErrorCode.NOT_FOUND,
            f"Backup not found: {Path(name_or_path).name}",
            {"backup": name_or_path},
        )
    return candidate


def validate_backup(path: Path) -> dict:
    """Check that ``path`` is a Sylva database; return a short summary."""
    try:
        source = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as error:
        raise SylvaError(
            SylvaErrorCode.BACKUP_FAILED, f"Cannot open the backup: {error}"
        ) from error
    try:
        tables = {
            row[0]
            for row in source.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        missing = {"recordings", "transcripts", "settings"} - tables
        if missing:
            raise SylvaError(
                SylvaErrorCode.BACKUP_FAILED,
                "This file is not a Sylva backup (missing: "
                + ", ".join(sorted(missing))
                + ").",
            )
        status = source.execute("PRAGMA quick_check").fetchone()[0]
        if status != "ok":
            raise SylvaError(
                SylvaErrorCode.BACKUP_FAILED, f"The backup is damaged: {status}"
            )
        return {
            "recordings": source.execute("SELECT COUNT(*) FROM recordings").fetchone()[
                0
            ]
        }
    except sqlite3.Error as error:
        raise SylvaError(
            SylvaErrorCode.BACKUP_FAILED, f"The backup is damaged: {error}"
        ) from error
    finally:
        source.close()


def restore_audio(manifest_path: str | None, data_root: Path | str) -> int:
    """Copy audio of a full backup back into the data folder (existing files are kept)."""
    if not manifest_path:
        return 0
    try:
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0
    audio_dir = manifest.get("audio_dir")
    if not audio_dir or not Path(audio_dir).is_dir():
        return 0
    restored = 0
    for kind in ("raw", "processed"):
        source = Path(audio_dir) / kind
        if not source.is_dir():
            continue
        for file in source.rglob("*"):
            if not (file.is_file() and file.suffix.lower() in AUDIO_SUFFIXES):
                continue
            target = Path(data_root) / "audio" / kind / file.relative_to(source)
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, target)
            restored += 1
    return restored


def storage_stats(data_root: Path, backups_dir: Path | None = None) -> dict:
    data_root = Path(data_root)
    raw_bytes = _dir_size(data_root / "audio" / "raw")
    processed_bytes = _dir_size(data_root / "audio" / "processed")
    db_path = data_root / "db" / "app.db"
    db_bytes = sum(
        Path(str(db_path) + suffix).stat().st_size
        for suffix in ("", "-wal", "-shm")
        if Path(str(db_path) + suffix).exists()
    )
    backups_bytes = _dir_size(
        Path(backups_dir) if backups_dir else data_root / "backups"
    )
    models_bytes = _dir_size(data_root / "models")
    probe = data_root if data_root.exists() else data_root.parent
    try:
        free_bytes = shutil.disk_usage(probe).free
    except OSError:
        free_bytes = -1
    return {
        "raw_audio_bytes": raw_bytes,
        "processed_audio_bytes": processed_bytes,
        "database_bytes": db_bytes,
        "backups_bytes": backups_bytes,
        "models_bytes": models_bytes,
        "total_bytes": raw_bytes + processed_bytes + db_bytes,
        "free_bytes": free_bytes,
    }


def _dir_size(path: Path) -> int:
    if not path.is_dir():
        return 0
    total = 0
    stack = [str(path)]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total
