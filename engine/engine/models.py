"""Whisper and GGUF model registry, storage, and downloads."""

from __future__ import annotations
import logging
import os
import shutil
import threading
from collections.abc import Callable
from pathlib import Path
from engine import deps
from engine.errors import SylvaError, SylvaErrorCode, free_space_mb, not_found
from engine.memory_saver import model_ram_mb

logger = logging.getLogger(__name__)

MB = 1024 * 1024
ProgressFn = Callable[[float, str], None]

ASR_MODELS: dict[str, dict] = {
    "tiny": {
        "repo": "Systran/faster-whisper-tiny",
        "label": "Whisper tiny",
        "size_mb": 75,
        "description": "Fastest and smallest; for very old computers. Accuracy is low, especially for Hindi.",
    },
    "base": {
        "repo": "Systran/faster-whisper-base",
        "label": "Whisper base",
        "size_mb": 145,
        "description": "Small and quick. Fine for clear English; weak on Hindi and mixed speech.",
    },
    "small": {
        "repo": "Systran/faster-whisper-small",
        "label": "Whisper small",
        "size_mb": 485,
        "description": "The best trade-off for most low-RAM machines and the smallest size that handles Hindi reasonably.",
    },
    "medium": {
        "repo": "Systran/faster-whisper-medium",
        "label": "Whisper medium",
        "size_mb": 1530,
        "description": "Noticeably more accurate; needs about 2.5 GB of free RAM.",
    },
    "large-v3": {
        "repo": "Systran/faster-whisper-large-v3",
        "label": "Whisper large-v3",
        "size_mb": 3090,
        "description": "Most accurate; needs about 4 GB of free RAM and a fast CPU.",
    },
}

LLM_MODELS: dict[str, dict] = {
    "qwen2.5-0.5b": {
        "repo": "Qwen/Qwen2.5-0.5B-Instruct-GGUF",
        "file": "qwen2.5-0.5b-instruct-q4_k_m.gguf",
        "label": "Qwen2.5 0.5B Instruct (Q4_K_M)",
        "size_mb": 400,
        "ram_mb": 800,
        "description": "Tiny rewriter for English. Hindi and Hinglish output is unreliable; rewrites that look wrong are discarded.",
    },
    "qwen2.5-1.5b": {
        "repo": "Qwen/Qwen2.5-1.5B-Instruct-GGUF",
        "file": "qwen2.5-1.5b-instruct-q4_k_m.gguf",
        "label": "Qwen2.5 1.5B Instruct (Q4_K_M)",
        "size_mb": 1100,
        "ram_mb": 1800,
        "description": "Better English rewrites; still limited for Hindi. Not recommended on 4 GB machines.",
    },
    "gemma-3-4b": {
        "repo": "unsloth/gemma-3-4b-it-GGUF",
        "file": "gemma-3-4b-it-Q4_K_M.gguf",
        "label": "Gemma 3 4B Instruct (Q4_K_M)",
        "size_mb": 2500,
        "ram_mb": 3400,
        "description": "Best Hindi/Hinglish rewrites of the three, but needs about 3.5 GB of free RAM.",
    },
}


class _DirProgress:
    """Report download progress by watching a folder grow (the download libraries give no hook)."""

    def __init__(
        self, folder: Path, expected_bytes: int, progress: ProgressFn | None, label: str
    ):
        self.folder = folder
        self.expected = max(1, expected_bytes)
        self.progress = progress
        self.label = label
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._start_size = 0

    @staticmethod
    def _size(folder: Path) -> int:
        total = 0
        if folder.is_dir():
            for path in folder.rglob("*"):
                try:
                    if path.is_file():
                        total += path.stat().st_size
                except OSError:
                    continue
        return total

    def __enter__(self) -> _DirProgress:
        report = self.progress
        if report is None:
            return self
        self._start_size = self._size(self.folder)

        def watch() -> None:
            while not self._stop.wait(0.5):
                done = max(0, self._size(self.folder) - self._start_size)
                report(
                    min(0.99, done / self.expected),
                    f"{self.label}: {done // MB} of ~{self.expected // MB} MB",
                )

        self._thread = threading.Thread(
            target=watch, name="download-progress", daemon=True
        )
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)


