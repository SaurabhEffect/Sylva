"""Shared fixtures for the Sylva engine tests.

Everything here runs without a microphone, a Whisper model or an internet connection: the
speech model is replaced by small fakes and the microphone by a fake ``sounddevice`` module.
"""

from __future__ import annotations

import base64
import json
import sys
import threading
import time
import types
from pathlib import Path

import numpy as np
import pytest

from engine.ipc_server import IPCServer
from tests.helpers import SAMPLE_RATE, make_noise, make_speechlike, write_wav  # noqa: E402,F401


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: slow tests (run them with -m slow)")
    config.addinivalue_line("markers", "integration: starts the engine as a separate process")
    config.addinivalue_line("markers", "performance: timing / memory measurements")


def pytest_collection_modifyitems(config, items):
    """Skip ``slow`` tests unless they were asked for with ``-m``."""
    if "slow" in (config.getoption("-m") or ""):
        return
    skip = pytest.mark.skip(reason="slow test; run with -m slow")
    for item in items:
        if "slow" in item.keywords:
            item.add_marker(skip)


# ── Audio helpers (see helpers.py) ────────────────────────────────────────────
@pytest.fixture
def speech_wav(tmp_path) -> Path:
    """1 s noise, 6 s tone, 1 s noise, 5 s tone, 30 s noise, 12 s tone, 2 s noise (57 s)."""
    samples = np.concatenate(
        [
            make_noise(1),
            make_speechlike(6),
            make_noise(1),
            make_speechlike(5),
            make_noise(30),
            make_speechlike(12),
            make_noise(2),
        ]
    )
    return write_wav(tmp_path / "speech.wav", samples)


@pytest.fixture
def silent_wav(tmp_path) -> Path:
    return write_wav(tmp_path / "silent.wav", np.zeros(SAMPLE_RATE * 3, dtype="<i2"))


@pytest.fixture
def stereo_44k_wav(tmp_path) -> Path:
    t = np.arange(44100 * 3) / 44100
    left = (3000 * np.sin(2 * np.pi * 300 * t)).astype("<i2")
    right = (2000 * np.sin(2 * np.pi * 500 * t)).astype("<i2")
    return write_wav(tmp_path / "stereo.wav", np.stack([left, right], axis=1), rate=44100, channels=2)


# ── Engine objects ────────────────────────────────────────────────────────────
@pytest.fixture
def data_root(tmp_path) -> Path:
    return tmp_path / "data"


@pytest.fixture
def config(data_root):
    from engine.config import Config

    cfg = Config(data_root)
    cfg.ensure_directories()
    return cfg


@pytest.fixture
def database(config):
    from engine.storage.db import Database

    db = Database(config.database_path)
    yield db
    db.close()


class FakeWindowASR:
    """Stands in for ``ASREngine``: one segment per window, deterministic text."""

    model_label = "fake:windowed"

    def __init__(self, text: str = "um namaste dosto main main aaj बात करेंगे", language: str = "hi"):
        self.text = text
        self.language = language
        self.calls: list[dict] = []
        self.unloads = 0
        self.configured = 0

    def configure(self, *args, **kwargs):
        self.configured += 1

    def transcribe_array(self, audio, language=None, initial_prompt=None, *, offset=0.0, cancelled=None):
        self.calls.append(
            {
                "offset": round(offset, 2),
                "seconds": round(len(audio) / SAMPLE_RATE, 2),
                "language": language,
                "prompt": initial_prompt,
            }
        )
        return {
            "segments": [{"start": offset + 0.2, "end": offset + 1.5, "text": self.text, "confidence": -0.2}],
            "language": self.language,
            "language_probability": 0.9,
        }

    def unload(self, blocking=False):
        self.unloads += 1
        return True


@pytest.fixture
def fake_asr():
    return FakeWindowASR()


