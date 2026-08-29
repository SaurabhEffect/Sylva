import wave
from pathlib import Path


def speech_segments(
    path: Path,
    frame_ms: int = 30,
    silence_threshold: int = 400,
    min_speech_ms: int = 120,
    max_chunk_seconds: float = 30,
) -> list[dict]:
    try:
        from silero_vad import get_speech_timestamps, load_silero_vad, read_audio

        timestamps = get_speech_timestamps(
            read_audio(str(path), sampling_rate=16000),
            load_silero_vad(),
            sampling_rate=16000,
        )
        intervals = [
            (item["start"] / 16000, item["end"] / 16000) for item in timestamps
        ]
    except (ImportError, ModuleNotFoundError, RuntimeError, OSError, ValueError):
        intervals = _energy_segments(path, frame_ms, silence_threshold, min_speech_ms)
    chunks = []
    for start, end in intervals:
        while end - start > max_chunk_seconds:
            chunks.append({"start": start, "end": start + max_chunk_seconds})
            start += max_chunk_seconds
        chunks.append({"start": start, "end": end})
    return chunks


def _energy_segments(
    path: Path, frame_ms: int, threshold: int, minimum_ms: int
) -> list[tuple[float, float]]:
    with wave.open(str(path), "rb") as audio:
        rate = audio.getframerate()
        frame_size = max(1, rate * frame_ms // 1000)
        intervals, start, position = [], None, 0
        while chunk := audio.readframes(frame_size):
            samples = memoryview(chunk).cast("h")
            active = (
                sum(abs(sample) for sample in samples) / max(1, len(samples))
                >= threshold
            )
            if active and start is None:
                start = position / rate
            if not active and start is not None:
                end = position / rate
                if (end - start) * 1000 >= minimum_ms:
                    intervals.append((start, end))
                start = None
            position += len(samples)
        if start is not None and (position / rate - start) * 1000 >= minimum_ms:
            intervals.append((start, position / rate))
    return intervals
