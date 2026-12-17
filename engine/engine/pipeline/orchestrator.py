"""Build raw, clean, and rephrased transcript tiers."""

from __future__ import annotations
import logging
import re
from collections.abc import Callable
from pathlib import Path
from engine.analysis.filler_detector import (
    clean_segments,
    detect_fillers,
    remove_fillers,
)
from engine.analysis.stammer_detector import detect_stammers
from engine.audio.preprocess import prepare_audio
from engine.audio.wavio import is_canonical, wav_info
from engine.errors import Cancelled, SylvaError, SylvaErrorCode, not_found
from engine.memory_saver import release_memory
from engine.models import ModelManager
from engine.pipeline.windowed import ChunkFileAdapter, transcribe_wav
from engine.rephrase.llm_runner import LocalRephraser
from engine.rephrase.polish import join_paragraphs, paragraphs
from engine.storage.db import Database
from engine.storage.files import resolve_audio_path

logger = logging.getLogger(__name__)
ProgressFn = Callable[[str, float, str], None]

STAGES = {
    "preparing": (0.00, 0.08),
    "analyzing": (0.08, 0.12),
    "transcribing": (0.12, 0.84),
    "cleaning": (0.84, 0.88),
    "rephrasing": (0.88, 0.97),
    "saving": (0.97, 1.00),
}


class _Reporter:
    def __init__(self, callback: ProgressFn | None):
        self.callback = callback
        self.last = 0.0

    def __call__(self, stage: str, fraction: float, message: str = "") -> None:
        if self.callback is None:
            return
        low, high = STAGES[stage]
        overall = low + (high - low) * max(0.0, min(1.0, fraction))
        self.last = max(self.last, overall)  # never goes backwards
        self.callback(stage, self.last, message)


def _safe_name(recording_id: str) -> str:
    return re.sub(r"[^\w.-]", "_", recording_id)[:120] or "recording"


def _message(error: BaseException) -> str:
    if isinstance(error, SylvaError):
        return error.message
    text = str(error) or type(error).__name__
    return text[:500]


