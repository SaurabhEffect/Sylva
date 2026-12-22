"""Test the audio-to-transcript pipeline, from windowing and orchestration to retention and cancellation."""

import shutil

import pytest

from engine.errors import Cancelled, SylvaError, SylvaErrorCode
from engine.pipeline import windowed
from engine.pipeline.orchestrator import STAGES, Orchestrator
from engine.pipeline.windowed import ChunkFileAdapter, transcribe_wav
from engine.rephrase.polish import paragraphs
from engine.storage.search import search_transcripts
from tests.helpers import SAMPLE_RATE, FakeInfo, FakeSegment, make_speechlike, write_wav


class TestWindowedTranscription:
    def test_windows_offsets_and_text(self, speech_wav, fake_asr):
        seen = []
        result = transcribe_wav(fake_asr, speech_wav, window_seconds=240, progress=lambda f, m: seen.append((f, m)))
        assert [(c["offset"], c["seconds"]) for c in fake_asr.calls] == [
            (pytest.approx(0.75, abs=0.1), pytest.approx(12.5, abs=0.2)),
            (pytest.approx(42.75, abs=0.1), pytest.approx(12.5, abs=0.2)),
        ]
        assert result["silent"] is False and result["model"] == "fake:windowed"
        assert result["language"] == "hi"
        assert [s["start"] for s in result["segments"]] == [pytest.approx(0.95, abs=0.1), pytest.approx(42.95, abs=0.1)]
        assert result["text"].count("namaste") == 2
        fractions = [f for f, _ in seen]
        assert fractions == sorted(fractions) and fractions[0] == 0 and fractions[-1] == 1.0
        assert seen[0][1] == "Transcribing 1 of 2"

    def test_context_and_language_are_carried_to_later_windows(self, speech_wav, fake_asr):
        transcribe_wav(fake_asr, speech_wav, initial_prompt="Sylva, Saru")
        first, second = fake_asr.calls
        assert first["language"] is None and first["prompt"] == "Sylva, Saru"
        assert second["language"] == "hi"  # detected once, then locked
        assert second["prompt"].startswith("Sylva, Saru ") and "namaste" in second["prompt"]

    def test_a_forced_language_is_never_changed(self, speech_wav, fake_asr):
        transcribe_wav(fake_asr, speech_wav, language="en")
        assert [c["language"] for c in fake_asr.calls] == ["en", "en"]

    def test_an_unsure_detection_is_not_locked_in(self, speech_wav, fake_asr):
        original = fake_asr.transcribe_array

        def unsure(*args, **kwargs):
            result = original(*args, **kwargs)
            result["language_probability"] = 0.3
            return result

        fake_asr.transcribe_array = unsure
        transcribe_wav(fake_asr, speech_wav)
        assert [c["language"] for c in fake_asr.calls] == [None, None]

    def test_long_prompts_are_trimmed(self, speech_wav, fake_asr):
        fake_asr.text = "word " * 200
        transcribe_wav(fake_asr, speech_wav)
        assert len(fake_asr.calls[1]["prompt"]) <= windowed.CONTEXT_CHARS

    def test_silence_never_reaches_the_speech_model(self, silent_wav, fake_asr):
        result = transcribe_wav(fake_asr, silent_wav, language="hi")
        assert result == {"text": "", "segments": [], "language": "hi", "model": "fake:windowed", "silent": True}
        assert fake_asr.calls == []

    def test_cancel_between_windows(self, speech_wav, fake_asr):
        with pytest.raises(Cancelled):
            transcribe_wav(fake_asr, speech_wav, cancelled=lambda: len(fake_asr.calls) >= 1)
        assert len(fake_asr.calls) == 1

    def test_small_windows_split_long_speech(self, tmp_path, fake_asr):
        path = write_wav(tmp_path / "long.wav", make_speechlike(70))
        transcribe_wav(fake_asr, path, window_seconds=30)
        assert len(fake_asr.calls) >= 3
        assert all(call["seconds"] <= 30.5 for call in fake_asr.calls)

    def test_memory_is_trimmed_between_windows_only_when_asked(self, speech_wav, fake_asr, monkeypatch):
        calls = []
        monkeypatch.setattr(windowed, "release_memory", lambda: calls.append(1))
        transcribe_wav(fake_asr, speech_wav, trim_memory=False)
        assert calls == []
        transcribe_wav(fake_asr, speech_wav, trim_memory=True)
        assert len(calls) == 2

    def test_older_asr_objects_with_only_transcribe_chunk_still_work(self, speech_wav):
        class Old:
            model_size = "tiny"
            received = []

            def transcribe_chunk(self, path, language=None):
                from engine.audio.wavio import wav_info

                Old.received.append(wav_info(path)["duration_seconds"])
                return {"segments": [{"start": 1.0, "end": 2.0, "text": "old api"}], "language": "en"}

        result = transcribe_wav(ChunkFileAdapter(Old()), speech_wav)
        assert result["model"] == "tiny"
        assert [s["start"] for s in result["segments"]] == [pytest.approx(1.75, abs=0.1), pytest.approx(43.75, abs=0.1)]
        assert len(Old.received) == 2


