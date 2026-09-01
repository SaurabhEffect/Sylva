from pathlib import Path
import wave
import gc

from engine.analysis.filler_detector import detect_fillers, remove_fillers
from engine.analysis.stammer_detector import detect_stammers
from engine.audio.preprocess import preprocess_wav
from engine.audio.vad import speech_segments
from engine.rephrase.llm_runner import LocalRephraser
from engine.storage.db import Database


class Orchestrator:
    def __init__(self, config, database: Database, asr, rephraser=None):
        self.config = config
        self.database = database
        self.asr = asr
        self.rephraser = rephraser or LocalRephraser()

    def process(self, recording_id: str) -> dict:
        recording = self.database.get_recording(recording_id)
        if recording is None:
            raise KeyError(f"recording not found: {recording_id}")
        self.database.update_recording(recording_id, status="processing", error=None)
        try:
            raw_path = Path(recording["raw_audio_path"])
            processed_path = self.config.processed_audio_dir / raw_path.name
            metadata = preprocess_wav(raw_path, processed_path)
            self.database.update_recording(
                recording_id,
                processed_audio_path=str(processed_path),
                duration_seconds=metadata["duration_seconds"],
            )
            
            # Memory-saver: Delete raw audio after preprocessing if configured
            if self.config.memory_saver_mode and self.config.keep_raw_audio is False:
                try:
                    raw_path.unlink()
                except Exception as e:
                    import logging
                    logging.warning(f"Failed to delete raw audio: {e}")
            
            chunks = speech_segments(processed_path)
            result = self._transcribe(processed_path, chunks)
            raw_id = self.database.add_transcript(
                recording_id,
                result["text"],
                result["segments"],
                result["model"],
                result.get("language"),
                "raw",
            )
            fillers = detect_fillers(result["text"], result["segments"])
            stammers = detect_stammers(result["text"], result["segments"])
            self.database.add_annotations(raw_id, fillers, stammers)
            clean_text = remove_fillers(result["text"], fillers)
            self.database.add_transcript(
                recording_id,
                clean_text,
                result["segments"],
                result["model"],
                result.get("language"),
                "clean",
            )
            
            # Memory-saver: Conditionally rephrase based on available memory
            if self.config.rephrase_enabled:
                rephrased = self.rephraser.rephrase(clean_text)
                self.database.add_transcript(
                    recording_id,
                    rephrased,
                    result["segments"],
                    getattr(self.rephraser, "model_path", None) or "deterministic",
                    result.get("language"),
                    "rephrased",
                )
                
                # Memory-saver: Unload LLM model after rephrase to free 800MB
                if self.config.memory_saver_mode:
                    try:
                        if hasattr(self.rephraser, 'model'):
                            self.rephraser.model = None
                        gc.collect()
                    except Exception as e:
                        import logging
                        logging.warning(f"Failed to unload rephraser model: {e}")
            
            self.database.update_recording(recording_id, status="done")
            return result
        except Exception as error:
            self.database.update_recording(
                recording_id, status="failed", error=str(error)
            )
            raise

    def _transcribe(self, audio_path: Path, chunks: list[dict]) -> dict:
        if not chunks:
            if not hasattr(self.asr, "transcribe_chunk"):
                return self.asr.transcribe(audio_path, self.config.language)
            return {
                "text": "",
                "segments": [],
                "language": None,
                "model": getattr(self.asr, "model_path", None)
                or getattr(self.asr, "model_size", "unknown"),
            }
        if not hasattr(self.asr, "transcribe_chunk"):
            return self.asr.transcribe(audio_path, self.config.language)
        all_segments = []
        language = None
        for index, chunk in enumerate(chunks):
            chunk_path = audio_path.with_name(f".{audio_path.stem}.chunk-{index}.wav")
            _write_chunk(audio_path, chunk_path, chunk["start"], chunk["end"])
            try:
                result = self.asr.transcribe_chunk(chunk_path, self.config.language)
                language = language or result.get("language")
                all_segments.extend(
                    {
                        **segment,
                        "start": segment["start"] + chunk["start"],
                        "end": segment["end"] + chunk["start"],
                    }
                    for segment in result["segments"]
                )
            finally:
                chunk_path.unlink(missing_ok=True)
        return {
            "text": " ".join(segment["text"] for segment in all_segments),
            "segments": all_segments,
            "language": language,
            "model": getattr(self.asr, "model_path", None)
            or getattr(self.asr, "model_size", "unknown"),
        }


def _write_chunk(source: Path, destination: Path, start: float, end: float) -> None:
    with wave.open(str(source), "rb") as input_wav:
        rate = input_wav.getframerate()
        input_wav.setpos(min(input_wav.getnframes(), int(start * rate)))
        frames = input_wav.readframes(max(0, int((end - start) * rate)))
        with wave.open(str(destination), "wb") as output:
            output.setparams(input_wav.getparams())
            output.writeframes(frames)
