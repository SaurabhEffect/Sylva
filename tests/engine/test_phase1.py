import wave
from pathlib import Path

from engine.asr.engine import ASREngine
from engine.config import Config
from engine.pipeline.orchestrator import Orchestrator
from engine.storage.db import Database
from engine.analysis.filler_detector import detect_fillers, remove_fillers
from engine.analysis.stammer_detector import detect_stammers
from engine.audio.vad import speech_segments
from engine.audio.capture import AudioCapture


class FakeASR:
    def transcribe(self, path, language=None):
        assert path.exists()
        return {
            "text": "hello from Sylva",
            "segments": [
                {"start": 0, "end": 1, "text": "hello from Sylva", "confidence": 0.9}
            ],
            "language": "en",
            "model": "fake",
        }


def make_wav(path: Path, seconds: float = 1):
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b"\0\0" * int(16000 * seconds))


def test_import_wav_copies_audio_and_reads_duration(tmp_path):
    source = tmp_path / "earlier.wav"
    make_wav(source, 2)
    destination = tmp_path / "raw"
    result = AudioCapture(destination).import_wav(source)
    assert result["duration_seconds"] == 2
    assert Path(result["path"]).exists()
    assert Path(result["path"]).read_bytes() == source.read_bytes()


def test_phase1_pipeline_persists_processed_audio_and_transcript(tmp_path):
    config = Config(tmp_path / "data")
    config.ensure_directories()
    raw_path = config.raw_audio_dir / "fixture.wav"
    make_wav(raw_path)
    database = Database(config.database_path)
    database.add_recording(
        {
            "id": "fixture",
            "duration_seconds": 1,
            "raw_audio_path": str(raw_path),
            "sample_rate": 16000,
        }
    )

    result = Orchestrator(config, database, FakeASR()).process("fixture")

    recording = database.get_recording("fixture")
    transcript = database.connection.execute(
        "SELECT text FROM transcripts WHERE recording_id = 'fixture'"
    ).fetchone()
    assert result["text"] == "hello from Sylva"
    assert recording["status"] == "done"
    assert Path(recording["processed_audio_path"]).exists()
    assert transcript[0] == "hello from Sylva"
    database.close()


def test_asr_requires_optional_dependency(tmp_path):
    engine = ASREngine()
    if __import__("importlib.util").util.find_spec("faster_whisper") is None:
        try:
            engine.transcribe(tmp_path / "missing.wav")
        except RuntimeError as error:
            assert "faster-whisper" in str(error)
        else:
            raise AssertionError("missing faster-whisper should be reported")


def test_phase2_creates_all_tiers_and_annotations(tmp_path):
    config = Config(tmp_path / "data")
    config.ensure_directories()
    raw_path = config.raw_audio_dir / "phase2.wav"
    make_wav(raw_path)
    database = Database(config.database_path)
    database.add_recording(
        {
            "id": "phase2",
            "duration_seconds": 1,
            "raw_audio_path": str(raw_path),
            "sample_rate": 16000,
        }
    )

    class ASR:
        def transcribe(self, path, language=None):
            return {
                "text": "um main main jaa raha hoon",
                "segments": [
                    {"start": 0, "end": 1, "text": "um main main jaa raha hoon"}
                ],
                "language": "hi",
                "model": "fake",
            }

    result = Orchestrator(config, database, ASR()).process("phase2")
    tiers = database.connection.execute(
        "SELECT tier,text FROM transcripts WHERE recording_id = 'phase2' ORDER BY id"
    ).fetchall()
    assert [tier[0] for tier in tiers] == ["raw", "clean", "rephrased"]
    assert tiers[1][1] == "main main jaa raha hoon"
    assert (
        database.connection.execute(
            "SELECT COUNT(*) FROM filler_annotations"
        ).fetchone()[0]
        == 1
    )
    assert (
        database.connection.execute(
            "SELECT COUNT(*) FROM stammer_annotations"
        ).fetchone()[0]
        == 1
    )
    assert result["language"] == "hi"
    database.close()


def test_detectors_match_hinglish_and_repetition():
    fillers = detect_fillers("matlab I was like ready")
    assert len(fillers) == 2
    assert remove_fillers("matlab I was like ready", fillers) == "I was ready"
    assert detect_stammers("main main ghar jaa raha hoon")[0]["type"] == "repetition"


def test_vad_does_not_emit_silent_audio(tmp_path):
    path = tmp_path / "silence.wav"
    make_wav(path, 1)
    assert speech_segments(path) == []


def test_empty_vad_does_not_call_asr(tmp_path):
    config = Config(tmp_path / "data")
    config.ensure_directories()
    raw_path = config.raw_audio_dir / "silence.wav"
    make_wav(raw_path)
    database = Database(config.database_path)
    database.add_recording(
        {
            "id": "silence",
            "duration_seconds": 1,
            "raw_audio_path": str(raw_path),
            "sample_rate": 16000,
        }
    )

    class ASR:
        def transcribe(self, path, language=None):
            raise AssertionError("silent audio must not reach ASR")

        def transcribe_chunk(self, path, language=None):
            raise AssertionError("silent audio must not reach chunk ASR")

    result = Orchestrator(config, database, ASR()).process("silence")
    assert result["text"] == ""
    assert database.get_recording("silence")["status"] == "done"
    database.close()
