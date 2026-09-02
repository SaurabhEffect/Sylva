from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


DEFAULTS: dict[str, str] = {
    "model_size": "small",
    "model_path": "",
    "device": "cpu",
    "compute_type": "int8",
    "language": "",
    "filler_detection": "true",
    "stammer_detection": "true",
    "rephrase_enabled": "true",
    "denoising": "false",
    "keep_raw_audio": "true",
    "keep_processed_audio": "true",
    "auto_detect_language": "true",
    "backup_dir": "",
    "memory_saver_mode": "false",  # Enable for 4GB RAM systems
}


@dataclass
class Config:
    data_root: Path = field(default_factory=lambda: Path.cwd() / "data")
    model_size: str = "small"
    model_path: str | None = None
    device: str = "cpu"
    compute_type: str = "int8"
    language: str | None = None
    filler_detection: bool = True
    stammer_detection: bool = True
    rephrase_enabled: bool = True
    denoising: bool = False
    keep_raw_audio: bool = True
    keep_processed_audio: bool = True
    auto_detect_language: bool = True
    backup_dir: str = ""
    memory_saver_mode: bool = False  # For 4GB RAM systems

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
            return Path(self.backup_dir)
        return self.data_root / "backups"

    def ensure_directories(self) -> None:
        self.raw_audio_dir.mkdir(parents=True, exist_ok=True)
        self.processed_audio_dir.mkdir(parents=True, exist_ok=True)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(parents=True, exist_ok=True)

    def to_dict(self) -> dict[str, str]:
        return {
            "model_size": self.model_size,
            "model_path": self.model_path or "",
            "device": self.device,
            "compute_type": self.compute_type,
            "language": self.language or "",
            "filler_detection": str(self.filler_detection).lower(),
            "stammer_detection": str(self.stammer_detection).lower(),
            "rephrase_enabled": str(self.rephrase_enabled).lower(),
            "denoising": str(self.denoising).lower(),
            "keep_raw_audio": str(self.keep_raw_audio).lower(),
            "keep_processed_audio": str(self.keep_processed_audio).lower(),
            "auto_detect_language": str(self.auto_detect_language).lower(),
            "backup_dir": self.backup_dir,
            "memory_saver_mode": str(self.memory_saver_mode).lower(),
        }

    def apply(self, settings: dict[str, str]) -> None:
        if "model_size" in settings:
            self.model_size = settings["model_size"]
        if "model_path" in settings:
            self.model_path = settings["model_path"] or None
        if "device" in settings:
            self.device = settings["device"]
        if "compute_type" in settings:
            self.compute_type = settings["compute_type"]
        if "language" in settings:
            self.language = settings["language"] or None
        for flag in (
            "filler_detection",
            "stammer_detection",
            "rephrase_enabled",
            "denoising",
            "keep_raw_audio",
            "keep_processed_audio",
            "auto_detect_language",
            "memory_saver_mode",
        ):
            if flag in settings:
                setattr(self, flag, settings[flag].lower() == "true")
        if "backup_dir" in settings:
            self.backup_dir = settings["backup_dir"]

    def load_from_db(self, db) -> None:
        if hasattr(db, "get_all_settings"):
            saved = db.get_all_settings()
        elif hasattr(db, "execute"):
            saved = dict(db.execute("SELECT key, value FROM settings").fetchall())
        else:
            raise TypeError("db must be a Database instance or sqlite3 connection")
        if saved:
            self.apply(saved)

    def save_to_db(self, db) -> None:
        if hasattr(db, "set_many_settings"):
            db.set_many_settings(self.to_dict())
            return

        if hasattr(db, "execute"):
            payload = self.to_dict()
            db.execute("DELETE FROM settings")
            db.executemany(
                "INSERT INTO settings (key, value) VALUES (?, ?)",
                list(payload.items()),
            )
            return

        raise TypeError("db must be a Database instance or sqlite3 connection")