@pytest.fixture
def make_recording(config, database):
    def make(source, rec_id="rec1", **extra):
        target = config.raw_audio_dir / f"{rec_id}{source.suffix}"
        shutil.copyfile(source, target)
        row = {"id": rec_id, "duration_seconds": 1, "raw_audio_path": str(target), "sample_rate": 16000}
        row.update(extra)
        database.add_recording(row)
        return target

    return make


@pytest.fixture
def orchestrator(config, database, fake_asr):
    return Orchestrator(config, database, fake_asr)


class TestOrchestrator:
    def test_three_tiers_annotations_and_status(self, config, database, orchestrator, make_recording, speech_wav):
        make_recording(speech_wav)
        result = orchestrator.process("rec1")
        assert result["language"] == "hi" and result["duration_seconds"] == pytest.approx(57.0, abs=0.1)
        assert result["warnings"] == []
        recording = database.get_recording("rec1")
        assert recording["status"] == "done" and recording["language"] == "hi"
        assert recording["duration_seconds"] == pytest.approx(57.0, abs=0.1)
        tiers = database.get_transcripts("rec1")
        assert list(tiers.keys()) == ["raw", "clean", "rephrased"] or set(tiers.keys()) == {"raw", "clean", "rephrased"}
        raw, clean, rephrased = tiers["raw"], tiers["clean"], tiers["rephrased"]
        assert raw["model_used"] == "fake:windowed" and rephrased["model_used"] == "polish"
        assert "um" in raw["text"] and "um" not in clean["text"].split()
        assert len(raw["fillers"]) == 2  # one "um" in each window
        assert [item["pattern_type"] for item in raw["stammers"]] == [
            "repetition",
            "repetition",
        ]
        assert rephrased["text"].startswith("Namaste") and rephrased["text"].endswith("।")
        assert [s.get("seg_index", i) for i, s in enumerate(raw["segments"])] == [0, 1]
        assert len(search_transcripts(database.connection, "namaste")) >= 1

    def test_progress_runs_through_every_stage_and_never_goes_backwards(
        self, database, orchestrator, make_recording, speech_wav
    ):
        make_recording(speech_wav)
        events = []
        orchestrator.process("rec1", progress=lambda stage, fraction, message: events.append((stage, fraction)))
        fractions = [fraction for _, fraction in events]
        assert fractions == sorted(fractions) and fractions[-1] == 1.0
        order = []
        for stage, _ in events:
            if not order or order[-1] != stage:
                order.append(stage)
        assert order == list(STAGES)
        for stage, fraction in events:
            low, high = STAGES[stage]
            assert low - 1e-9 <= fraction <= high + 1e-9

    def test_the_recording_is_not_duplicated_when_it_is_already_in_the_right_format(
        self, config, database, orchestrator, make_recording, speech_wav
    ):
        raw = make_recording(speech_wav)
        orchestrator.process("rec1")
        assert database.get_recording("rec1")["processed_audio_path"] == str(raw)
        assert list(config.processed_audio_dir.glob("*")) == []

    def test_processing_again_replaces_everything(self, database, orchestrator, make_recording, speech_wav):
        make_recording(speech_wav)
        orchestrator.process("rec1")
        orchestrator.process("rec1")
        count = database.connection.execute("SELECT COUNT(*) FROM transcripts").fetchone()[0]
        assert count == 3
        assert database.connection.execute("SELECT COUNT(*) FROM filler_annotations").fetchone()[0] == 2
        assert len(search_transcripts(database.connection, "namaste", limit=50)) == 3

    def test_settings_are_honoured(self, config, database, fake_asr, make_recording, speech_wav):
        config.apply(
            {
                "language": "en",
                "initial_prompt": "Sylva",
                "filler_detection": False,
                "stammer_detection": False,
                "rephrase_enabled": False,
            },
            strict=True,
        )
        make_recording(speech_wav)
        Orchestrator(config, database, fake_asr).process("rec1")
        assert fake_asr.calls[0]["language"] == "en" and fake_asr.calls[0]["prompt"] == "Sylva"
        tiers = database.get_transcripts("rec1")
        assert set(tiers.keys()) == {"raw", "clean"}
        assert tiers["raw"]["fillers"] == [] and tiers["raw"]["stammers"] == []
        assert tiers["clean"]["text"] == tiers["raw"]["text"]

    def test_a_silent_recording_is_not_an_error(self, database, orchestrator, fake_asr, make_recording, silent_wav):
        make_recording(silent_wav)
        result = orchestrator.process("rec1")
        assert fake_asr.calls == []
        assert result["warnings"] == ["No speech was detected in this recording."]
        assert database.get_recording("rec1")["status"] == "done"
        assert database.get_transcripts("rec1")["raw"]["text"] == ""

    def test_missing_audio_is_a_clear_failure(self, database, orchestrator, make_recording, speech_wav):
        raw = make_recording(speech_wav)
        raw.unlink()
        with pytest.raises(SylvaError) as caught:
            orchestrator.process("rec1")
        assert caught.value.code == SylvaErrorCode.NOT_FOUND
        recording = database.get_recording("rec1")
        assert recording["status"] == "failed" and "missing" in recording["error"]

    def test_unknown_recording(self, orchestrator):
        with pytest.raises(SylvaError) as caught:
            orchestrator.process("ghost")
        assert caught.value.code == SylvaErrorCode.NOT_FOUND

    def test_failure_keeps_the_previous_transcripts(self, database, orchestrator, fake_asr, make_recording, speech_wav):
        make_recording(speech_wav)
        orchestrator.process("rec1")
        before = database.get_transcripts("rec1")["raw"]["text"]

        def broken(*args, **kwargs):
            raise SylvaError(SylvaErrorCode.ASR_FAILED, "model exploded")

        fake_asr.transcribe_array = broken
        with pytest.raises(SylvaError):
            orchestrator.process("rec1")
        assert database.get_recording("rec1")["status"] == "failed"
        assert database.get_recording("rec1")["error"] == "model exploded"
        assert database.get_transcripts("rec1")["raw"]["text"] == before

    def test_a_crash_while_saving_leaves_the_old_transcripts_untouched(
        self, database, orchestrator, make_recording, speech_wav, monkeypatch
    ):
        make_recording(speech_wav)
        orchestrator.process("rec1")
        before = database.get_transcripts("rec1")["raw"]["text"]
        original = database.add_transcript
        monkeypatch.setattr(
            database,
            "add_transcript",
            lambda *a, **k: (
                (_ for _ in ()).throw(RuntimeError("disk error")) if a[-1] == "rephrased" else original(*a, **k)
            ),
        )
        with pytest.raises(RuntimeError):
            orchestrator.process("rec1")
        monkeypatch.undo()
        assert database.get_transcripts("rec1")["raw"]["text"] == before
        assert set(database.get_transcripts("rec1").keys()) == {"raw", "clean", "rephrased"}

    def test_cancelling_a_first_run_leaves_the_recording_unprocessed(
        self, database, orchestrator, make_recording, speech_wav
    ):
        make_recording(speech_wav)
        with pytest.raises(Cancelled):
            orchestrator.process("rec1", cancelled=lambda: True)
        assert database.get_recording("rec1")["status"] == "recorded"
        assert database.get_transcripts("rec1") == {}

    def test_cancelling_a_second_run_keeps_the_first_result(self, database, orchestrator, make_recording, speech_wav):
        make_recording(speech_wav)
        orchestrator.process("rec1")
        with pytest.raises(Cancelled):
            orchestrator.process("rec1", cancelled=lambda: True)
        assert database.get_recording("rec1")["status"] == "done"
        assert len(database.get_transcripts("rec1")) == 3

    def test_models_are_freed_after_the_job_when_saving_memory(
        self, config, database, fake_asr, make_recording, speech_wav
    ):
        config.memory_saver_mode = True
        make_recording(speech_wav)
        orch = Orchestrator(config, database, fake_asr)
        orch.process("rec1")
        assert fake_asr.unloads == 1

    def test_models_are_freed_even_when_the_job_fails(self, config, database, fake_asr, make_recording, speech_wav):
        config.memory_saver_mode = True
        raw = make_recording(speech_wav)
        raw.unlink()
        with pytest.raises(SylvaError):
            Orchestrator(config, database, fake_asr).process("rec1")
        assert fake_asr.unloads == 1

    def test_models_stay_loaded_in_normal_mode(self, config, database, fake_asr, make_recording, speech_wav):
        config.idle_unload_seconds = 300
        make_recording(speech_wav)
        Orchestrator(config, database, fake_asr).process("rec1")
        assert fake_asr.unloads == 0


