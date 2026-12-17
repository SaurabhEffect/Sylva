"""Structured errors translated into stable responses for the UI."""

from __future__ import annotations
import errno
import functools
import logging
import shutil
import sqlite3
import time
from collections.abc import Callable, Sequence
from enum import Enum
from pathlib import Path
from typing import Any, TypeVar

logger = logging.getLogger(__name__)
T = TypeVar("T")


class SylvaErrorCode(Enum):
    """Stable error codes shared with the UI (see docs/PROTOCOL.md)."""

    MODEL_DOWNLOAD_FAILED = "MODEL_DOWNLOAD_FAILED"
    MICROPHONE_NOT_AVAILABLE = "MICROPHONE_NOT_AVAILABLE"
    RECORDING_FAILED = "RECORDING_FAILED"
    AUDIO_FORMAT_INVALID = "AUDIO_FORMAT_INVALID"
    ASR_FAILED = "ASR_FAILED"
    STORAGE_FAILED = "STORAGE_FAILED"
    DISK_FULL = "DISK_FULL"
    OUT_OF_MEMORY = "OUT_OF_MEMORY"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    SEARCH_FAILED = "SEARCH_FAILED"
    STATISTICS_FAILED = "STATISTICS_FAILED"
    BACKUP_FAILED = "BACKUP_FAILED"
    INVALID_ARGUMENT = "INVALID_ARGUMENT"
    UNKNOWN_COMMAND = "UNKNOWN_COMMAND"
    NOT_FOUND = "NOT_FOUND"
    NOT_AVAILABLE = "NOT_AVAILABLE"  # an optional dependency or feature is missing
    MODEL_MISSING = "MODEL_MISSING"
    BUSY = "BUSY"
    CANCELLED = "CANCELLED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class SylvaError(Exception):
    def __init__(
        self,
        code: SylvaErrorCode,
        message: str,
        details: dict | None = None,
        original_error: BaseException | None = None,
    ):
        self.code = code
        self.message = message
        self.details = details or {}
        self.original_error = original_error
        super().__init__(f"[{code.value}] {message}")

    def to_dict(self) -> dict:
        """The error part of an IPC response."""
        return {
            "ok": False,
            "error_code": self.code.value,
            "error": self.message,
            "details": self.details,
        }


class Cancelled(SylvaError):
    """Raised inside a job when the user cancelled it."""

    def __init__(self, message: str = "Cancelled"):
        super().__init__(SylvaErrorCode.CANCELLED, message)


class NotAvailableError(SylvaError, RuntimeError):
    """An optional dependency is missing (also a ``RuntimeError`` for older callers)."""

    def __init__(
        self,
        message: str,
        details: dict | None = None,
        original_error: BaseException | None = None,
    ):
        super().__init__(SylvaErrorCode.NOT_AVAILABLE, message, details, original_error)


def invalid(message: str, **details: Any) -> SylvaError:
    return SylvaError(SylvaErrorCode.INVALID_ARGUMENT, message, details or None)


def not_found(message: str, **details: Any) -> SylvaError:
    return SylvaError(SylvaErrorCode.NOT_FOUND, message, details or None)


def not_available(message: str, **details: Any) -> SylvaError:
    return NotAvailableError(message, details or None)


def free_space_mb(path: Path | str | None = None) -> int:
    """Free disk space (MB) on the volume holding ``path`` (``-1`` if unknown)."""
    target = Path(path) if path else Path.cwd()
    while not target.exists() and target != target.parent:
        target = target.parent
    try:
        return shutil.disk_usage(target).free // (1024 * 1024)
    except OSError:
        return -1


