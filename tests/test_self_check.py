"""Test that `sylva-engine --self-check` imports optional components and checks the installation or build."""

from __future__ import annotations

import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

from engine import deps

ENGINE_DIR = Path(__file__).resolve().parents[1] / "engine"


def test_a_component_that_is_not_installed_is_reported_as_such(monkeypatch):
    monkeypatch.setitem(sys.modules, "llama_cpp", None)
    report = deps.self_check()
    entry = report["llama-cpp-python"]
    assert entry["ok"] is False or entry["ok"] is None
    assert "error" in entry


def test_missing_name_means_not_installed_but_a_missing_dependency_means_broken(monkeypatch):
    def fake_import(name, package=None):
        if name == "av":
            raise ModuleNotFoundError("No module named 'av'", name="av")
        if name == "tokenizers":
            raise ModuleNotFoundError("No module named 'rpds'", name="rpds")
        if name == "sounddevice":
            raise OSError("PortAudio library not found")
        return types.SimpleNamespace(
            __version__="1.0",
            get_supported_compute_types=lambda device: {"int8"},
            get_available_providers=lambda: ["CPUExecutionProvider"],
            snapshot_download=print,
        )

    monkeypatch.setattr(deps.importlib, "import_module", fake_import)
    report = deps.self_check()
    assert report["PyAV"] == {"ok": None, "error": "not installed"}
    assert report["tokenizers"]["ok"] is False and "rpds" in report["tokenizers"]["error"]
    assert report["sounddevice"]["ok"] is False and "PortAudio" in report["sounddevice"]["error"]
    assert report["ctranslate2"] == {"ok": True, "version": "1.0", "compute_types": ["int8"]}
    assert report["onnxruntime"]["providers"] == ["CPUExecutionProvider"]
    assert report["huggingface_hub"]["can_download"] is True


def test_a_probe_that_fails_marks_the_component_broken(monkeypatch):
    def fake_import(name, package=None):
        def broken(device):
            raise RuntimeError("libctranslate2.so: cannot open shared object file")

        return types.SimpleNamespace(
            __version__="4",
            get_supported_compute_types=broken,
            get_available_providers=lambda: [],
            snapshot_download=print,
        )

    monkeypatch.setattr(deps.importlib, "import_module", fake_import)
    entry = deps.self_check()["ctranslate2"]
    assert entry["ok"] is False and "cannot open shared object" in entry["error"]


def run_engine(*args: str) -> subprocess.CompletedProcess:
    import os

    env = {**os.environ, "PYTHONPATH": str(ENGINE_DIR), "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, "-m", "engine", *args], capture_output=True, text=True, env=env, timeout=120, check=False
    )


def test_the_command_line_flag_prints_json_and_exits_zero_when_nothing_is_broken():
    result = run_engine("--self-check")
    report = json.loads(result.stdout)
    assert report["engine"] and set(report["components"]) >= {
        "faster-whisper",
        "ctranslate2",
        "PyAV",
        "huggingface_hub",
        "onnxruntime",
    }
    broken = [name for name, entry in report["components"].items() if entry["ok"] is False]
    assert result.returncode == (1 if broken else 0)


def test_help_mentions_the_flag():
    result = run_engine("--help")
    assert result.returncode == 0 and "--self-check" in result.stdout


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_version_flag(flag):
    assert run_engine(flag).stdout.startswith("sylva-engine ")
