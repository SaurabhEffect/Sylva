"""RAM estimates, model selection, and low-memory defaults."""

from __future__ import annotations

import ctypes
import gc
import logging
import os
import sys
from collections.abc import Iterable
from dataclasses import dataclass

logger = logging.getLogger(__name__)
MB = 1024 * 1024
MODEL_RAM_MB: dict[str, int] = {
    "tiny": 400,
    "base": 600,
    "small": 1100,
    "medium": 2400,
    "turbo": 2800,
    "large": 4000,
}
HEADROOM_MB = 350
LOW_RAM_TOTAL_MB = 6600


def get_memory_info() -> dict:
    """``{"total_mb", "available_mb", "rss_mb"}``; a value is ``None`` when unknown."""
    total = available = rss = None
    try:
        import psutil

        memory = psutil.virtual_memory()
        total, available = memory.total / MB, memory.available / MB
        rss = psutil.Process().memory_info().rss / MB
    except Exception:
        total, available = _fallback_memory()
        rss = _fallback_rss()
    return {
        "total_mb": None if total is None else round(total),
        "available_mb": None if available is None else round(available),
        "rss_mb": None if rss is None else round(rss),
    }


def _fallback_memory() -> tuple[float | None, float | None]:
    try:
        values = {}
        with open("/proc/meminfo", encoding="ascii") as handle:
            for line in handle:
                key, _, rest = line.partition(":")
                values[key] = int(rest.split()[0]) / 1024  # kB -> MB
        return values.get("MemTotal"), values.get("MemAvailable", values.get("MemFree"))
    except (OSError, ValueError, IndexError):
        pass
    if sys.platform == "win32":
        try:

            class Status(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = Status()
            status.dwLength = ctypes.sizeof(Status)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))  # type: ignore[attr-defined]
            return status.ullTotalPhys / MB, status.ullAvailPhys / MB
        except Exception:  # noqa: BLE001
            return None, None
    try:
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / MB
        return total, None
    except (ValueError, OSError, AttributeError):
        return None, None


def _fallback_rss() -> float | None:
    try:
        with open("/proc/self/status", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def release_memory() -> None:
    """Collect garbage and ask glibc to return freed pages to the operating system."""
    gc.collect()
    if sys.platform.startswith("linux"):
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except (OSError, AttributeError):
            pass


def _family(name: str) -> str:
    """Map any faster-whisper model name to a key of :data:`MODEL_RAM_MB`."""
    lowered = name.lower()
    if lowered in ("turbo", "large-v3-turbo"):
        return "turbo"
    if lowered.startswith("distil-"):
        lowered = lowered[len("distil-") :]
        if lowered.startswith("large"):
            return "medium"  # distil-large has roughly the size of medium
    lowered = lowered.removesuffix(".en")
    if lowered.startswith("large"):
        return "large"
    return lowered if lowered in MODEL_RAM_MB else "medium"


def model_ram_mb(name: str) -> int:
    """Estimated peak RAM (MB) for Whisper model ``name`` (a path counts as ``medium``)."""
    return MODEL_RAM_MB[_family(name)]


@dataclass
class ModelChoice:
    name: str
    requested: str
    downgraded: bool
    reason: str = ""
    low_ram: bool = False


def choose_model(
    requested: str,
    available_mb: float | None,
    installed: Iterable[str] = (),
    headroom_mb: int = HEADROOM_MB,
) -> ModelChoice:
    """The RAM guard: ``requested`` if it fits in free RAM, else the largest smaller model that
    is *already downloaded* and fits.

    Nothing is downloaded on the user's behalf. When no smaller model is installed the
    requested one is kept (``low_ram=True`` and a ``reason`` the UI shows) - Sylva never
    refuses to run a model the user chose.
    """
    if available_mb is None or model_ram_mb(requested) + headroom_mb <= available_mb:
        return ModelChoice(requested, requested, False)

    budget = available_mb - headroom_mb
    requested_cost = model_ram_mb(requested)
    installed_names = [name for name in installed if name != requested]
    fitting = [
        name
        for name in installed_names
        if model_ram_mb(name) < requested_cost and model_ram_mb(name) <= budget
    ]
    if fitting:
        chosen = max(fitting, key=model_ram_mb)
        reason = (
            f"Only about {available_mb:.0f} MB of RAM is free and '{requested}' needs roughly "
            f"{requested_cost} MB, so the smaller '{chosen}' model is used for now."
        )
        return ModelChoice(chosen, requested, True, reason)
    reason = (
        f"Only about {available_mb:.0f} MB of RAM is free and '{requested}' needs roughly "
        f"{requested_cost} MB, so it may be slow. Close other programs, or download a smaller "
        "model in Settings."
    )
    return ModelChoice(requested, requested, False, reason, low_ram=True)


def plan_runtime(
    config, info: dict | None = None, installed: Iterable[str] = ()
) -> dict:
    """Describe what the engine will do with the current settings and RAM (for the UI)."""
    info = info or get_memory_info()
    requested = config.model_size
    warnings: list[str] = []
    if config.model_path:
        effective, downgraded = config.model_path, False
        model_cost = model_ram_mb(config.model_path)
    elif config.ram_guard:
        choice = choose_model(requested, info.get("available_mb"), installed)
        effective, downgraded = choice.name, choice.downgraded
        model_cost = model_ram_mb(effective)
        if choice.reason:
            warnings.append(choice.reason)
    else:
        effective, downgraded = requested, False
        model_cost = model_ram_mb(requested)
        available = info.get("available_mb")
        if available is not None and model_cost + HEADROOM_MB > available:
            warnings.append(
                f"'{effective}' needs roughly {model_cost} MB but only {available} MB is free; "
                "the computer may become very slow. Turn the RAM guard on."
            )
    return {
        "total_ram_mb": info.get("total_mb"),
        "available_ram_mb": info.get("available_mb"),
        "memory_saver_active": config.memory_saver_mode,
        "model_size_requested": requested,
        "model_size_effective": effective,
        "model_ram_mb": model_cost,
        "model_downgraded": downgraded,
        "window_seconds": config.window_seconds,
        "beam_size_effective": config.effective_beam_size,
        "warnings": warnings,
    }


def recommended_model_for(total_mb: float | None) -> str:
    if total_mb is None:
        return "small"
    if total_mb <= 2600:
        return "tiny"
    if total_mb <= 3400:
        return "base"
    return "small"


def apply_first_run_defaults(config, database, info: dict | None = None) -> dict | None:
    """On the very first start choose settings that suit this machine and save them.
    Returns ``{"total_mb", "changes"}`` on the first start, ``None`` afterwards.
    """
    if database.get_setting("memory_saver_mode") is not None:
        return None
    info = info or get_memory_info()
    total = info.get("total_mb")
    changes: dict = {}
    if total is not None and total <= LOW_RAM_TOTAL_MB:
        changes["memory_saver_mode"] = True
        changes["model_size"] = recommended_model_for(total)
    if changes:
        config.apply(changes, strict=False)
    config.save_to_db(database)  # also records that the first start happened
    logger.info("First start: %s MB RAM, applied %s", total, changes or "defaults")
    return {"total_mb": total, "changes": changes}