class Orchestrator:
    def __init__(
        self,
        config,
        database: Database,
        asr,
        rephraser=None,
        models: ModelManager | None = None,
    ):
        self.config = config
        self.database = database
        self.asr = asr
        self.models = models or ModelManager(config.models_dir)
        if rephraser is None:
            path = (
                self.models.llm_path(config.rephrase_model)
                if config.rephrase_model
                else None
            )
            rephraser = LocalRephraser(
                model_path=path, n_threads=config.effective_cpu_threads
            )
        self.rephraser = rephraser

    def process(
        self,
        recording_id: str,
        *,
        progress: ProgressFn | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> dict:
        """Process a recording; returns the transcription result (``text``, ``language``, ``segments``, ...)."""
        recording = self.database.get_recording(recording_id)
        if recording is None:
            raise not_found(
                f"Recording not found: {recording_id}", recording=recording_id
            )
        report = _Reporter(progress)
        self.database.update_recording(recording_id, status="processing", error=None)
        try:
            return self._run(recording, report, cancelled)
        except Cancelled:
            has_text = bool(self.database.get_transcripts(recording_id))
            self.database.update_recording(
                recording_id, status="done" if has_text else "recorded", error=None
            )
            raise
        except Exception as error:
            self.database.update_recording(
                recording_id, status="failed", error=_message(error)
            )
            raise
        finally:
            self._release()

    def _run(self, recording: dict, report: _Reporter, cancelled) -> dict:
        config = self.config
        recording_id = recording["id"]
        warnings: list[str] = []
        report("preparing", 0.0, "Preparing audio")
        raw, processed = self._prepare(recording, report, cancelled)
        info = wav_info(processed)
        duration = (
            info["duration_seconds"]
            if info
            else float(recording.get("duration_seconds") or 0.0)
        )
        result = self._transcribe(processed, report, cancelled)
        text = result.get("text", "") or ""
        segments = list(result.get("segments") or [])
        language = result.get("language")
        if not text and segments:
            text = " ".join(item["text"] for item in segments)
        if result.get("silent"):
            warnings.append("No speech was detected in this recording.")

        report("cleaning", 0.0, "Finding fillers and stammers")
        use_segments = segments or None
        fillers = detect_fillers(text, use_segments) if config.filler_detection else []
        stammers = (
            detect_stammers(text, use_segments) if config.stammer_detection else []
        )
        if segments:
            clean_segs = clean_segments(segments, fillers)
            clean_text = " ".join(item["text"] for item in clean_segs)
        else:
            clean_segs = []
            clean_text = remove_fillers(text, fillers)
        report("cleaning", 1.0, "Cleaned")
        rephrased_segments: list[dict] | None = None
        rephrased_text = ""
        rephrase_model = "polish"
        if config.rephrase_enabled:
            rephrased_segments, rephrased_text, rephrase_model = self._rephrase(
                clean_segs, clean_text, duration, language, report, cancelled, warnings
            )

        report("saving", 0.0, "Saving")
        model = result.get("model") or "unknown"
        with self.database.transaction():
            self.database.clear_transcripts(recording_id)
            raw_id = self.database.add_transcript(
                recording_id, text, segments, model, language, "raw"
            )
            self.database.add_annotations(raw_id, fillers, stammers)
            self.database.add_transcript(
                recording_id, clean_text, clean_segs, model, language, "clean"
            )
            if rephrased_segments is not None:
                self.database.add_transcript(
                    recording_id,
                    rephrased_text,
                    rephrased_segments,
                    rephrase_model,
                    language,
                    "rephrased",
                )
            self.database.update_recording(
                recording_id,
                status="done",
                error=None,
                language=language,
                duration_seconds=duration,
                processed_audio_path=str(processed),
            )
        self._apply_retention(recording_id, raw, processed)
        report("saving", 1.0, "Done")
        return {
            **result,
            "text": text,
            "segments": segments,
            "language": language,
            "duration_seconds": duration,
            "warnings": warnings,
        }

    def _prepare(
        self, recording: dict, report: _Reporter, cancelled
    ) -> tuple[Path | None, Path]:
        """Return ``(raw, processed)``; ``processed`` is always a canonical WAV."""
        config = self.config
        raw = resolve_audio_path(recording.get("raw_audio_path"), config.data_root)
        saved = resolve_audio_path(
            recording.get("processed_audio_path"), config.data_root
        )
        saved_ok = saved is not None and is_canonical(saved)
        if raw is None and not saved_ok:
            raise SylvaError(
                SylvaErrorCode.NOT_FOUND,
                "The audio file for this recording is missing, so it cannot be processed again.",
                {"recording": recording["id"], "path": recording.get("raw_audio_path")},
            )
        if raw is not None and is_canonical(raw):
            report("preparing", 1.0, "Audio ready")
            return raw, raw  # already the format Whisper wants: no duplicate copy
        if raw is None:
            assert (
                saved is not None
            )  # guaranteed by the check above: no raw file means a usable converted copy
            report("preparing", 1.0, "Audio ready")
            return (
                None,
                saved,
            )  # the original was deleted; the converted copy is all there is
        target = config.processed_audio_dir / f"{_safe_name(recording['id'])}.wav"
        if (
            target.is_file()
            and is_canonical(target)
            and target.stat().st_mtime >= raw.stat().st_mtime
        ):
            report("preparing", 1.0, "Audio ready")
            return raw, target
        prepare_audio(
            raw,
            target,
            progress=lambda fraction: report("preparing", fraction, "Converting audio"),
            cancelled=cancelled,
        )
        return raw, target

    def _transcribe(self, processed: Path, report: _Reporter, cancelled) -> dict:
        config = self.config
        asr = self.asr
        language = config.language or None
        if hasattr(asr, "transcribe_array") or hasattr(asr, "transcribe_chunk"):
            engine = (
                asr
                if hasattr(asr, "transcribe_array")
                else ChunkFileAdapter(asr, config.tmp_dir)
            )
            report("analyzing", 0.0, "Looking for speech")
            from engine.audio.vad import detect_speech

            speech = detect_speech(
                processed,
                progress=lambda fraction: report(
                    "analyzing", fraction, "Looking for speech"
                ),
                cancelled=cancelled,
            )
            if cancelled is not None and cancelled():
                raise Cancelled()
            report(
                "analyzing",
                1.0,
                "Speech found" if speech["regions"] else "No speech found",
            )
            return transcribe_wav(
                engine,
                processed,
                language=language,
                initial_prompt=config.initial_prompt or None,
                window_seconds=config.window_seconds,
                speech=speech,
                progress=lambda fraction, message: report(
                    "transcribing", fraction, message
                ),
                cancelled=cancelled,
                trim_memory=config.memory_saver_mode,
            )
        report("analyzing", 1.0, "")
        report("transcribing", 0.0, "Transcribing")
        result = asr.transcribe(processed, language)
        report("transcribing", 1.0, "Transcribed")
        return result

    def _rephrase(
        self, clean_segs, clean_text, duration, language, report, cancelled, warnings
    ):
        rephraser = self.rephraser
        source = clean_segs or (
            [{"start": 0.0, "end": duration, "text": clean_text}]
            if clean_text.strip()
            else []
        )
        uses_model = bool(getattr(rephraser, "model_path", None))
        if uses_model:
            unload = getattr(self.asr, "unload", None)
            if callable(unload):
                try:
                    unload(blocking=True)
                except TypeError:
                    unload()
        report("rephrasing", 0.0, "Rephrasing")
        try:
            if hasattr(rephraser, "rephrase_segments"):
                segments = rephraser.rephrase_segments(
                    source,
                    language,
                    cancelled=cancelled,
                    progress=lambda fraction, message: report(
                        "rephrasing", fraction, message
                    ),
                )
                warnings.extend(getattr(rephraser, "last_warnings", []) or [])
                text = join_paragraphs(segments)
            else:
                text = rephraser.rephrase(clean_text)
                segments = []
        except Cancelled:
            raise
        except Exception as error:
            logger.warning("Rephrasing failed, using rule-based polish: %s", error)
            warnings.append(
                f"Rephrasing with the language model failed ({_message(error)}); rule-based polish was used instead."
            )
            segments = paragraphs(source)
            text = join_paragraphs(segments)
            uses_model = False
        report("rephrasing", 1.0, "Rephrased")
        if uses_model:
            label = (
                getattr(rephraser, "model_label", None)
                or Path(str(rephraser.model_path)).name
            )
        else:
            label = "polish"
        return segments, text, label

    def _apply_retention(
        self, recording_id: str, raw: Path | None, processed: Path
    ) -> None:
        """Delete the audio the user chose not to keep (never the only copy)."""
        config = self.config
        if raw is None or raw.resolve() == processed.resolve():
            return  # one file serves as both original and processed audio: always kept
        try:
            if not config.keep_raw_audio and raw.is_file():
                raw.unlink()
                logger.info(
                    "Deleted original audio of %s (keep_raw_audio is off)", recording_id
                )
            if (
                not config.keep_processed_audio
                and processed.is_file()
                and raw.is_file()
            ):
                processed.unlink()
                self.database.update_recording(recording_id, processed_audio_path=None)
                logger.info(
                    "Deleted converted audio of %s (keep_processed_audio is off)",
                    recording_id,
                )
        except OSError as error:
            logger.warning("Could not delete audio of %s: %s", recording_id, error)

    def _release(self) -> None:
        """Free model memory after a job when the settings ask for it."""
        config = self.config
        if not config.unload_after_job:
            return
        unload = getattr(self.asr, "unload", None)
        if callable(unload):
            try:
                unload(blocking=True)
            except TypeError:
                unload()
        rephrase_unload = getattr(self.rephraser, "unload", None)
        if callable(rephrase_unload):
            rephrase_unload()
        release_memory()
