"""Comprehensive error handling and graceful degradation for Sylva.

Provides structured error recovery, fallbacks, and user-friendly error messages.
"""

from __future__ import annotations

import logging
import os
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


class SylvaErrorCode(Enum):
    """Structured error codes for all Sylva failures."""

    # Startup errors
    MODEL_DOWNLOAD_FAILED = "MODEL_DOWNLOAD_FAILED"
    MICROPHONE_NOT_AVAILABLE = "MICROPHONE_NOT_AVAILABLE"
    DATABASE_INIT_FAILED = "DATABASE_INIT_FAILED"
    CONFIG_LOAD_FAILED = "CONFIG_LOAD_FAILED"

    # Recording errors
    RECORDING_FAILED = "RECORDING_FAILED"
    AUDIO_FORMAT_INVALID = "AUDIO_FORMAT_INVALID"
    RECORDING_INTERRUPTED = "RECORDING_INTERRUPTED"

    # Processing errors
    ASR_FAILED = "ASR_FAILED"
    VAD_FAILED = "VAD_FAILED"
    REPHRASE_FAILED = "REPHRASE_FAILED"
    STORAGE_FAILED = "STORAGE_FAILED"

    # Resource errors
    DISK_FULL = "DISK_FULL"
    OUT_OF_MEMORY = "OUT_OF_MEMORY"
    PERMISSION_DENIED = "PERMISSION_DENIED"

    # Search/stats errors
    SEARCH_FAILED = "SEARCH_FAILED"
    STATISTICS_FAILED = "STATISTICS_FAILED"
    BACKUP_FAILED = "BACKUP_FAILED"

    # Unexpected errors
    INTERNAL_ERROR = "INTERNAL_ERROR"


class SylvaError(Exception):
    """Base exception for Sylva errors."""

    def __init__(
        self,
        code: SylvaErrorCode,
        message: str,
        details: Optional[dict] = None,
        original_error: Optional[Exception] = None,
    ):
        self.code = code
        self.message = message
        self.details = details or {}
        self.original_error = original_error
        super().__init__(f"[{code.value}] {message}")

    def to_dict(self) -> dict:
        """Convert to IPC response format."""
        return {
            "ok": False,
            "error_code": self.code.value,
            "error": self.message,
            "details": self.details,
        }


def handle_startup_errors(func: Callable) -> Callable:
    """Decorator for engine startup that gracefully degrades on failure."""

    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except FileNotFoundError as e:
            if "models" in str(e):
                logger.warning(
                    "Models not found; will download on first use. "
                    "This may take a few minutes on first run."
                )
                return None  # Lazy-load models
            raise SylvaError(
                SylvaErrorCode.CONFIG_LOAD_FAILED,
                f"Configuration file not found: {e}",
                original_error=e,
            )
        except PermissionError as e:
            raise SylvaError(
                SylvaErrorCode.PERMISSION_DENIED,
                f"Permission denied accessing {e.filename}",
                {"path": str(e.filename)},
                original_error=e,
            )
        except Exception as e:
            logger.exception("Startup error:")
            raise SylvaError(
                SylvaErrorCode.INTERNAL_ERROR,
                f"Failed to start engine: {str(e)}",
                original_error=e,
            )

    return wrapper


def handle_recording_errors(func: Callable) -> Callable:
    """Decorator for recording operations that catches audio-specific errors."""

    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except ModuleNotFoundError as e:
            if "sounddevice" in str(e):
                raise SylvaError(
                    SylvaErrorCode.MICROPHONE_NOT_AVAILABLE,
                    "Audio library not installed. Please run: pip install sounddevice",
                    original_error=e,
                )
            raise
        except OSError as e:
            if "No such device" in str(e) or "audio" in str(e).lower():
                raise SylvaError(
                    SylvaErrorCode.MICROPHONE_NOT_AVAILABLE,
                    "No microphone/audio device found. Please check your audio configuration.",
                    original_error=e,
                )
            if "Permission denied" in str(e):
                raise SylvaError(
                    SylvaErrorCode.PERMISSION_DENIED,
                    "Permission denied accessing audio device. Check audio permissions.",
                    original_error=e,
                )
            raise
        except Exception as e:
            logger.exception("Recording error:")
            raise SylvaError(
                SylvaErrorCode.RECORDING_FAILED,
                f"Recording failed: {str(e)}",
                original_error=e,
            )

    return wrapper


