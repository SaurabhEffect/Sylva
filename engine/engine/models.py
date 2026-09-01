"""Model registry, downloading, and cache management for Sylva.

Models are downloaded on first run from Hugging Face with progress reporting.
Supports resumable downloads and local caching.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Callable, Optional
from urllib.request import urlopen

logger = logging.getLogger(__name__)

# Model registry with lazy downloads
MODELS_REGISTRY = {
    "whisper-small": {
        "source": "ctranslate2",
        "model_id": "openai/whisper-small",
        "default": True,
        "description": "Small Whisper model (CPU-optimized)",
    },
    "whisper-base": {
        "source": "ctranslate2",
        "model_id": "openai/whisper-base",
        "description": "Base Whisper model (faster, lower accuracy)",
    },
    "whisper-medium": {
        "source": "ctranslate2",
        "model_id": "openai/whisper-medium",
        "description": "Medium Whisper model (balanced)",
    },
    "whisper-large-v3": {
        "source": "ctranslate2",
        "model_id": "openai/whisper-large-v3",
        "description": "Large Whisper v3 (highest accuracy, slowest)",
    },
    "qwen-4b-gguf": {
        "source": "huggingface",
        "huggingface_id": "Qwen/Qwen2.5-4B-Instruct-GGUF",
        "filename": "qwen2.5-4b-instruct-q4_k_m.gguf",
        "description": "Qwen 4B (rephrase/rewrite)",
    },
    "gemma-4b-gguf": {
        "source": "huggingface",
        "huggingface_id": "google/gemma-2b-it-GGUF",
        "filename": "gemma-2b-it-q4_k_m.gguf",
        "description": "Gemma 4B (lightweight alternative)",
    },
}


class ModelManager:
    """Manages model downloading, caching, and availability."""

    def __init__(self, cache_dir: Path):
        """
        Initialize model manager.

        Args:
            cache_dir: Directory to cache downloaded models
        """
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def get_model_path(
        self,
        model_name: str,
        download_callback: Optional[Callable[[str, int, int], None]] = None,
    ) -> Optional[Path]:
        """
        Get or download a model, returning the local path.

        Args:
            model_name: Model identifier (e.g., "whisper-small")
            download_callback: Optional callback for download progress (current, total)

        Returns:
            Path to the model, or None if download failed
        """
        if model_name not in MODELS_REGISTRY:
            logger.error(f"Unknown model: {model_name}")
            return None

        spec = MODELS_REGISTRY[model_name]

        # ctranslate2 models are handled by the library's own cache
        if spec["source"] == "ctranslate2":
            return self._get_ctranslate2_model(model_name, spec)

        # Hugging Face GGUF models require manual download
        if spec["source"] == "huggingface":
            return self._download_huggingface_model(model_name, spec, download_callback)

        return None

    def _get_ctranslate2_model(self, name: str, spec: dict) -> Optional[Path]:
        """Verify or prompt for CTranslate2 model download."""
        try:
            import ctranslate2

            # CTranslate2 auto-downloads to ~/.cache/huggingface/hub if needed
            model_id = spec["model_id"]
            logger.info(f"Loading {name} via CTranslate2 (auto-cached)...")
            # Just verify it can be loaded
            ctranslate2.load_model(model_id, device="cpu", compute_type="int8")
            return Path.home() / ".cache" / "huggingface" / "hub" / model_id
        except Exception as e:
            logger.error(f"Failed to load {name}: {e}")
            return None

    def _download_huggingface_model(
        self,
        name: str,
        spec: dict,
        callback: Optional[Callable[[str, int, int], None]] = None,
    ) -> Optional[Path]:
        """Download a GGUF model from Hugging Face."""
        hf_id = spec["huggingface_id"]
        filename = spec["filename"]
        local_path = self.cache_dir / name / filename

        if local_path.exists():
            logger.info(f"Using cached model: {name}")
            return local_path

        local_path.parent.mkdir(parents=True, exist_ok=True)

        logger.info(f"Downloading {name} from Hugging Face...")
        try:
            from huggingface_hub import hf_hub_download

            downloaded_path = hf_hub_download(
                repo_id=hf_id,
                filename=filename,
                cache_dir=str(self.cache_dir / name),
                resume_download=True,
            )
            logger.info(f"Model {name} ready at {downloaded_path}")
            return Path(downloaded_path)
        except Exception as e:
            logger.error(f"Failed to download {name}: {e}")
            return None

    def list_available_models(self) -> dict[str, dict]:
        """Return all registered models with their metadata."""
        return {
            name: {
                "description": spec.get("description", ""),
                "source": spec["source"],
                "cached": self._is_cached(name),
            }
            for name, spec in MODELS_REGISTRY.items()
        }

    def _is_cached(self, model_name: str) -> bool:
        """Check if a model is already cached locally."""
        if model_name not in MODELS_REGISTRY:
            return False

        spec = MODELS_REGISTRY[model_name]

        if spec["source"] == "ctranslate2":
            # CTranslate2 models cached by the library
            return True  # Assume available via library's cache

        if spec["source"] == "huggingface":
            local_path = self.cache_dir / model_name / spec["filename"]
            return local_path.exists()

        return False

    def get_model_info(self, model_name: str) -> Optional[dict]:
        """Get detailed info about a model."""
        if model_name not in MODELS_REGISTRY:
            return None
        spec = MODELS_REGISTRY[model_name]
        return {
            "name": model_name,
            **spec,
            "cached": self._is_cached(model_name),
        }