class ModelManager:
    """Finds, downloads and deletes models inside ``<data_root>/models``.

    With ``models_dir=None`` Whisper models are looked up in the standard Hugging Face cache
    (handy for scripts); the app always passes its own folder.
    """

    def __init__(self, models_dir: Path | str | None = None):
        self.models_dir = Path(models_dir) if models_dir else None

    @property
    def asr_dir(self) -> Path | None:
        return self.models_dir / "whisper" if self.models_dir else None

    @property
    def llm_dir(self) -> Path:
        if self.models_dir:
            return self.models_dir / "llm"
        from engine.config import default_data_root

        return default_data_root() / "models" / "llm"

    def _cache_arg(self) -> str | None:
        return str(self.asr_dir) if self.asr_dir else None

    @staticmethod
    def _asr_repo(name: str) -> str | None:
        """Hugging Face repository of a Whisper model name (``None`` if the name is not a model)."""
        if name in ASR_MODELS:
            return ASR_MODELS[name]["repo"]
        if "/" in name:
            return name
        try:  # Resolve names that are not in the local registry.
            from faster_whisper.utils import _MODELS
        except ImportError:
            return None
        return _MODELS.get(name)

    def _hub_cache(self) -> Path:
        if self.asr_dir is not None:
            return self.asr_dir
        explicit = os.environ.get("HF_HUB_CACHE", "").strip()
        if explicit:
            return Path(explicit).expanduser()
        home = os.environ.get("HF_HOME", "").strip()
        return (
            Path(home).expanduser() if home else Path.home() / ".cache" / "huggingface"
        ) / "hub"

    def _cached_snapshot(self, repo: str) -> Path | None:
        """The newest complete download of ``repo`` in the Hugging Face cache layout.
        Reads the folder directly: importing faster-whisper (and with it CTranslate2, the tokenizers and an
        HTTP stack) just to look at the disk would cost about 40 MB of RAM and a second of start-up time.
        """
        folder = self._hub_cache() / ("models--" + repo.replace("/", "--"))
        snapshots = folder / "snapshots"
        try:
            pinned = (folder / "refs" / "main").read_text(encoding="utf-8").strip()
        except OSError:
            pinned = ""
        try:
            newest_first = sorted(
                (p for p in snapshots.iterdir() if p.is_dir()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            return None
        if pinned:
            newest_first.sort(
                key=lambda p: p.name != pinned
            )  # stable: the pinned revision first, the rest by age
        for candidate in newest_first:
            if (candidate / "model.bin").exists() and (
                candidate / "config.json"
            ).exists():
                return candidate
        return None

    def asr_path(self, name: str) -> str | None:
        """Local folder of Whisper model ``name`` (a folder path or a size name), or ``None``."""
        if not name:
            return None
        direct = Path(name).expanduser()
        looks_like_path = (
            direct.is_absolute() or name.startswith(("~", ".")) or "\\" in name
        )
        if looks_like_path and direct.is_dir():
            return str(direct)
        repo = self._asr_repo(name)
        if repo is None:
            return None
        snapshot = self._cached_snapshot(repo)
        return str(snapshot) if snapshot is not None else None

    def is_asr_installed(self, name: str) -> bool:
        return self.asr_path(name) is not None

    def installed_asr_names(self) -> list[str]:
        return [name for name in ASR_MODELS if self.is_asr_installed(name)]

    def download_asr(self, name: str, progress: ProgressFn | None = None) -> str:
        info = ASR_MODELS.get(name, {})
        size_mb = info.get("size_mb", 1000)
        self._check_space(size_mb)
        try:
            from faster_whisper.utils import download_model
        except ImportError as error:
            raise SylvaError(
                SylvaErrorCode.NOT_AVAILABLE,
                "faster-whisper is not installed, so Whisper models cannot be downloaded.",
                {
                    "missing": "faster-whisper",
                    "install": 'pip install -e "engine[asr]"',
                },
                error,
            ) from error
        watched = self.asr_dir
        if watched is not None:
            watched.mkdir(parents=True, exist_ok=True)
        try:
            with _DirProgress(
                watched or Path("."),
                size_mb * MB if watched else 1,
                progress if watched else None,
                f"Downloading {name}",
            ):
                path = download_model(name, cache_dir=self._cache_arg())
        except Exception as error:  # noqa: BLE001
            raise SylvaError(
                SylvaErrorCode.MODEL_DOWNLOAD_FAILED,
                f"Could not download the '{name}' model. Check your internet connection and try again. ({error})",
                {"model": name},
                error,
            ) from error
        return path

    def llm_path(self, name: str) -> Path | None:
        """Local ``.gguf`` for a registry key or an explicit file path, or ``None``."""
        if not name:
            return None
        info = LLM_MODELS.get(name)
        if info:
            path = self.llm_dir / name / info["file"]
            return path if path.is_file() else None
        direct = Path(name).expanduser()
        return direct if direct.suffix.lower() == ".gguf" and direct.is_file() else None

    def is_llm_installed(self, name: str) -> bool:
        return self.llm_path(name) is not None

    def download_llm(self, name: str, progress: ProgressFn | None = None) -> Path:
        info = LLM_MODELS.get(name)
        if info is None:
            raise not_found(f"Unknown language model: {name}", model=name)
        self._check_space(info["size_mb"])
        try:
            from huggingface_hub import hf_hub_download
        except ImportError as error:
            raise SylvaError(
                SylvaErrorCode.NOT_AVAILABLE,
                "huggingface_hub is not installed, so language models cannot be downloaded.",
                {
                    "missing": "huggingface_hub",
                    "install": "pip install huggingface_hub",
                },
                error,
            ) from error
        target = self.llm_dir / name
        target.mkdir(parents=True, exist_ok=True)
        try:
            with _DirProgress(
                target, info["size_mb"] * MB, progress, f"Downloading {info['label']}"
            ):
                path = hf_hub_download(
                    repo_id=info["repo"], filename=info["file"], local_dir=str(target)
                )
        except Exception as error:  # noqa: BLE001
            raise SylvaError(
                SylvaErrorCode.MODEL_DOWNLOAD_FAILED,
                f"Could not download {info['label']}. Check your internet connection and try again. ({error})",
                {"model": name},
                error,
            ) from error
        return Path(path)

    def _check_space(self, size_mb: int) -> None:
        needed = int(size_mb * 1.15) + 100
        free = free_space_mb(self.models_dir)
        if 0 <= free < needed:
            raise SylvaError(
                SylvaErrorCode.DISK_FULL,
                f"Not enough free disk space: this model needs about {needed} MB, {free} MB are free.",
                {"needed_mb": needed, "free_space_mb": free},
            )

    def delete(self, name: str) -> int:
        """Remove a downloaded model; returns the number of bytes freed."""
        if name in LLM_MODELS:
            folders = [self.llm_dir / name]
        else:
            repo = self._asr_repo(name)
            if repo is None:
                raise not_found(f"Unknown model: {name}", model=name)
            if self.asr_dir is None:
                raise SylvaError(
                    SylvaErrorCode.NOT_AVAILABLE,
                    "No Sylva models folder is configured.",
                )
            folders = [self.asr_dir / ("models--" + repo.replace("/", "--"))]
        freed = 0
        for folder in folders:
            if folder.is_dir():
                freed += _DirProgress._size(folder)
                shutil.rmtree(folder, ignore_errors=True)
        return freed

    def list_models(self, selected_asr: str = "", selected_llm: str = "") -> list[dict]:
        can_fetch_asr = deps.available("faster_whisper")
        can_fetch_llm = deps.available("huggingface_hub")
        items: list[dict] = []
        for name, info in ASR_MODELS.items():
            items.append(
                {
                    "name": name,
                    "kind": "asr",
                    "label": info["label"],
                    "description": info["description"],
                    "size_mb": info["size_mb"],
                    "ram_mb": model_ram_mb(name),
                    "installed": self.is_asr_installed(name),
                    "selected": name == selected_asr,
                    "downloadable": can_fetch_asr,
                }
            )
        for name, info in LLM_MODELS.items():
            items.append(
                {
                    "name": name,
                    "kind": "llm",
                    "label": info["label"],
                    "description": info["description"],
                    "size_mb": info["size_mb"],
                    "ram_mb": info["ram_mb"],
                    "installed": self.is_llm_installed(name),
                    "selected": name == selected_llm,
                    "downloadable": can_fetch_llm,
                }
            )
        return items