class TestFormatsAndRetention:
    def test_other_formats_are_converted_into_the_processed_folder(
        self, config, database, orchestrator, make_recording, stereo_44k_wav
    ):
        pytest.importorskip("av")
        raw = make_recording(stereo_44k_wav)
        orchestrator.process("rec1")
        processed = database.get_recording("rec1")["processed_audio_path"]
        assert processed != str(raw) and processed.startswith(str(config.processed_audio_dir))
        from engine.audio.wavio import is_canonical

        assert is_canonical(processed) and raw.exists()

    def test_a_converted_copy_is_reused(self, config, database, orchestrator, make_recording, stereo_44k_wav):
        pytest.importorskip("av")
        make_recording(stereo_44k_wav)
        orchestrator.process("rec1")
        target = next(config.processed_audio_dir.glob("*.wav"))
        before = target.stat().st_mtime_ns
        orchestrator.process("rec1")
        assert target.stat().st_mtime_ns == before

    def test_original_is_deleted_only_when_the_user_chose_so_and_a_copy_remains(
        self, config, database, fake_asr, make_recording, stereo_44k_wav
    ):
        pytest.importorskip("av")
        config.keep_raw_audio = False
        raw = make_recording(stereo_44k_wav)
        Orchestrator(config, database, fake_asr).process("rec1")
        assert not raw.exists()
        assert (
            database.get_recording("rec1")["processed_audio_path"]
            and (config.processed_audio_dir / "rec1.wav").exists()
        )

    def test_the_converted_copy_can_be_dropped_while_the_original_stays(
        self, config, database, fake_asr, make_recording, stereo_44k_wav
    ):
        pytest.importorskip("av")
        config.keep_processed_audio = False
        raw = make_recording(stereo_44k_wav)
        Orchestrator(config, database, fake_asr).process("rec1")
        assert raw.exists() and not (config.processed_audio_dir / "rec1.wav").exists()
        assert database.get_recording("rec1")["processed_audio_path"] is None

    def test_a_single_file_is_never_deleted(self, config, database, fake_asr, make_recording, speech_wav):
        config.keep_raw_audio = False  # raw is already canonical, so it is also the processed audio
        raw = make_recording(speech_wav)
        Orchestrator(config, database, fake_asr).process("rec1")
        assert raw.exists()

    def test_after_the_original_is_gone_the_converted_copy_is_enough(
        self, config, database, fake_asr, make_recording, stereo_44k_wav
    ):
        pytest.importorskip("av")
        raw = make_recording(stereo_44k_wav)
        orch = Orchestrator(config, database, fake_asr)
        orch.process("rec1")
        raw.unlink()
        orch.process("rec1")
        assert database.get_recording("rec1")["status"] == "done"


