"""Convert supported audio files to 16 kHz mono WAV."""

from __future__ import annotations
import logging
import wave
from collections.abc import Callable
from pathlib import Path
import numpy as np

from engine.audio.wavio import SAMPLE_RATE, WavWriter, is_canonical, wav_info
from engine.errors import Cancelled, SylvaError, SylvaErrorCode, free_space_mb

logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = (
    ".wav",
    ".mp3",
    ".m4a",
    ".mp4",
    ".aac",
    ".flac",
    ".ogg",
    ".oga",
    ".opus",
    ".webm",
    ".wma",
    ".aiff",
    ".aif",
)

ProgressFn = Callable[[float], None]
CancelFn = Callable[[], bool]


def _require_av():
    try:
        import av

        return av
    except ImportError as error:
        raise SylvaError(
            SylvaErrorCode.NOT_AVAILABLE,
            "Converting this audio file needs the 'av' package (it comes with faster-whisper). "
            "16 kHz mono 16-bit WAV files work without it.",
            {"missing": "av", "install": 'pip install -e "engine[asr]"'},
            error,
        ) from error


def probe_audio(path: Path | str) -> dict:
    """``{"duration_seconds", "sample_rate", "channels", "format"}`` or raise AUDIO_FORMAT_INVALID."""
    path = Path(path)
    info = wav_info(path)
    if info is not None:
        return {
            "duration_seconds": info["duration_seconds"],
            "sample_rate": info["rate"],
            "channels": info["channels"],
            "format": "wav",
        }
    av = _require_av()
    try:
        with av.open(str(path)) as container:
            stream = next((s for s in container.streams if s.type == "audio"), None)
            if stream is None:
                raise SylvaError(
                    SylvaErrorCode.AUDIO_FORMAT_INVALID,
                    "This file has no audio track.",
                    {"path": str(path)},
                )
            duration = None
            if container.duration:
                duration = container.duration / 1_000_000
            elif stream.duration and stream.time_base:
                duration = float(stream.duration * stream.time_base)
            return {
                "duration_seconds": duration,
                "sample_rate": stream.rate or stream.codec_context.sample_rate,
                "channels": stream.channels,
                "format": container.format.name,
            }
    except SylvaError:
        raise
    except Exception as error:
        raise SylvaError(
            SylvaErrorCode.AUDIO_FORMAT_INVALID,
            f"This audio file could not be read ({error}).",
            {"path": str(path)},
            error,
        ) from error


def _check_disk(destination: Path, seconds: float | None) -> None:
    needed_mb = int((seconds or 0) * SAMPLE_RATE * 2 / (1024 * 1024)) + 50
    free = free_space_mb(destination.parent)
    if 0 <= free < needed_mb:
        raise SylvaError(
            SylvaErrorCode.DISK_FULL,
            f"Not enough free disk space to prepare this audio ({needed_mb} MB needed, {free} MB free).",
            {"needed_mb": needed_mb, "free_space_mb": free},
        )


def prepare_audio(
    source: Path | str,
    destination: Path | str,
    *,
    progress: ProgressFn | None = None,
    cancelled: CancelFn | None = None,
) -> dict:
    """Write ``destination`` as 16 kHz mono 16-bit WAV from ``source``.
    Returns ``{"path", "sample_rate", "channels", "duration_seconds"}``. A partial output file
    is removed when the conversion fails or is cancelled.
    """
    source, destination = Path(source), Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    info = probe_audio(source)
    _check_disk(destination, info.get("duration_seconds"))
    temporary = destination.with_name(destination.name + ".partial")
    try:
        if (
            info["format"] == "wav"
            and info["sample_rate"] == SAMPLE_RATE
            and info["channels"] == 1
            and is_canonical(source)
        ):
            _copy_canonical(source, temporary, progress, cancelled)
        else:
            _convert_with_av(
                source, temporary, info.get("duration_seconds"), progress, cancelled
            )
        temporary.replace(destination)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    result = wav_info(destination) or {"duration_seconds": 0.0}
    if progress:
        progress(1.0)
    return {
        "path": str(destination),
        "sample_rate": SAMPLE_RATE,
        "channels": 1,
        "duration_seconds": result["duration_seconds"],
    }


def _copy_canonical(source: Path, destination: Path, progress, cancelled) -> None:
    """Re-write an already canonical WAV (also normalises odd headers); streamed."""
    with wave.open(str(source), "rb") as reader:
        total = max(1, reader.getnframes())
        done = 0
        with WavWriter(destination) as writer:
            while True:
                if cancelled is not None and cancelled():
                    raise Cancelled()
                block = reader.readframes(SAMPLE_RATE * 10)
                if not block:
                    break
                writer.write(block)
                done += len(block) // 2
                if progress:
                    progress(min(0.99, done / total))


def _convert_with_av(
    source: Path, destination: Path, duration: float | None, progress, cancelled
) -> None:
    av = _require_av()
    try:
        container = av.open(str(source))
    except Exception as error:  # noqa: BLE001
        raise SylvaError(
            SylvaErrorCode.AUDIO_FORMAT_INVALID,
            f"This audio file could not be opened ({error}).",
            {"path": str(source)},
            error,
        ) from error
    written = 0
    try:
        stream = next((s for s in container.streams if s.type == "audio"), None)
        if stream is None:
            raise SylvaError(
                SylvaErrorCode.AUDIO_FORMAT_INVALID,
                "This file has no audio track.",
                {"path": str(source)},
            )
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        with WavWriter(destination) as writer:

            def emit(frames) -> int:
                count = 0
                for out in frames or ():
                    samples = out.to_ndarray().reshape(-1).astype("<i2", copy=False)
                    writer.write(samples.tobytes())
                    count += samples.size
                return count

            try:
                for frame in container.decode(stream):
                    if cancelled is not None and cancelled():
                        raise Cancelled()
                    written += emit(resampler.resample(frame))
                    if progress and duration and frame.time is not None:
                        progress(min(0.99, max(0.0, frame.time / duration)))
                written += emit(resampler.resample(None))
            except (Cancelled, SylvaError):
                raise
            except Exception as error:  # noqa: BLE001
                if written == 0:
                    raise SylvaError(
                        SylvaErrorCode.AUDIO_FORMAT_INVALID,
                        f"This audio file could not be decoded ({error}).",
                        {"path": str(source)},
                        error,
                    ) from error
                logger.warning(
                    "Audio %s ended early while decoding (%s); kept %.1f s",
                    source,
                    error,
                    written / SAMPLE_RATE,
                )
    finally:
        container.close()
    if written == 0:
        raise SylvaError(
            SylvaErrorCode.AUDIO_FORMAT_INVALID,
            "This audio file contains no audio samples.",
            {"path": str(source)},
        )


def preprocess_wav(
    source: Path, destination: Path, target_rate: int = SAMPLE_RATE
) -> dict:
    """Convert ``source`` to 16 kHz mono 16-bit WAV at ``destination`` (``target_rate`` must be 16000)."""
    if target_rate != SAMPLE_RATE:
        raise ValueError(f"only {SAMPLE_RATE} Hz output is supported")
    return prepare_audio(source, destination)


def to_float32(samples: np.ndarray) -> np.ndarray:
    return samples.astype(np.float32) / 32768.0
