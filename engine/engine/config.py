"""Engine configuration: typed, validated settings stored in the ``settings`` table."""

from __future__ import annotations

import logging
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MODEL_SIZES: tuple[str, ...] = (
    "tiny",
    "tiny.en",
    "base",
    "base.en",
    "small",
    "small.en",
    "medium",
    "medium.en",
    "large",
    "large-v1",
    "large-v2",
    "large-v3",
    "large-v3-turbo",
    "turbo",
    "distil-small.en",
    "distil-medium.en",
    "distil-large-v2",
    "distil-large-v3",
)
DEVICES: tuple[str, ...] = ("cpu", "cuda", "auto")
COMPUTE_TYPES: tuple[str, ...] = (
    "int8",
    "int8_float32",
    "int8_float16",
    "int16",
    "float16",
    "float32",
    "default",
)

LEGACY_KEYS: frozenset[str] = frozenset({"denoising", "auto_detect_language"})

BOOL_KEYS: tuple[str, ...] = (
    "filler_detection",
    "stammer_detection",
    "rephrase_enabled",
    "keep_raw_audio",
    "keep_processed_audio",
    "memory_saver_mode",
    "ram_guard",
)
INT_RANGES: dict[str, tuple[int, int]] = {
    "beam_size": (1, 10),
    "cpu_threads": (0, 64),
    "idle_unload_seconds": (0, 3600),
}
STR_LIMITS: dict[str, int] = {
    "model_path": 1024,
    "backup_dir": 1024,
    "initial_prompt": 500,
    "rephrase_model": 1024,
    "input_device": 200,
}

_TRUE = {"1", "true", "yes", "on", "y", "t"}
_FALSE = {"0", "false", "no", "off", "n", "f", ""}
_LANGUAGE_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})?$")
_REPO_ID_RE = re.compile(r"^[\w.-]+/[\w.-]+$")