class TestOlderAndCustomComponents:
    def test_whole_file_asr(self, database, config, make_recording, speech_wav):
        class WholeFile:
            def transcribe(self, path, language=None):
                return {"text": "um hello hello world", "segments": [], "language": "en", "model": "whole"}

        make_recording(speech_wav)
        Orchestrator(config, database, WholeFile()).process("rec1")
        tiers = database.get_transcripts("rec1")
        assert tiers["raw"]["text"] == "um hello hello world" and tiers["clean"]["text"] == "hello hello world"
        assert tiers["raw"]["model_used"] == "whole"

    def test_chunk_asr(self, database, config, make_recording, speech_wav):
        class Chunky:
            model_size = "tiny"

            def transcribe_chunk(self, path, language=None):
                return {"text": "hello", "segments": [{"start": 0.1, "end": 0.9, "text": "hello"}], "language": "en"}

        make_recording(speech_wav)
        Orchestrator(config, database, Chunky()).process("rec1")
        assert database.get_transcripts("rec1")["raw"]["text"] == "hello hello"

    def test_a_failing_language_model_falls_back_to_the_polish(
        self, config, database, fake_asr, make_recording, speech_wav
    ):
        class Broken:
            model_path = "/models/x.gguf"
            model_label = "llama.cpp:x.gguf"
            last_warnings: list = []

            def rephrase_segments(self, segments, language=None, *, cancelled=None, progress=None):
                raise RuntimeError("llama_decode failed")

        make_recording(speech_wav)
        result = Orchestrator(config, database, fake_asr, rephraser=Broken()).process("rec1")
        assert any("failed" in warning for warning in result["warnings"])
        rephrased = database.get_transcripts("rec1")["rephrased"]
        assert rephrased["model_used"] == "polish" and rephrased["text"]

    def test_whisper_is_unloaded_before_a_language_model_runs(
        self, config, database, fake_asr, make_recording, speech_wav
    ):
        seen = {}

        class UsesModel:
            model_path = "/models/x.gguf"
            model_label = "llama.cpp:x.gguf"
            last_warnings = ["one rewrite was dropped"]

            def rephrase_segments(self, segments, language=None, *, cancelled=None, progress=None):
                seen["whisper_unloads"] = fake_asr.unloads
                return paragraphs(segments)

            def unload(self):
                seen["llm_unloaded"] = True

        make_recording(speech_wav)
        result = Orchestrator(config, database, fake_asr, rephraser=UsesModel()).process("rec1")
        assert seen["whisper_unloads"] == 1
        assert "one rewrite was dropped" in result["warnings"]
        assert database.get_transcripts("rec1")["rephrased"]["model_used"] == "llama.cpp:x.gguf"

    def test_a_rephraser_with_only_the_old_api(self, config, database, fake_asr, make_recording, speech_wav):
        class Legacy:
            def rephrase(self, text):
                return "REPHRASED: " + text[:10]

        make_recording(speech_wav)
        Orchestrator(config, database, fake_asr, rephraser=Legacy()).process("rec1")
        assert database.get_transcripts("rec1")["rephrased"]["text"].startswith("REPHRASED: ")


class TestRealEngineEndToEnd:
    """The real ASREngine class (with a pretend faster-whisper) through the whole job."""

    def test_pipeline_with_the_real_engine_wrapper(self, config, database, fake_whisper, make_recording, speech_wav):
        from engine.asr.engine import ASREngine
        from engine.models import ModelManager
        from tests.helpers import install_fake_model

        install_fake_model(config.models_dir, "small")
        asr = ASREngine("small", models=ModelManager(config.models_dir), beam_size=1)
        fake_whisper.WhisperModel.script = lambda audio, kwargs: (
            [FakeSegment(0.2, 2.0, " Um hello  hello everyone ")],
            FakeInfo("en", 0.98, len(audio) / SAMPLE_RATE),
        )
        make_recording(speech_wav)
        Orchestrator(config, database, asr).process("rec1")
        tiers = database.get_transcripts("rec1")
        assert tiers["raw"]["model_used"] == "faster-whisper:small"
        assert database.get_recording("rec1")["language"] == "en"
        assert tiers["clean"]["segments"][0]["text"] == "Hello hello everyone"
        assert len(fake_whisper.WhisperModel.instances) == 1  # one load serves every window
