import queue
import threading
import uuid
import wave
from datetime import datetime, timezone
from pathlib import Path

class AudioCapture:
    def __init__(self, output_dir: Path, sample_rate: int = 16000, channels: int = 1):
        self.output_dir = Path(output_dir)
        self.sample_rate = sample_rate
        self.channels = channels
        self._stream = None
        self._chunks = queue.Queue()
        self._writer = None
        self._thread = None
        self.recording_id = None
        self.path = None

    @staticmethod
    def list_input_devices() -> list[dict]:
        try:
            import sounddevice as sd

            return [
                {
                    "index": i,
                    "name": device["name"],
                    "channels": device["max_input_channels"],
                }
                for i, device in enumerate(sd.query_devices())
                if device["max_input_channels"] > 0
            ]
        except ImportError:
            return []

    def start(self, device: int | None = None) -> dict:
        if self._stream is not None:
            raise RuntimeError("recording already active")
        try:
            import sounddevice as sd
        except ImportError as error:
            raise RuntimeError(
                "sounddevice is required for microphone recording"
            ) from error
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.recording_id = str(uuid.uuid4())
        self.path = self.output_dir / f"{self.recording_id}.wav"
        self._writer = wave.open(str(self.path), "wb")
        self._writer.setnchannels(self.channels)
        self._writer.setsampwidth(2)
        self._writer.setframerate(self.sample_rate)

        def callback(indata, frames, timing, status):
            if status:
                self._chunks.put(status)
            self._chunks.put(bytes(indata))

        self._stream = sd.RawInputStream(
            samplerate=self.sample_rate,
            channels=self.channels,
            dtype="int16",
            callback=callback,
            device=device,
        )
        self._stream.start()
        self._thread = threading.Thread(target=self._write_chunks, daemon=True)
        self._thread.start()
        return {
            "id": self.recording_id,
            "path": str(self.path),
            "started_at": datetime.now(timezone.utc).isoformat(),
        }

    def _write_chunks(self):
        while self._stream is not None or not self._chunks.empty():
            chunk = self._chunks.get()
            if isinstance(chunk, bytes):
                self._writer.writeframes(chunk)

    def stop(self) -> dict:
        if self._stream is None:
            raise RuntimeError("no recording active")
        self._stream.stop()
        self._stream.close()
        self._stream = None
        if self._thread:
            self._thread.join(timeout=2)
        self._writer.close()
        with wave.open(str(self.path), "rb") as audio:
            frames = audio.getnframes()
        return {
            "id": self.recording_id,
            "path": str(self.path),
            "duration_seconds": frames / self.sample_rate,
            "sample_rate": self.sample_rate,
        }

    def import_wav(self, source: Path) -> dict:
        source = Path(source)
        if source.suffix.lower() != ".wav":
            raise ValueError("Sylva currently imports WAV audio files")
        with wave.open(str(source), "rb") as audio:
            frames = audio.getnframes()
            rate = audio.getframerate()
            if audio.getsampwidth() != 2:
                raise ValueError("the WAV file must use 16-bit PCM audio")
            duration = frames / rate if rate else 0
        recording_id = str(uuid.uuid4())
        self.output_dir.mkdir(parents=True, exist_ok=True)
        destination = self.output_dir / f"{recording_id}.wav"
        destination.write_bytes(source.read_bytes())
        return {
            "id": recording_id,
            "path": str(destination),
            "duration_seconds": duration,
            "sample_rate": rate,
        }