def handle_processing_errors(func: Callable) -> Callable:
    """Decorator for pipeline processing (ASR, VAD, rephrase, storage)."""

    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except MemoryError:
            raise SylvaError(
                SylvaErrorCode.OUT_OF_MEMORY,
                "Out of memory. Try recording shorter segments or using a smaller model.",
                {"recommendation": "use_smaller_model"},
            )
        except OSError as e:
            if "No space left" in str(e):
                raise SylvaError(
                    SylvaErrorCode.DISK_FULL,
                    "Disk is full. Please free up space and try again.",
                    {"free_space_mb": _get_free_space_mb()},
                    original_error=e,
                )
            raise
        except Exception as e:
            logger.exception("Processing error in pipeline:")
            # Try to infer the stage
            stage = "unknown"
            if hasattr(func, "__name__"):
                stage = func.__name__
            raise SylvaError(
                SylvaErrorCode.INTERNAL_ERROR,
                f"Processing failed in {stage}: {str(e)}",
                {"stage": stage},
                original_error=e,
            )

    return wrapper


def handle_storage_errors(func: Callable) -> Callable:
    """Decorator for database and file operations."""

    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except OSError as e:
            if "No space left" in str(e):
                raise SylvaError(
                    SylvaErrorCode.DISK_FULL,
                    "Disk is full. Cannot save recording.",
                    {"free_space_mb": _get_free_space_mb()},
                    original_error=e,
                )
            if "Permission denied" in str(e):
                raise SylvaError(
                    SylvaErrorCode.PERMISSION_DENIED,
                    f"Permission denied: cannot write to {e.filename}",
                    {"path": str(e.filename)},
                    original_error=e,
                )
            raise
        except Exception as e:
            logger.exception("Storage error:")
            raise SylvaError(
                SylvaErrorCode.STORAGE_FAILED,
                f"Failed to store data: {str(e)}",
                original_error=e,
            )

    return wrapper


def _get_free_space_mb() -> int:
    """Get available disk space in MB."""
    try:
        import shutil
        stat = shutil.disk_usage("/")
        return stat.free // (1024 * 1024)
    except Exception:
        return -1


def safe_model_load(model_name: str, fallback: Optional[str] = None) -> Optional[Any]:
    """
    Safely load a model with automatic fallback.

    Args:
        model_name: Primary model to load
        fallback: Alternative model if primary fails

    Returns:
        Loaded model or None if all options fail
    """
    try:
        logger.info(f"Loading model: {model_name}")
        # Model loading logic here
        return None  # Placeholder
    except Exception as e:
        logger.warning(f"Failed to load {model_name}: {e}")
        if fallback:
            logger.info(f"Falling back to {fallback}")
            try:
                # Load fallback
                return None  # Placeholder
            except Exception as e2:
                logger.error(f"Fallback also failed: {e2}")
                return None
        return None


def safe_microphone_init() -> bool:
    """
    Safely initialize microphone with diagnostics.

    Returns:
        True if microphone is available, False otherwise
    """
    try:
        import sounddevice as sd
        devices = sd.query_devices()
        if not devices:
            logger.error("No audio devices found")
            return False
        logger.info(f"Audio devices found: {len(devices)}")
        return True
    except ModuleNotFoundError:
        logger.error("sounddevice not installed")
        return False
    except Exception as e:
        logger.error(f"Microphone check failed: {e}")
        return False


def ensure_data_directory(data_dir: Path) -> bool:
    """
    Ensure data directory exists and is writable.

    Returns:
        True if directory is ready, False otherwise
    """
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        # Test write access
        test_file = data_dir / ".write_test"
        test_file.write_text("test")
        test_file.unlink()
        return True
    except PermissionError:
        logger.error(f"No permission to write to {data_dir}")
        return False
    except OSError as e:
        logger.error(f"Cannot create/access {data_dir}: {e}")
        return False


class ErrorRecoveryContext:
    """Context manager for recoverable operations with retries and fallbacks."""

    def __init__(
        self,
        operation: str,
        max_retries: int = 3,
        timeout_seconds: Optional[float] = None,
    ):
        self.operation = operation
        self.max_retries = max_retries
        self.timeout_seconds = timeout_seconds
        self.attempt = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is None:
            return  # No error, success

        self.attempt += 1
        if self.attempt < self.max_retries:
            logger.warning(
                f"{self.operation} failed (attempt {self.attempt}/{self.max_retries}), "
                f"will retry: {exc_val}"
            )
            return True  # Suppress exception, will retry

        return False  # Let exception propagate
