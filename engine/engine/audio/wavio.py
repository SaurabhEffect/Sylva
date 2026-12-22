"""Streaming helpers for canonical 16 kHz mono WAV files."""

from __future__ import annotations
import struct
import wave
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO
import numpy as np

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2


def wav_info(path: Path | str) -> dict | None:
    """``{"frames","rate","channels","width","duration_seconds"}`` for a PCM WAV, else ``None``."""
    try:
        with wave.open(str(path), "rb") as audio:
            frames, rate = audio.getnframes(), audio.getframerate()
            return {
                "frames": frames,
                "rate": rate,
                "channels": audio.getnchannels(),
                "width": audio.getsampwidth(),
                "duration_seconds": frames / rate if rate else 0.0,
            }
    except (wave.Error, EOFError, OSError):
        return None


def is_canonical(path: Path | str) -> bool:
    """True for 16 kHz mono 16-bit PCM WAV - the format everything downstream expects."""
    info = wav_info(path)
    if info is None:
        return False
    return (
        info["rate"] == SAMPLE_RATE
        and info["channels"] == CHANNELS
        and info["width"] == SAMPLE_WIDTH
    )


def iter_pcm16(
    path: Path | str, block_frames: int = SAMPLE_RATE * 10
) -> Iterator[np.ndarray]:
    """Yield the samples of a canonical WAV as int16 arrays of at most ``block_frames``."""
    with wave.open(str(path), "rb") as audio:
        while True:
            data = audio.readframes(block_frames)
            if not data:
                return
            yield np.frombuffer(data, dtype="<i2")


def read_window(path: Path | str, start_s: float, end_s: float) -> np.ndarray:
    """Samples of ``[start_s, end_s)`` from a canonical WAV as float32 in -1..1."""
    with wave.open(str(path), "rb") as audio:
        rate = audio.getframerate()
        total = audio.getnframes()
        first = min(total, max(0, int(round(start_s * rate))))
        last = min(total, max(first, int(round(end_s * rate))))
        audio.setpos(first)
        data = audio.readframes(last - first)
    return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0


def write_wav(path: Path | str, samples: np.ndarray, rate: int = SAMPLE_RATE) -> None:
    """Write int16 mono ``samples`` as a WAV file (used by tests and tools)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(np.asarray(samples, dtype="<i2").tobytes())


class WavWriter:
    """Append-only 16-bit PCM WAV writer that keeps its header valid while recording.
    The standard :mod:`wave` module only writes the sizes when the file is closed, so a crash
    or power cut mid-recording leaves an unreadable file. This writer patches the two size
    fields every few seconds; after a crash the file still plays up to the last patch, and
    :func:`repair_wav_header` can fix the rest.
    """

    HEADER_BYTES = 44

    def __init__(
        self,
        path: Path | str,
        rate: int = SAMPLE_RATE,
        channels: int = CHANNELS,
        patch_every_s: float = 2.0,
    ):
        self.path = Path(path)
        self.rate = rate
        self.channels = channels
        self._bytes = 0
        self._since_patch = 0
        self._patch_every = int(patch_every_s * rate * channels * SAMPLE_WIDTH)
        handle = open(self.path, "wb")  # noqa: SIM115 - closed in close()
        handle.write(self._header(0))
        handle.flush()
        self._file: BinaryIO | None = handle

    def _header(self, data_bytes: int) -> bytes:
        block_align = self.channels * SAMPLE_WIDTH
        return (
            b"RIFF"
            + struct.pack("<I", 36 + data_bytes)
            + b"WAVEfmt "
            + struct.pack(
                "<IHHIIHH",
                16,
                1,
                self.channels,
                self.rate,
                self.rate * block_align,
                block_align,
                16,
            )
            + b"data"
            + struct.pack("<I", data_bytes)
        )

    @property
    def frames(self) -> int:
        return self._bytes // (self.channels * SAMPLE_WIDTH)

    @property
    def seconds(self) -> float:
        return self.frames / self.rate if self.rate else 0.0

    def write(self, pcm: bytes) -> None:
        if self._file is None:
            raise ValueError("writer is closed")
        self._file.write(pcm)
        self._bytes += len(pcm)
        self._since_patch += len(pcm)
        if self._since_patch >= self._patch_every:
            self._patch()

    def _patch(self) -> None:
        if self._file is not None:
            self._patch_to(self._file)

    def _patch_to(self, handle) -> None:
        """Rewrite the header so that the file is a valid WAV of everything written so far."""
        position = handle.tell()
        handle.seek(0)
        handle.write(self._header(self._bytes))
        handle.seek(position)
        handle.flush()
        self._since_patch = 0

    def close(self) -> None:
        if self._file is None:
            return
        handle, self._file = self._file, None
        try:
            self._patch_to(handle)
        finally:
            handle.close()

    def __enter__(self) -> WavWriter:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def repair_wav_header(path: Path | str) -> float | None:
    """Fix the size fields of a canonical WAV cut short by a crash; returns its duration or ``None``.
    Only files that begin with the 44-byte header written by :class:`WavWriter` (or the
    standard library) are touched; anything else is left alone.
    """
    path = Path(path)
    try:
        size = path.stat().st_size
        with open(path, "r+b") as handle:
            header = handle.read(44)
            if (
                len(header) < 44
                or header[0:4] != b"RIFF"
                or header[8:16] != b"WAVEfmt "
                or header[36:40] != b"data"
            ):
                return None
            channels, rate = struct.unpack("<HI", header[22:24] + header[24:28])
            width_bits = struct.unpack("<H", header[34:36])[0]
            if width_bits != 16 or channels < 1 or rate < 1:
                return None
            block = channels * 2
            data_bytes = ((size - 44) // block) * block
            expected_riff = 36 + data_bytes
            if (
                struct.unpack("<I", header[4:8])[0] != expected_riff
                or struct.unpack("<I", header[40:44])[0] != data_bytes
            ):
                handle.seek(4)
                handle.write(struct.pack("<I", expected_riff))
                handle.seek(40)
                handle.write(struct.pack("<I", data_bytes))
            return data_bytes / block / rate
    except OSError:
        return None
