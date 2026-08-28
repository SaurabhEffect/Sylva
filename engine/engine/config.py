from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    data_root: Path
    model_size: str = "small"
    model_path: str | None = None
    device: str = "cpu"
    compute_type: str = "int8"
    language: str | None = None

    @property
    def raw_audio_dir(self) -> Path:
        return self.data_root / "audio" / "raw"

    @property
    def processed_audio_dir(self) -> Path:
        return self.data_root / "audio" / "processed"

    @property
    def database_path(self) -> Path:
        return self.data_root / "db" / "app.db"

    def ensure_directories(self) -> None:
        self.raw_audio_dir.mkdir(parents=True, exist_ok=True)
        self.processed_audio_dir.mkdir(parents=True, exist_ok=True)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
