"""Which optional packages are installed, found without importing (and so loading) them."""

from __future__ import annotations

import importlib
import importlib.util
import sys


def available(name: str) -> bool:
    """True when the top-level module ``name`` can be imported."""
    if name in sys.modules:
        return sys.modules[name] is not None  # ``None`` is how an import is blocked
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError, AttributeError):
        return False


_COMPONENTS = (
    ("faster-whisper", "faster_whisper", None),
    (
        "ctranslate2",
        "ctranslate2",
        lambda module: {
            "compute_types": sorted(module.get_supported_compute_types("cpu"))
        },
    ),
    ("PyAV", "av", None),
    ("tokenizers", "tokenizers", None),
    (
        "huggingface_hub",
        "huggingface_hub",
        lambda module: {"can_download": callable(module.snapshot_download)},
    ),
    (
        "onnxruntime",
        "onnxruntime",
        lambda module: {"providers": list(module.get_available_providers())},
    ),
    ("sounddevice", "sounddevice", None),
    ("llama-cpp-python", "llama_cpp", None),
)


def self_check() -> dict[str, dict]:
    """Really import every optional component (``available`` only looks for it) and report what happened.
    ``ok`` is True when it loads, None when it is simply not installed, and False when it is installed but
    cannot load (typically a missing native library). Used by ``sylva-engine --self-check`` to check a build.
    """
    report: dict[str, dict] = {}
    for label, name, probe in _COMPONENTS:
        try:
            module = importlib.import_module(name)
        except ModuleNotFoundError as error:
            if error.name == name:
                report[label] = {"ok": None, "error": "not installed"}
            else:  # something it needs is missing
                report[label] = {"ok": False, "error": f"ModuleNotFoundError: {error}"}
            continue
        except (
            Exception
        ) as error:  # noqa: BLE001 - an import can fail in many ways (OSError for a missing .so, ...)
            report[label] = {"ok": False, "error": f"{type(error).__name__}: {error}"}
            continue
        entry: dict = {
            "ok": True,
            "version": str(getattr(module, "__version__", "") or "") or None,
        }
        if probe is not None:
            try:
                entry.update(probe(module))
            except Exception as error:  # noqa: BLE001
                entry.update(ok=False, error=f"{type(error).__name__}: {error}")
        report[label] = entry
    return report
