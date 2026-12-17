"""Voice activity detection using short-time energy."""

from __future__ import annotations
import wave
from collections.abc import Callable, Iterable
from pathlib import Path
import numpy as np
from engine.audio.wavio import SAMPLE_RATE, iter_pcm16

FRAME_MS = 30
MIN_SPEECH_RMS = 150.0
THRESHOLD_FLOOR = 100.0
ProgressFn = Callable[[float], None]


def frame_energies(
    path: Path | str,
    frame_ms: int = FRAME_MS,
    progress: ProgressFn | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> tuple[np.ndarray, float]:
    """RMS energy of every ``frame_ms`` frame of a canonical WAV, plus the frame length in seconds."""
    with wave.open(str(path), "rb") as audio:
        rate = audio.getframerate()
        total = max(1, audio.getnframes())
    frame_size = max(1, rate * frame_ms // 1000)
    block_frames = frame_size * 1000  # ~30 s per block
    energies: list[np.ndarray] = []
    carry = np.zeros(0, dtype=np.float64)
    done = 0
    for block in iter_pcm16(path, block_frames):
        if cancelled is not None and cancelled():
            break
        samples = (
            np.concatenate((carry, block.astype(np.float64)))
            if carry.size
            else block.astype(np.float64)
        )
        usable = (samples.size // frame_size) * frame_size
        if usable:
            frames = samples[:usable].reshape(-1, frame_size)
            energies.append(
                np.sqrt(np.mean(frames * frames, axis=1)).astype(np.float32)
            )
        carry = samples[usable:]
        done += block.size
        if progress is not None:
            progress(min(1.0, done / total))
    if carry.size >= frame_size // 2:
        energies.append(np.array([np.sqrt(np.mean(carry * carry))], dtype=np.float32))
    result = np.concatenate(energies) if energies else np.zeros(0, dtype=np.float32)
    return result, frame_size / rate


def speech_threshold(energies: np.ndarray) -> float | None:
    """Adaptive speech threshold for a recording, or ``None`` when it is effectively silent."""
    if energies.size == 0:
        return None
    p10, p95 = np.percentile(energies, [10, 95])
    if p95 < MIN_SPEECH_RMS:
        return None
    above_noise = min(3.0 * p10, 0.3 * p95)
    return float(max(THRESHOLD_FLOOR, 0.05 * p95, above_noise))


def regions_from_energies(
    energies: np.ndarray,
    frame_seconds: float,
    threshold: float,
    min_speech_s: float = 0.25,
    merge_gap_s: float = 0.7,
    pad_s: float = 0.25,
) -> list[tuple[float, float]]:
    """Turn frame energies into ``(start, end)`` speech regions in seconds."""
    if energies.size == 0:
        return []
    active = energies >= threshold
    if not active.any():
        return []
    padded = np.concatenate(([False], active, [False]))
    changes = np.flatnonzero(padded[1:] != padded[:-1])
    runs = [(int(changes[i]), int(changes[i + 1])) for i in range(0, len(changes), 2)]
    merged: list[list[int]] = []
    gap_frames = int(round(merge_gap_s / frame_seconds))
    for start, end in runs:
        if merged and start - merged[-1][1] <= gap_frames:
            merged[-1][1] = end
        else:
            merged.append([start, end])
    duration = energies.size * frame_seconds
    min_frames = int(round(min_speech_s / frame_seconds))
    out: list[tuple[float, float]] = []
    for start, end in merged:
        if end - start < min_frames:
            continue
        s = max(0.0, start * frame_seconds - pad_s)
        e = min(duration, end * frame_seconds + pad_s)
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def detect_speech(
    path: Path | str,
    progress: ProgressFn | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> dict:
    """Scan a canonical WAV: ``{"regions", "energies", "frame_seconds", "threshold", "duration_seconds"}``.
    ``regions`` is empty (and ``threshold`` is ``None``) for silent audio.
    """
    energies, frame_seconds = frame_energies(
        path, progress=progress, cancelled=cancelled
    )
    threshold = speech_threshold(energies)
    regions = (
        regions_from_energies(energies, frame_seconds, threshold)
        if threshold is not None
        else []
    )
    return {
        "regions": regions,
        "energies": energies,
        "frame_seconds": frame_seconds,
        "threshold": threshold,
        "duration_seconds": energies.size * frame_seconds,
    }


def speech_segments(
    path: Path,
    frame_ms: int = 30,
    silence_threshold: int = 400,
    min_speech_ms: int = 120,
    max_chunk_seconds: float = 30,
) -> list[dict]:
    """``[{"start", "end"}]`` speech chunks of at most ``max_chunk_seconds`` each.
    Uses the adaptive threshold when the audio is loud enough to have one, falling back to
    ``silence_threshold`` as a fixed floor so a silent file always gives ``[]``.
    """
    energies, frame_seconds = frame_energies(path, frame_ms=frame_ms)
    adaptive = speech_threshold(energies)
    if adaptive is None:
        return []
    threshold = min(adaptive, float(silence_threshold))
    intervals = regions_from_energies(
        energies,
        frame_seconds,
        max(threshold, THRESHOLD_FLOOR),
        min_speech_s=min_speech_ms / 1000.0,
    )
    return split_long(intervals, max_chunk_seconds)


def split_long(
    intervals: Iterable[tuple[float, float]], max_seconds: float
) -> list[dict]:
    chunks: list[dict] = []
    for start, end in intervals:
        while end - start > max_seconds:
            chunks.append({"start": start, "end": start + max_seconds})
            start += max_seconds
        chunks.append({"start": start, "end": end})
    return chunks


def detect_voice_activity_segments(path: Path, **kwargs) -> list[dict]:
    return speech_segments(path, **kwargs)


def _energy_segments(
    samples_or_path,
    frame_ms: int = 30,
    threshold: int = 400,
    minimum_ms: int = 120,
    sample_rate: int = SAMPLE_RATE,
) -> list[tuple[float, float]]:
    """Fixed-threshold segmentation of raw samples (a list/array) or of a WAV file path.
    A frame counts as speech when its mean absolute amplitude reaches ``threshold``.
    Returns ``(start, end)`` pairs in seconds; silence gives ``[]``.
    """
    if isinstance(samples_or_path, (str, Path)):
        with wave.open(str(samples_or_path), "rb") as audio:
            sample_rate = audio.getframerate()
            data = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")
    else:
        data = np.asarray(samples_or_path)
    if data.size == 0:
        return []
    sample_rate = sample_rate or SAMPLE_RATE
    frame_size = max(1, sample_rate * frame_ms // 1000)
    usable = (data.size // frame_size) * frame_size
    tail = data[usable:]
    level = []
    if usable:
        level = (
            np.abs(data[:usable].astype(np.float64))
            .reshape(-1, frame_size)
            .mean(axis=1)
            .tolist()
        )
    if tail.size:
        level.append(float(np.abs(tail.astype(np.float64)).mean()))
    intervals: list[tuple[float, float]] = []
    start: int | None = None
    for index, value in enumerate(level):
        if value >= threshold and start is None:
            start = index
        elif value < threshold and start is not None:
            intervals.append((start, index))
            start = None
    if start is not None:
        intervals.append((start, len(level)))
    total = data.size / sample_rate
    out = []
    for first, last in intervals:
        s = first * frame_size / sample_rate
        e = min(total, last * frame_size / sample_rate)
        if (e - s) * 1000 >= minimum_ms:
            out.append((s, e))
    return out
