"""Microphone recording and audio-file import."""

from __future__ import annotations
import logging
import math
import queue
import shutil
import threading
import time
import uuid
import wave
from datetime import UTC, datetime
from pathlib import Path
import numpy as np

from engine.audio.preprocess import SUPPORTED_EXTENSIONS, probe_audio
from engine.audio.wavio import SAMPLE_RATE, WavWriter, repair_wav_header, wav_info
from engine.errors import (
    SylvaError,
    SylvaErrorCode,
    free_space_mb,
    translate_exception,
)

logger = logging.getLogger(__name__)
MIN_FREE_MB = 100
QUEUE_BLOCKS = 600


class AudioCapture:
    def __init__(
        self, output_dir: Path | str, sample_rate: int = SAMPLE_RATE, channels: int = 1
    ):
        self.output_dir = Path(output_dir)
        self.sample_rate = sample_rate
        self.channels = channels
        self._lock = threading.RLock()
        self._stream = None
        self._writer: WavWriter | None = None
        self._queue: queue.Queue[bytes | None] = queue.Queue(maxsize=QUEUE_BLOCKS)
        self._thread: threading.Thread | None = None
        self._level = 0.0
        self._peak = 0.0
        self._dropped = 0
        self._error: SylvaError | None = None
        self._started_at: str | None = None
        self._device_name: str | None = None
        self._actual_rate = sample_rate
        self.recording_id: str | None = None
        self.path: Path | None = None

    @staticmethod
    def list_input_devices() -> list[dict]:
        try:
            import sounddevice as sd

            devices = sd.query_devices()
            try:
                default_index = sd.default.device[0]
            except Exception:
                default_index = None
            return [
                {
                    "index": index,
                    "name": device["name"],
                    "channels": device["max_input_channels"],
                    "default": index == default_index,
                }
                for index, device in enumerate(devices)
                if device["max_input_channels"] > 0
            ]
        except Exception as error:
            logger.info("No input devices: %s", error)
            return []

    @staticmethod
    def resolve_device(preference) -> int | None:
        """Map ``None``/index/name-fragment to a PortAudio device index (``None`` = system default)."""
        if preference in (None, ""):
            return None
        devices = AudioCapture.list_input_devices()
        text = str(preference).strip()
        if text.lstrip("-").isdigit():
            index = int(text)
            if any(device["index"] == index for device in devices):
                return index
            raise SylvaError(
                SylvaErrorCode.INVALID_ARGUMENT,
                f"No microphone with index {index}.",
                {"field": "device"},
            )
        lowered = text.lower()
        for device in devices:
            if lowered in device["name"].lower():
                return device["index"]
        raise SylvaError(
            SylvaErrorCode.INVALID_ARGUMENT,
            f"No microphone matches '{text}'.",
            {"field": "device"},
        )

    @property
    def active(self) -> bool:
        return self._stream is not None

    def start(self, device: int | None = None, recording_id: str | None = None) -> dict:
        with self._lock:
            if self._stream is not None:
                raise SylvaError(
                    SylvaErrorCode.BUSY, "A recording is already in progress."
                )
            try:
                import sounddevice as sd
            except (ImportError, OSError) as error:
                raise SylvaError(
                    SylvaErrorCode.MICROPHONE_NOT_AVAILABLE,
                    "Recording needs the 'sounddevice' package and PortAudio "
                    "(on Linux: sudo apt install libportaudio2). You can still import audio files.",
                    {
                        "missing": "sounddevice",
                        "install": 'pip install -e "engine[audio]"',
                    },
                    error,
                ) from error
            self.output_dir.mkdir(parents=True, exist_ok=True)
            free = free_space_mb(self.output_dir)
            if 0 <= free < MIN_FREE_MB * 2:
                raise SylvaError(
                    SylvaErrorCode.DISK_FULL,
                    f"Only {free} MB of disk space is free - not enough to record.",
                    {"free_space_mb": free},
                )
            self.recording_id = recording_id or str(uuid.uuid4())
            self.path = self.output_dir / f"{self.recording_id}.wav"
            self._queue = queue.Queue(maxsize=QUEUE_BLOCKS)
            self._level = self._peak = 0.0
            self._dropped = 0
            self._error = None

            def callback(indata, frames, time_info, status):
                data = bytes(indata)
                try:
                    self._queue.put_nowait(data)
                except queue.Full:
                    self._dropped += 1
                samples = np.frombuffer(data, dtype="<i2")
                if samples.size:
                    peak = float(np.abs(samples.astype(np.int32)).max()) / 32768.0
                    self._peak = max(peak, self._peak * 0.8)  # fast attack, quick decay
                    self._level = self._peak

            stream, rate, name = self._open_stream(sd, device, callback)
            self._stream = stream
            self._actual_rate = rate
            self._device_name = name
            try:
                self._writer = WavWriter(self.path, rate=rate, channels=1)
            except OSError as error:
                self._abort_stream()
                raise translate_exception(
                    error, default=SylvaErrorCode.RECORDING_FAILED, path=self.output_dir
                ) from error
            self._thread = threading.Thread(
                target=self._write_loop, name="audio-writer", daemon=True
            )
            self._thread.start()
            self._started_at = datetime.now(UTC).isoformat()
            return {
                "id": self.recording_id,
                "path": str(self.path),
                "started_at": self._started_at,
                "sample_rate": rate,
                "device": name,
            }

    def _open_stream(self, sd, device, callback):
        attempts: list[int] = [self.sample_rate]
        name = None
        try:
            info = sd.query_devices(device, "input")
            name = info.get("name")
            native = int(info.get("default_samplerate") or 0)
            if native and native not in attempts:
                attempts.append(native)
        except Exception:  # noqa: BLE001 - invalid device index etc. is reported below
            pass
        last: BaseException | None = None
        for rate in attempts:
            try:
                stream = sd.RawInputStream(
                    samplerate=rate,
                    channels=1,
                    dtype="int16",
                    blocksize=max(256, rate // 10),
                    device=device,
                    callback=callback,
                )
                stream.start()
                return stream, rate, name
            except Exception as error:
                last = error
                logger.warning(
                    "Could not open the microphone at %d Hz: %s", rate, error
                )
        raise SylvaError(
            SylvaErrorCode.MICROPHONE_NOT_AVAILABLE,
            f"The microphone could not be opened ({last}). Check that it is connected and that "
            "this app is allowed to use it in your system's privacy settings.",
            {"device": device},
            last,
        )

    def _write_loop(self) -> None:
        writer = self._writer
        last_check = time.monotonic()
        while True:
            block = self._queue.get()
            if block is None:
                return
            if self._error is not None or writer is None:
                continue
            try:
                writer.write(block)
                now = time.monotonic()
                if now - last_check > 5:
                    last_check = now
                    free = free_space_mb(self.output_dir)
                    if 0 <= free < MIN_FREE_MB:
                        self._error = SylvaError(
                            SylvaErrorCode.DISK_FULL,
                            "The disk is almost full, so recording was stopped to protect your audio.",
                            {"free_space_mb": free},
                        )
            except OSError as error:
                self._error = translate_exception(
                    error, default=SylvaErrorCode.RECORDING_FAILED, path=self.output_dir
                )
                logger.error("Recording write failed: %s", error)

    def _abort_stream(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            except Exception:  # noqa: BLE001
                pass
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass

    def _finish_writer(self) -> None:
        self._abort_stream()
        self._queue.put(None)
        if self._thread is not None:
            self._thread.join(timeout=15)
            self._thread = None
        if self._writer is not None:
            try:
                self._writer.close()
            except OSError as error:
                logger.error("Closing the recording failed: %s", error)

    def status(self) -> dict:
        with self._lock:
            if self._stream is None or self._writer is None:
                return {"active": False}
            status = {
                "active": True,
                "id": self.recording_id,
                "elapsed_seconds": round(self._writer.seconds, 2),
                "level": round(self._level, 3),
                "bytes": self._writer.frames * 2,
                "device": self._device_name,
            }
            if self._error is not None:
                status["error"] = {
                    "error_code": self._error.code.value,
                    "error": self._error.message,
                }
            if self._dropped:
                status["dropped_blocks"] = self._dropped
            return status

    def stop(self) -> dict:
        with self._lock:
            if self._stream is None:
                raise SylvaError(
                    SylvaErrorCode.NOT_FOUND, "No recording is in progress."
                )
            self._finish_writer()
            path = self.path
            recording_id = self.recording_id
            info = wav_info(path) if path else None
            frames = info["frames"] if info else 0
            if frames == 0:
                if path:
                    path.unlink(missing_ok=True)
                self._writer = None
                raise SylvaError(
                    SylvaErrorCode.RECORDING_FAILED,
                    "No audio was captured. Check that the right microphone is selected and not muted.",
                    {"error": self._error.message if self._error else None},
                )
            result = {
                "id": recording_id,
                "path": str(path),
                "duration_seconds": frames / self._actual_rate,
                "sample_rate": self._actual_rate,
                "channels": 1,
                "started_at": self._started_at,
                "device": self._device_name,
            }
            if self._error is not None:
                result["warning"] = self._error.message
            if self._dropped:
                result["warning"] = (
                    result.get("warning", "") + " "
                ).lstrip() + "The computer was too busy to keep up, so some audio is missing."
            self._writer = None
            return result

    def cancel(self) -> bool:
        """Stop and delete the recording in progress; ``False`` if none was running."""
        with self._lock:
            if self._stream is None:
                return False
            self._finish_writer()
            if self.path:
                self.path.unlink(missing_ok=True)
            self._writer = None
            return True

    def import_audio(
        self, source: Path | str, *, move: bool = False, recording_id: str | None = None
    ) -> dict:
        """Store ``source`` (any supported format) as the raw audio of a new recording.
        The file is kept exactly as it is. ``move=True`` renames it into place (used for
        uploads in the temporary folder) instead of copying.
        """
        source = Path(source)
        if not source.is_file():
            raise SylvaError(
                SylvaErrorCode.NOT_FOUND,
                f"File not found: {source}",
                {"path": str(source)},
            )
        extension = source.suffix.lower()
        if extension not in SUPPORTED_EXTENSIONS:
            raise SylvaError(
                SylvaErrorCode.AUDIO_FORMAT_INVALID,
                f"'{extension or 'this file type'}' is not a supported audio format.",
                {"supported": list(SUPPORTED_EXTENSIONS)},
            )
        info = probe_audio(source)
        size_mb = source.stat().st_size // (1024 * 1024)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        free = free_space_mb(self.output_dir)
        if not move and 0 <= free < size_mb + 100:
            raise SylvaError(
                SylvaErrorCode.DISK_FULL,
                f"Not enough free disk space to import this file ({size_mb + 100} MB needed, {free} MB free).",
                {"needed_mb": size_mb + 100, "free_space_mb": free},
            )
        recording_id = recording_id or str(uuid.uuid4())
        destination = self.output_dir / f"{recording_id}{extension}"
        try:
            if move:
                shutil.move(str(source), destination)
            else:
                shutil.copyfile(source, destination)
        except OSError as error:
            destination.unlink(missing_ok=True)
            raise translate_exception(
                error, default=SylvaErrorCode.STORAGE_FAILED, path=self.output_dir
            ) from error
        return {
            "id": recording_id,
            "path": str(destination),
            "duration_seconds": info.get("duration_seconds") or 0.0,
            "sample_rate": info.get("sample_rate"),
            "channels": info.get("channels"),
            "format": info.get("format"),
        }

    def import_wav(self, source: Path) -> dict:
        """Copy a WAV file in (kept for existing callers; see :meth:`import_audio`)."""
        source = Path(source)
        if source.suffix.lower() != ".wav":
            raise SylvaError(
                SylvaErrorCode.AUDIO_FORMAT_INVALID,
                "import_wav only accepts .wav files; use import_audio for other formats.",
            )
        try:
            with wave.open(str(source), "rb") as audio:
                if audio.getsampwidth() != 2:
                    raise SylvaError(
                        SylvaErrorCode.AUDIO_FORMAT_INVALID,
                        "The WAV file must use 16-bit PCM audio.",
                    )
        except (wave.Error, EOFError) as error:
            raise SylvaError(
                SylvaErrorCode.AUDIO_FORMAT_INVALID, f"Not a valid WAV file ({error})."
            ) from error
        return self.import_audio(source)


def recover_orphans(raw_dir: Path | str, known_ids: set[str]) -> list[dict]:
    """Find WAV files in ``raw_dir`` that have no database row (an interrupted recording).
    Their headers are repaired; ``[{"id","path","duration_seconds"}]`` is returned for every
    file worth keeping (at least one second long). Shorter or unreadable files are left alone.
    """
    found: list[dict] = []
    raw_dir = Path(raw_dir)
    if not raw_dir.is_dir():
        return found
    for path in sorted(raw_dir.glob("*.wav")):
        if path.stem in known_ids:
            continue
        try:
            uuid.UUID(path.stem)  # only files this app named
        except ValueError:
            continue
        duration = repair_wav_header(path)
        if duration is None:
            info = wav_info(path)
            duration = info["duration_seconds"] if info else None
        if duration is None or duration < 1.0 or math.isnan(duration):
            continue
        found.append({"id": path.stem, "path": str(path), "duration_seconds": duration})
    return found