def translate_exception(
    error: BaseException,
    *,
    default: SylvaErrorCode = SylvaErrorCode.INTERNAL_ERROR,
    context: str = "",
    path: Path | str | None = None,
) -> SylvaError:
    """Map any exception to a :class:`SylvaError` (``SylvaError`` is returned as is)."""
    if isinstance(error, SylvaError):
        return error
    prefix = f"{context}: " if context else ""
    if isinstance(error, MemoryError):
        return SylvaError(
            SylvaErrorCode.OUT_OF_MEMORY,
            "Out of memory. Close other programs, turn on Memory saver or pick a smaller model.",
            {"recommendation": "use_smaller_model"},
            error,
        )
    if isinstance(error, OSError):
        if error.errno == errno.ENOSPC:
            return SylvaError(
                SylvaErrorCode.DISK_FULL,
                "The disk is full. Free some space and try again.",
                {"free_space_mb": free_space_mb(path)},
                error,
            )
        if isinstance(error, PermissionError) or error.errno in (
            errno.EACCES,
            errno.EPERM,
        ):
            return SylvaError(
                SylvaErrorCode.PERMISSION_DENIED,
                f"{prefix}permission denied"
                + (f" for {error.filename}" if error.filename else ""),
                {"path": str(error.filename) if error.filename else None},
                error,
            )
        if isinstance(error, FileNotFoundError):
            return SylvaError(
                SylvaErrorCode.NOT_FOUND,
                f"{prefix}file not found"
                + (f": {error.filename}" if error.filename else ""),
                {"path": str(error.filename) if error.filename else None},
                error,
            )
    if isinstance(error, sqlite3.OperationalError) and "locked" in str(error).lower():
        return SylvaError(
            SylvaErrorCode.BUSY,
            "The database is busy. Try again in a moment.",
            None,
            error,
        )
    if isinstance(error, sqlite3.DatabaseError):
        return SylvaError(
            SylvaErrorCode.STORAGE_FAILED,
            f"{prefix}database error: {error}",
            None,
            error,
        )
    return SylvaError(
        default,
        f"{prefix}{error}" if prefix or str(error) else repr(error),
        None,
        error,
    )


def _decorator(
    code: SylvaErrorCode, context: str
) -> Callable[[Callable[..., T]], Callable[..., T]]:
    def decorate(func: Callable[..., T]) -> Callable[..., T]:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> T:
            try:
                return func(*args, **kwargs)
            except SylvaError:
                raise
            except Exception as error:  # noqa: BLE001 - translated, never swallowed
                logger.exception(
                    "%s error in %s", context, getattr(func, "__name__", func)
                )
                raise translate_exception(
                    error, default=code, context=context
                ) from error

        return wrapper

    return decorate


def handle_startup_errors(func: Callable[..., T]) -> Callable[..., T]:
    """Translate failures during engine start-up."""
    return _decorator(SylvaErrorCode.INTERNAL_ERROR, "start-up")(func)


def handle_recording_errors(func: Callable[..., T]) -> Callable[..., T]:
    """Translate failures of microphone capture."""
    return _decorator(SylvaErrorCode.RECORDING_FAILED, "recording")(func)


def handle_processing_errors(func: Callable[..., T]) -> Callable[..., T]:
    """Translate failures of the transcription pipeline."""
    return _decorator(SylvaErrorCode.ASR_FAILED, "processing")(func)


def handle_storage_errors(func: Callable[..., T]) -> Callable[..., T]:
    """Translate failures of database and file operations."""
    return _decorator(SylvaErrorCode.STORAGE_FAILED, "storage")(func)


def load_with_fallback(
    candidates: Sequence[tuple[str, Callable[[], T]]],
) -> tuple[str, T]:
    """Call each ``(name, loader)`` in turn and return the first that succeeds.
    Raises the last error if every loader fails.
    """
    last_error: BaseException | None = None
    for name, loader in candidates:
        try:
            logger.info("Loading %s", name)
            return name, loader()
        except Exception as error:  # noqa: BLE001
            last_error = error
            logger.warning("Could not load %s: %s", name, error)
    if last_error is None:
        raise ValueError("no candidates given")
    raise last_error


def retry_call(
    func: Callable[[], T],
    *,
    attempts: int = 3,
    delay: float = 0.5,
    retry_on: tuple[type[BaseException], ...] = (OSError,),
) -> T:
    """Call ``func`` up to ``attempts`` times, sleeping ``delay`` seconds between tries."""
    for attempt in range(1, attempts + 1):
        try:
            return func()
        except retry_on as error:
            if attempt == attempts:
                raise
            logger.warning("Attempt %d/%d failed: %s", attempt, attempts, error)
            time.sleep(delay * attempt)
    raise AssertionError("unreachable")  # pragma: no cover


def safe_microphone_init() -> bool:
    """True if ``sounddevice`` and PortAudio are usable and an input device exists."""
    try:
        import sounddevice as sd

        return any(device["max_input_channels"] > 0 for device in sd.query_devices())
    except (
        Exception
    ) as error:  # noqa: BLE001 - ImportError, OSError (no PortAudio), PortAudioError
        logger.info("Microphone unavailable: %s", error)
        return False


def ensure_data_directory(data_dir: Path) -> bool:
    """Create ``data_dir`` and check that it is writable."""
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        probe = data_dir / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError as error:
        logger.error("Cannot use data directory %s: %s", data_dir, error)
        return False