class FakeSoundDevice(types.ModuleType):
    """A minimal ``sounddevice``: one input device that "hears" a 440 Hz tone."""

    fail_at_16k = False

    class RawInputStream:
        def __init__(self, samplerate, channels, dtype, blocksize, device, callback):
            if samplerate == 16000 and FakeSoundDevice.fail_at_16k:
                raise RuntimeError("Invalid sample rate")
            self.rate, self.callback, self.blocksize = samplerate, callback, blocksize
            self._run = False
            self._thread = None

        def start(self):
            self._run = True

            def feed():
                position = 0
                while self._run:
                    n = self.blocksize
                    t = (np.arange(n) + position) / self.rate
                    position += n
                    self.callback((4000 * np.sin(2 * np.pi * 440 * t)).astype("<i2").tobytes(), n, None, None)
                    time.sleep(0.005)

            self._thread = threading.Thread(target=feed, daemon=True)
            self._thread.start()

        def stop(self):
            self._run = False
            if self._thread:
                self._thread.join(1)

        def close(self):
            pass

    def __init__(self):
        super().__init__("sounddevice")
        self.default = types.SimpleNamespace(device=(1, None))

    def query_devices(self, device=None, kind=None):
        devices = [
            {"name": "Speakers", "max_input_channels": 0, "default_samplerate": 44100},
            {"name": "USB Microphone", "max_input_channels": 1, "default_samplerate": 48000},
        ]
        if kind:
            return devices[1 if device is None else device]
        return devices


@pytest.fixture
def fake_sounddevice(monkeypatch):
    module = FakeSoundDevice()
    FakeSoundDevice.fail_at_16k = False
    monkeypatch.setitem(sys.modules, "sounddevice", module)
    return module


@pytest.fixture
def fake_whisper(monkeypatch):
    """Install a pretend ``faster_whisper`` so the real engine code runs without model files."""
    from tests.helpers import make_fake_faster_whisper

    module = make_fake_faster_whisper()
    module.WhisperModel.instances = []
    module.WhisperModel.script = None
    module.WhisperModel.unsupported = ()
    module.WhisperModel.load_error = None
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", module.utils)
    return module


@pytest.fixture
def no_faster_whisper(monkeypatch):
    """Make ``import faster_whisper`` fail, as on a machine without the optional dependency."""
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", None)


@pytest.fixture
def server(data_root, fake_asr):
    from engine.ipc_server import IPCServer

    instance = IPCServer(data_root, asr=fake_asr)
    yield instance
    instance.close()


class Rpc:
    """Tiny helper to call a server and unwrap the answer."""

    def __init__(self, server):
        self.server = server
        self._next = 0

    def raw(self, command: str, **params) -> dict:
        self._next += 1
        line = json.dumps({"id": self._next, "command": command, "params": params})
        return json.loads(self.server.handle_request(line))

    def __call__(self, command: str, **params):
        answer = self.raw(command, **params)
        assert answer["ok"], answer
        return answer["result"]

    def wait_job(self, job_id: str, timeout: float = 20.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = self("get_job", job_id=job_id)
            if job["status"] in ("done", "failed", "cancelled"):
                return job
            time.sleep(0.02)
        raise AssertionError(f"job {job_id} did not finish")


@pytest.fixture
def rpc(server):
    return Rpc(server)


# ── Older fixtures kept for the existing tests ────────────────────────────────
@pytest.fixture
def mock_config():
    from engine.config import Config

    cfg = Config()
    cfg.model_size = "base"
    cfg.device = "cpu"
    cfg.compute_type = "int8"
    cfg.language = "en"
    return cfg


# ── Helpers shared by the protocol tests ──────────────────────────────────────
class BlockingASR(FakeWindowASR):
    """Holds every transcription until released, so tests can look at a running job."""

    def __init__(self):
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def transcribe_array(self, *args, **kwargs):
        self.entered.set()
        assert self.release.wait(15), "test forgot to release the ASR"
        return super().transcribe_array(*args, **kwargs)


@pytest.fixture
def make_server(data_root):
    created = []

    def make(**kwargs):
        instance = IPCServer(kwargs.pop("data_root", data_root), **kwargs)
        created.append(instance)
        return instance, Rpc(instance)

    yield make
    for instance in created:
        instance.close()


def upload(rpc, path, filename=None, chunk=64 * 1024, **params):
    data = Path(path).read_bytes()
    begin = rpc("import_audio_begin", filename=filename or Path(path).name, size=len(data))
    for index in range(0, len(data), chunk):
        rpc(
            "import_audio_chunk",
            upload_id=begin["upload_id"],
            data=base64.b64encode(data[index : index + chunk]).decode(),
        )
    return rpc("import_audio_finish", upload_id=begin["upload_id"], **params)


def import_and_process(rpc, wav):
    result = upload(rpc, wav, process=True)
    rpc.wait_job(result["job"]["id"])
    return result["recording"]["id"]


def error_of(rpc, command, **params):
    answer = rpc.raw(command, **params)
    assert answer["ok"] is False, answer
    return answer