def default_data_root() -> Path:
    """Where Sylva keeps its data when nobody says otherwise.
    1. ``SYLVA_DATA_ROOT`` if set.
    2. ``./data`` when it already holds a database (checkouts that used the old default).
    3. ``%APPDATA%\\Sylva`` on Windows, ``~/.sylva`` elsewhere.
    """
    explicit = os.environ.get("SYLVA_DATA_ROOT", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    legacy = Path.cwd() / "data"
    if (legacy / "db" / "app.db").exists():
        return legacy
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "Sylva"
    return Path.home() / ".sylva"


def _to_bool(key: str, value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in _TRUE:
            return True
        if lowered in _FALSE:
            return False
    raise ValueError(f"{key} must be true or false")


def _to_int(key: str, value: Any, strict: bool) -> int:
    low, high = INT_RANGES[key]
    try:
        if isinstance(value, bool):
            raise ValueError
        number = float(value)
        if number != int(number):
            raise ValueError
        number = int(number)
    except (TypeError, ValueError):
        raise ValueError(
            f"{key} must be a whole number between {low} and {high}"
        ) from None
    if not low <= number <= high:
        if strict:
            raise ValueError(f"{key} must be between {low} and {high}")
        number = max(low, min(high, number))
    return number


def _to_str(key: str, value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (bool, int, float)):
        raise ValueError(f"{key} must be text")
    text = str(value).strip()
    if "\x00" in text:
        raise ValueError(f"{key} contains an invalid character")
    if len(text) > STR_LIMITS[key]:
        raise ValueError(f"{key} is too long (max {STR_LIMITS[key]} characters)")
    return text


def validate_setting(key: str, value: Any, *, strict: bool = True) -> Any:
    """Return ``value`` coerced to the type of setting ``key`` or raise ``ValueError``."""
    if key in BOOL_KEYS:
        return _to_bool(key, value)
    if key in INT_RANGES:
        return _to_int(key, value, strict)
    if key == "model_size":
        text = _to_str_simple(key, value).lower()
        if text not in MODEL_SIZES:
            raise ValueError(f"model_size must be one of: {', '.join(MODEL_SIZES)}")
        return text
    if key == "device":
        text = _to_str_simple(key, value).lower()
        if text not in DEVICES:
            raise ValueError(f"device must be one of: {', '.join(DEVICES)}")
        return text
    if key == "compute_type":
        text = _to_str_simple(key, value).lower()
        if text not in COMPUTE_TYPES:
            raise ValueError(f"compute_type must be one of: {', '.join(COMPUTE_TYPES)}")
        return text
    if key == "language":
        text = _to_str_simple(key, value)
        if text.lower() in ("", "auto"):
            return ""
        if not _LANGUAGE_RE.match(text.lower()):
            raise ValueError(
                "language must be empty (auto-detect) or a code such as 'en' or 'hi'"
            )
        return text.lower()
    if key == "model_path":
        text = _to_str(key, value)
        if (
            text
            and strict
            and not (Path(text).expanduser().exists() or _REPO_ID_RE.match(text))
        ):
            raise ValueError(
                "model_path must be an existing folder or a repository id like 'owner/name'"
            )
        return text
    if key in STR_LIMITS:
        return _to_str(key, value)
    raise KeyError(key)


def _to_str_simple(key: str, value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{key} must be text")
    return value.strip()


@dataclass
class Config:
    data_root: Path = field(default_factory=default_data_root)
    model_size: str = "small"
    model_path: str | None = None
    device: str = "cpu"
    compute_type: str = "int8"
    language: str | None = None
    initial_prompt: str = ""
    beam_size: int = 5
    cpu_threads: int = 0
    filler_detection: bool = True
    stammer_detection: bool = True
    rephrase_enabled: bool = True
    rephrase_model: str = ""
    keep_raw_audio: bool = True
    keep_processed_audio: bool = True
    backup_dir: str = ""
    input_device: str = ""
    memory_saver_mode: bool = False
    ram_guard: bool = True
    idle_unload_seconds: int = 120

    def __post_init__(self) -> None:
        self.data_root = Path(self.data_root)

    @property
    def raw_audio_dir(self) -> Path:
        return self.data_root / "audio" / "raw"

    @property
    def processed_audio_dir(self) -> Path:
        return self.data_root / "audio" / "processed"

    @property
    def database_path(self) -> Path:
        return self.data_root / "db" / "app.db"

    @property
    def backups_dir(self) -> Path:
        if self.backup_dir:
            return Path(self.backup_dir).expanduser()
        return self.data_root / "backups"

    @property
    def models_dir(self) -> Path:
        return self.data_root / "models"

    @property
    def logs_dir(self) -> Path:
        return self.data_root / "logs"

    @property
    def tmp_dir(self) -> Path:
        return self.data_root / "tmp"

    def ensure_directories(self) -> None:
        for directory in (
            self.raw_audio_dir,
            self.processed_audio_dir,
            self.database_path.parent,
            self.models_dir,
            self.logs_dir,
            self.tmp_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        try:
            self.backups_dir.mkdir(parents=True, exist_ok=True)
        except OSError as error:  # a custom backup folder may be unavailable
            logger.warning(
                "Cannot create backup folder %s: %s", self.backups_dir, error
            )

    @property
    def effective_beam_size(self) -> int:
        """Greedy decoding in memory-saver mode (smaller decoder state, faster)."""
        return 1 if self.memory_saver_mode else self.beam_size

    @property
    def effective_cpu_threads(self) -> int:
        if self.cpu_threads > 0:
            return self.cpu_threads
        if self.memory_saver_mode:
            return max(1, min(os.cpu_count() or 2, 2))
        return 0  # let CTranslate2 decide

    @property
    def window_seconds(self) -> int:
        """Longest stretch of audio held in memory and sent to Whisper at once."""
        return 240 if self.memory_saver_mode else 600

    @property
    def unload_after_job(self) -> bool:
        return self.memory_saver_mode or self.idle_unload_seconds == 0

    def to_dict(self) -> dict[str, Any]:
        """Typed settings for the UI."""
        return {
            "model_size": self.model_size,
            "model_path": self.model_path or "",
            "device": self.device,
            "compute_type": self.compute_type,
            "language": self.language or "",
            "initial_prompt": self.initial_prompt,
            "beam_size": self.beam_size,
            "cpu_threads": self.cpu_threads,
            "filler_detection": self.filler_detection,
            "stammer_detection": self.stammer_detection,
            "rephrase_enabled": self.rephrase_enabled,
            "rephrase_model": self.rephrase_model,
            "keep_raw_audio": self.keep_raw_audio,
            "keep_processed_audio": self.keep_processed_audio,
            "backup_dir": self.backup_dir,
            "input_device": self.input_device,
            "memory_saver_mode": self.memory_saver_mode,
            "ram_guard": self.ram_guard,
            "idle_unload_seconds": self.idle_unload_seconds,
        }

    def to_storage(self) -> dict[str, str]:
        """The same settings as the strings kept in the ``settings`` table."""
        stored: dict[str, str] = {}
        for key, value in self.to_dict().items():
            stored[key] = str(value).lower() if isinstance(value, bool) else str(value)
        return stored

    def apply(self, settings: dict[str, Any], *, strict: bool = False) -> list[str]:
        """Validate and apply ``settings``; return the keys whose value changed.
        With ``strict=True`` (user edits) a bad key or value raises ``ValueError``
        and nothing is changed. With ``strict=False`` (loading the database) bad
        entries are logged and skipped so an old file never prevents startup.
        """
        known = set(self.to_dict())
        accepted: dict[str, Any] = {}
        for key, raw in settings.items():
            if key in LEGACY_KEYS:
                continue
            if key not in known:
                if strict:
                    raise ValueError(f"unknown setting: {key}")
                logger.debug("Ignoring unknown setting %r", key)
                continue
            try:
                accepted[key] = validate_setting(key, raw, strict=strict)
            except ValueError as error:
                if strict:
                    raise
                logger.warning(
                    "Ignoring invalid saved setting %s=%r: %s", key, raw, error
                )

        candidate = self.to_dict()
        candidate.update(accepted)
        if not candidate["keep_raw_audio"] and not candidate["keep_processed_audio"]:
            message = "Keep at least one audio copy (raw or processed); otherwise recordings cannot be played or re-processed."
            if strict:
                raise ValueError(message)
            logger.warning(message)
            accepted.pop("keep_raw_audio", None)
            accepted.pop("keep_processed_audio", None)

        changed = []
        before = self.to_dict()
        for key, value in accepted.items():
            if key in ("language", "model_path"):
                setattr(self, key, value or None)
            else:
                setattr(self, key, value)
            if before[key] != self.to_dict()[key]:
                changed.append(key)
        return changed

    def load_from_db(self, db) -> None:
        if hasattr(db, "get_all_settings"):
            saved = db.get_all_settings()
        elif hasattr(db, "execute"):
            saved = dict(db.execute("SELECT key, value FROM settings").fetchall())
        else:
            raise TypeError("db must be a Database instance or sqlite3 connection")
        if saved:
            self.apply(saved, strict=False)

    def save_to_db(self, db) -> None:
        payload = self.to_storage()
        if hasattr(db, "set_many_settings"):
            db.set_many_settings(payload)
            return
        if hasattr(db, "execute"):
            db.executemany(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                list(payload.items()),
            )
            db.commit()
            return
        raise TypeError("db must be a Database instance or sqlite3 connection")


DEFAULTS: dict[str, str] = Config(Path(".")).to_storage()
