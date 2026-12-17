"""Speech recognition with faster-whisper and low-memory settings."""

from __future__ import annotations
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np
from engine.errors import (
    Cancelled,
    NotAvailableError,
    SylvaError,
    SylvaErrorCode,
    translate_exception,
)
from engine.memory_saver import (
    choose_model,
    get_memory_info,
    model_ram_mb,
    release_memory,
)
from engine.models import ASR_MODELS, ModelManager

logger = logging.getLogger(__name__)
NO_SPEECH_DROP = 0.8
LOW_LOGPROB = -1.0


class ASREngine:
    def __init__(
        self,
        model_size: str = "small",
        model_path: str | None = None,
        device: str = "cpu",
        compute_type: str = "int8",
        *,
        models: ModelManager | None = None,
        cpu_threads: int = 0,
        beam_size: int = 5,
        ram_guard: bool = False,
    ):
        self.model_size = model_size
        self.model_path = model_path or None
        self.device = device
        self.compute_type = compute_type
        self.cpu_threads = cpu_threads
        self.beam_size = beam_size
        self.ram_guard = ram_guard
        self.models = models or ModelManager(None)
        self._model = None
        self._loaded_key: tuple | None = None
        self._loaded_name: str | None = None
        self._last_used = time.monotonic()
        self._lock = threading.RLock()

    def configure(self, config, models: ModelManager | None = None) -> None:
        """Adopt the transcription settings of ``config``; a changed model is unloaded lazily."""
        with self._lock:
            if models is not None:
                self.models = models
            self.model_size = config.model_size
            self.model_path = config.model_path or None
            self.device = config.device
            self.compute_type = config.compute_type
            self.cpu_threads = config.effective_cpu_threads
            self.beam_size = config.effective_beam_size
            self.ram_guard = config.ram_guard

    def resolve_model(self) -> tuple[str, str]:
        """``(name, local_path)`` of the model to load; raises ``MODEL_MISSING`` if not on disk."""
        if self.model_path:
            folder = Path(self.model_path).expanduser()
            if not folder.is_dir():
                raise SylvaError(
                    SylvaErrorCode.MODEL_MISSING,
                    f"The model folder '{self.model_path}' does not exist. "
                    "Pick a model from the list or point 'model_path' at a converted CTranslate2 folder.",
                    {"model": self.model_path},
                )
            return folder.name, str(folder)
        name = self.model_size
        if self.ram_guard:
            installed = self.models.installed_asr_names()
            choice = choose_model(
                name, get_memory_info().get("available_mb"), installed
            )
            if choice.reason:
                logger.warning("RAM guard: %s", choice.reason)
            name = choice.name
        path = self.models.asr_path(name)
        if path is None:
            info = ASR_MODELS.get(name, {})
            raise SylvaError(
                SylvaErrorCode.MODEL_MISSING,
                f"The '{name}' speech model is not downloaded yet"
                + (f" (about {info['size_mb']} MB)" if info.get("size_mb") else "")
                + ". Download it in Settings → Models, then try again.",
                {"model": name, "size_mb": info.get("size_mb")},
            )
        return name, path

    @property
    def model_label(self) -> str:
        """Value stored as ``model_used`` in the database."""
        name = self._loaded_name or (
            Path(self.model_path).name if self.model_path else self.model_size
        )
        return f"faster-whisper:{name}"

    @property
    def loaded(self) -> bool:
        return self._model is not None

    @property
    def idle_seconds(self) -> float:
        return time.monotonic() - self._last_used

    def _load(self):
        with self._lock:
            request = (
                self.model_path,
                self.model_size,
                self.device,
                self.compute_type,
                self.cpu_threads,
            )
            if self._model is not None and request == self._loaded_key:
                # Keep the selected model; loading it lowers available RAM.
                return self._model
            try:
                from faster_whisper import WhisperModel
            except ImportError as error:
                raise NotAvailableError(
                    "faster-whisper is not installed, so transcription is unavailable. "
                    'Install it with: pip install -e "engine[asr]"',
                    {
                        "missing": "faster-whisper",
                        "install": 'pip install -e "engine[asr]"',
                    },
                    error,
                ) from error
            name, path = self.resolve_model()
            if self._model is not None:
                self._drop()
            attempts = [self.compute_type]
            if self.compute_type != "int8":
                attempts.append("int8")
            if self.device == "cpu" and "float32" not in attempts:
                attempts.append("float32")
            last: BaseException | None = None
            for compute_type in attempts:
                try:
                    logger.info(
                        "Loading Whisper '%s' (%s, %s, threads=%s)",
                        name,
                        self.device,
                        compute_type,
                        self.cpu_threads or "auto",
                    )
                    started = time.monotonic()
                    model = WhisperModel(
                        path,
                        device=self.device,
                        compute_type=compute_type,
                        cpu_threads=self.cpu_threads,
                        num_workers=1,
                        local_files_only=True,
                    )
                    logger.info(
                        "Whisper '%s' loaded in %.1f s",
                        name,
                        time.monotonic() - started,
                    )
                    self._model, self._loaded_key, self._loaded_name = (
                        model,
                        request,
                        name,
                    )
                    self._last_used = time.monotonic()
                    return model
                except (
                    ValueError
                ) as error:  # unsupported compute type on this device: try the next
                    last = error
                    logger.warning(
                        "compute_type '%s' not usable: %s", compute_type, error
                    )
                except Exception as error:  # noqa: BLE001
                    raise self._translate_load_error(error, name) from error
            raise self._translate_load_error(
                last or RuntimeError("unknown"), name
            ) from last

    @staticmethod
    def _translate_load_error(error: BaseException, name: str) -> SylvaError:
        text = str(error).lower()
        if (
            isinstance(error, MemoryError)
            or "bad_alloc" in text
            or "out of memory" in text
            or "cannot allocate" in text
        ):
            return SylvaError(
                SylvaErrorCode.OUT_OF_MEMORY,
                f"Not enough memory to load the '{name}' model. Close other programs, turn on Memory saver "
                "or choose a smaller model in Settings.",
                {
                    "model": name,
                    "recommendation": "use_smaller_model",
                    "ram_mb_estimate": model_ram_mb(name),
                },
                error,
            )
        return SylvaError(
            SylvaErrorCode.ASR_FAILED,
            f"The speech model '{name}' could not be loaded ({error}). If the download was interrupted, "
            "delete the model in Settings and download it again.",
            {"model": name},
            error,
        )

    def _drop(self) -> None:
        self._model = None
        self._loaded_key = None
        self._loaded_name = None

    def unload(self, blocking: bool = False) -> bool:
        """Free the model's memory. Returns ``False`` if a transcription is running (unless ``blocking``)."""
        if not self._lock.acquire(blocking=blocking):
            return False
        try:
            was_loaded = self._model is not None
            self._drop()
        finally:
            self._lock.release()
        if was_loaded:
            release_memory()
            logger.info("Whisper model unloaded")
        return True

    def unload_if_idle(self, seconds: float) -> bool:
        if self._model is not None and self.idle_seconds >= seconds:
            return self.unload(blocking=False)
        return False

    def transcribe_array(
        self,
        audio: np.ndarray,
        language: str | None = None,
        initial_prompt: str | None = None,
        *,
        offset: float = 0.0,
        cancelled: Callable[[], bool] | None = None,
    ) -> dict:
        with self._lock:
            model = self._load()
            try:
                segments, info = model.transcribe(
                    audio,
                    language=language or None,
                    task="transcribe",
                    beam_size=max(1, self.beam_size),
                    best_of=1 if self.beam_size <= 1 else 5,
                    condition_on_previous_text=False,
                    initial_prompt=initial_prompt or None,
                    word_timestamps=False,
                    vad_filter=True,
                    vad_parameters={
                        "min_silence_duration_ms": 700,
                        "speech_pad_ms": 200,
                    },
                )
                result = []
                for segment in segments:  # lazy generator: decoding happens here
                    if cancelled is not None and cancelled():
                        raise Cancelled()
                    text = (segment.text or "").strip()
                    if not text:
                        continue
                    no_speech = getattr(segment, "no_speech_prob", 0.0) or 0.0
                    logprob = getattr(segment, "avg_logprob", 0.0) or 0.0
                    if no_speech > NO_SPEECH_DROP and logprob < LOW_LOGPROB:
                        continue
                    result.append(
                        {
                            "start": float(segment.start) + offset,
                            "end": float(segment.end) + offset,
                            "text": text,
                            "confidence": logprob,
                        }
                    )
            except Cancelled:
                raise
            except SylvaError:
                raise
            except Exception as error:  # noqa: BLE001
                raise translate_exception(
                    error, default=SylvaErrorCode.ASR_FAILED, context="transcription"
                ) from error
            finally:
                self._last_used = time.monotonic()
        return {
            "segments": result,
            "language": getattr(info, "language", None),
            "language_probability": getattr(info, "language_probability", None),
            "duration": getattr(info, "duration", None),
        }

    def transcribe(
        self,
        audio_path: Path | str,
        language: str | None = None,
        *,
        initial_prompt: str | None = None,
        window_seconds: int = 240,
        progress: Callable[[float, str], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> dict:
        import tempfile
        from engine.audio.preprocess import prepare_audio
        from engine.audio.wavio import is_canonical
        from engine.pipeline.windowed import transcribe_wav

        path = Path(audio_path)
        try:
            import faster_whisper
        except ImportError as error:
            raise NotAvailableError(
                "faster-whisper is not installed, so transcription is unavailable. "
                'Install it with: pip install -e "engine[asr]"',
                {
                    "missing": "faster-whisper",
                    "install": 'pip install -e "engine[asr]"',
                },
                error,
            ) from error
        if not path.is_file():
            raise SylvaError(
                SylvaErrorCode.NOT_FOUND,
                f"Audio file not found: {path}",
                {"path": str(path)},
            )
        self.resolve_model()
        if is_canonical(path):
            return transcribe_wav(
                self,
                path,
                language=language,
                initial_prompt=initial_prompt,
                window_seconds=window_seconds,
                progress=progress,
                cancelled=cancelled,
            )
        with tempfile.TemporaryDirectory(prefix="sylva-") as folder:
            converted = Path(folder) / "audio.wav"
            prepare_audio(path, converted, cancelled=cancelled)
            return transcribe_wav(
                self,
                converted,
                language=language,
                initial_prompt=initial_prompt,
                window_seconds=window_seconds,
                progress=progress,
                cancelled=cancelled,
            )

    def transcribe_chunk(
        self, audio_path: Path | str, language: str | None = None
    ) -> dict:
        from engine.audio.wavio import read_window

        samples = read_window(audio_path, 0.0, 1e9)
        result = self.transcribe_array(samples, language)
        return {
            "text": " ".join(item["text"] for item in result["segments"]),
            "segments": result["segments"],
            "language": result["language"],
            "model": self.model_label,
        }
