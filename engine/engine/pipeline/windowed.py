"""Transcribe long recordings in bounded windows."""

from __future__ import annotations
import logging
import tempfile
from collections.abc import Callable
from pathlib import Path
from engine.audio.chunking import plan_windows
from engine.audio.vad import detect_speech
from engine.audio.wavio import read_window, write_wav
from engine.errors import Cancelled
from engine.memory_saver import release_memory

logger = logging.getLogger(__name__)

ProgressFn = Callable[[float, str], None]
CONTEXT_CHARS = 240
LANGUAGE_CONFIDENCE = 0.5


class ChunkFileAdapter:
    """Lets an older ASR object that only has ``transcribe_chunk(path, language)`` take windows."""

    def __init__(self, asr, tmp_dir: Path | None = None):
        self.asr = asr
        self.tmp_dir = tmp_dir

    def transcribe_array(
        self, audio, language=None, initial_prompt=None, *, offset=0.0, cancelled=None
    ) -> dict:
        import numpy as np

        with tempfile.TemporaryDirectory(
            prefix="sylva-chunk-", dir=self.tmp_dir
        ) as folder:
            chunk = Path(folder) / "chunk.wav"
            write_wav(chunk, np.clip(audio * 32768.0, -32768, 32767).astype("<i2"))
            result = self.asr.transcribe_chunk(chunk, language)
        segments = [
            {
                **segment,
                "start": segment["start"] + offset,
                "end": segment["end"] + offset,
            }
            for segment in result.get("segments", [])
        ]
        return {
            "segments": segments,
            "language": result.get("language"),
            "language_probability": None,
        }

    @property
    def model_label(self) -> str:
        return str(
            getattr(self.asr, "model_path", None)
            or getattr(self.asr, "model_size", "unknown")
        )


def transcribe_wav(
    asr,
    wav_path: Path | str,
    *,
    language: str | None = None,
    initial_prompt: str | None = None,
    window_seconds: int = 240,
    speech: dict | None = None,
    progress: ProgressFn | None = None,
    cancelled: Callable[[], bool] | None = None,
    trim_memory: bool = True,
) -> dict:
    """Transcribe a canonical (16 kHz mono 16-bit) WAV with ``asr.transcribe_array``.
    ``speech`` may carry a previous :func:`engine.audio.vad.detect_speech` result. Returns
    ``{"text", "segments", "language", "model", "silent"}``; ``silent`` is true when no speech
    was found, in which case the speech model was never invoked.
    """
    wav_path = Path(wav_path)
    if speech is None:
        speech = detect_speech(wav_path, cancelled=cancelled)
    regions = speech["regions"]
    model = getattr(asr, "model_label", None) or str(
        getattr(asr, "model_size", "unknown")
    )
    if not regions:
        return {
            "text": "",
            "segments": [],
            "language": language or None,
            "model": model,
            "silent": True,
        }

    windows = plan_windows(
        regions, float(window_seconds), speech["energies"], speech["frame_seconds"]
    )
    total = sum(end - start for start, end in windows) or 1.0
    done = 0.0
    segments: list[dict] = []
    language_used = language or None
    detected: str | None = None
    previous_tail = ""
    for index, (start, end) in enumerate(windows):
        if cancelled is not None and cancelled():
            raise Cancelled()
        if progress:
            progress(done / total, f"Transcribing {index + 1} of {len(windows)}")
        audio = read_window(wav_path, start, end)
        prompt = (
            " ".join(part for part in (initial_prompt, previous_tail) if part).strip()
            or None
        )
        result = asr.transcribe_array(
            audio, language_used, prompt, offset=start, cancelled=cancelled
        )
        del audio
        if detected is None and result.get("language"):
            detected = result["language"]
            if (
                language_used is None
                and (result.get("language_probability") or 0) >= LANGUAGE_CONFIDENCE
            ):
                language_used = (
                    detected  # lock the language so later windows skip detection
                )
        new_segments = result.get("segments", [])
        segments.extend(new_segments)
        if new_segments:
            previous_tail = " ".join(item["text"] for item in new_segments)[
                -CONTEXT_CHARS:
            ]
        done += end - start
        if trim_memory and len(windows) > 1:
            release_memory()
    if progress:
        progress(1.0, "Transcribed")
    return {
        "text": " ".join(item["text"] for item in segments),
        "segments": segments,
        "language": language or detected,
        "model": model,
        "silent": False,
    }
