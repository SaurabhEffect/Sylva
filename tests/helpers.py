"""Small audio helpers shared by the tests (no pytest dependency)."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16000


def make_speechlike(seconds: float, amplitude: int = 3000, frequency: float = 220.0) -> np.ndarray:
    """A loud, amplitude-modulated tone: counts as "speech" for the energy detector."""
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    wave_ = amplitude * np.sin(2 * np.pi * frequency * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))
    return wave_.astype("<i2")


def make_noise(seconds: float, amplitude: float = 15.0, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.normal(0, amplitude, int(SAMPLE_RATE * seconds)).astype("<i2")


def write_wav(path: Path, samples: np.ndarray, rate: int = SAMPLE_RATE, channels: int = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(np.asarray(samples, dtype="<i2").tobytes())
    return path


class EncoderUnavailable(Exception):
    """The installed PyAV cannot write this format (builds differ in which encoders they include)."""


def encode_audio(path: Path, codec: str, rate: int, seconds: float = 2.0, container: str | None = None) -> Path:
    """Write ``seconds`` of the speech-like tone as a real compressed file (mp3, flac, aac, opus ...) with PyAV."""
    import av

    pcm = make_speechlike(seconds)
    count = int(seconds * rate)
    tone = np.interp(np.linspace(0, len(pcm) - 1, count), np.arange(len(pcm)), pcm).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        output = av.open(str(path), "w", format=container)
        stream = output.add_stream(codec, rate=rate)
        stream.layout = "mono"
        formats = stream.codec_context.codec.audio_formats
        resampler = av.AudioResampler(format=formats[0].name if formats else "s16", layout="mono", rate=rate)
    except (av.error.FFmpegError, ValueError, OSError) as error:
        raise EncoderUnavailable(f"{codec}: {error}") from error
    try:
        for start in range(0, count, 4096):
            frame = av.AudioFrame.from_ndarray(tone[start : start + 4096].reshape(1, -1), format="s16", layout="mono")
            frame.sample_rate = rate
            for converted in resampler.resample(frame):
                for packet in stream.encode(converted):
                    output.mux(packet)
        for converted in resampler.resample(None):
            for packet in stream.encode(converted):
                output.mux(packet)
        for packet in stream.encode(None):
            output.mux(packet)
    except (av.error.FFmpegError, ValueError, OSError) as error:
        raise EncoderUnavailable(f"{codec}: {error}") from error
    finally:
        output.close()
    return path


import types  # noqa: E402

REPOS = {
    "tiny": "Systran/faster-whisper-tiny",
    "base": "Systran/faster-whisper-base",
    "small": "Systran/faster-whisper-small",
    "medium": "Systran/faster-whisper-medium",
    "large-v3": "Systran/faster-whisper-large-v3",
}


class FakeSegment:
    def __init__(self, start, end, text, no_speech_prob=0.0, avg_logprob=-0.3):
        self.start, self.end, self.text = start, end, text
        self.no_speech_prob, self.avg_logprob = no_speech_prob, avg_logprob


class FakeInfo:
    def __init__(self, language="en", probability=0.97, duration=0.0):
        self.language, self.language_probability, self.duration = language, probability, duration


def install_fake_model(models_dir: Path, name: str) -> Path:
    """Create the on-disk layout the Hugging Face cache uses for a downloaded Whisper model."""
    folder = Path(models_dir) / "whisper" / ("models--" + REPOS[name].replace("/", "--")) / "snapshots" / "abc123"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "model.bin").write_bytes(b"\0" * 1024)
    (folder / "config.json").write_text("{}")
    return folder


def make_fake_faster_whisper() -> types.ModuleType:
    """A stand-in module with ``WhisperModel`` and ``utils.download_model`` that records its calls."""
    module = types.ModuleType("faster_whisper")
    utils = types.ModuleType("faster_whisper.utils")
    utils._MODELS = dict(REPOS)

    def download_model(size_or_id, output_dir=None, local_files_only=False, cache_dir=None, **kwargs):
        root = Path(cache_dir) if cache_dir else Path.home() / ".cache" / "huggingface" / "hub"
        repo = REPOS.get(size_or_id, size_or_id)
        snapshots = root / ("models--" + repo.replace("/", "--")) / "snapshots"
        found = sorted(snapshots.glob("*")) if snapshots.is_dir() else []
        if found:
            return str(found[-1])
        if local_files_only:
            raise FileNotFoundError(f"{size_or_id} is not downloaded")
        folder = snapshots / "abc123"
        folder.mkdir(parents=True)
        (folder / "model.bin").write_bytes(b"\0" * 1024)
        (folder / "config.json").write_text("{}")
        module.downloads.append(size_or_id)
        return str(folder)

    class WhisperModel:
        instances: list = []
        script = None
        unsupported: tuple = ()
        load_error = None

        def __init__(self, path, device="cpu", compute_type="default", cpu_threads=0, num_workers=1, **kwargs):
            if WhisperModel.load_error is not None:
                raise WhisperModel.load_error
            if compute_type in WhisperModel.unsupported:
                raise ValueError(f"Requested {compute_type} compute type, but the target device does not support it")
            self.path, self.device, self.compute_type = path, device, compute_type
            self.cpu_threads, self.num_workers, self.kwargs = cpu_threads, num_workers, kwargs
            self.calls: list = []
            WhisperModel.instances.append(self)

        def transcribe(self, audio, **kwargs):
            self.calls.append((audio, kwargs))
            if WhisperModel.script is not None:
                segments, info = WhisperModel.script(audio, kwargs)
            else:
                seconds = len(audio) / SAMPLE_RATE
                segments = [FakeSegment(0.0, seconds, f"window {len(self.calls)}")]
                info = FakeInfo(kwargs.get("language") or "en", 0.97, seconds)
            return (segment for segment in segments), info

    module.WhisperModel = WhisperModel
    module.utils = utils
    module.downloads = []
    utils.download_model = download_model
    return module
