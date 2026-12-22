"""The Whisper wrapper, exercised against a pretend faster-whisper."""

import threading
import time

import numpy as np
import pytest

from engine.asr.engine import ASREngine
from engine.config import Config
from engine.errors import Cancelled, NotAvailableError, SylvaError, SylvaErrorCode
from engine.models import ModelManager
from tests.helpers import SAMPLE_RATE, FakeInfo, FakeSegment, install_fake_model, make_speechlike, write_wav


@pytest.fixture
def models(tmp_path):
    return ModelManager(tmp_path / "models")


@pytest.fixture
def engine(models, fake_whisper):
    install_fake_model(models.models_dir, "small")
    return ASREngine("small", models=models, cpu_threads=2, beam_size=1)


def audio(seconds=2.0):
    return np.zeros(int(seconds * SAMPLE_RATE), dtype=np.float32)


class TestFindingTheModel:
    def test_missing_model_is_reported_with_size_and_never_downloaded(self, models, fake_whisper):
        asr = ASREngine("small", models=models)
        with pytest.raises(SylvaError) as caught:
            asr.resolve_model()
        assert caught.value.code == SylvaErrorCode.MODEL_MISSING
        assert caught.value.details == {"model": "small", "size_mb": 485}
        assert "Settings" in caught.value.message
        assert fake_whisper.downloads == []

    def test_installed_model_is_found(self, engine):
        name, path = engine.resolve_model()
        assert name == "small" and path.endswith("abc123")

    def test_explicit_model_folder(self, tmp_path, models, fake_whisper):
        folder = tmp_path / "my-converted-model"
        folder.mkdir()
        assert ASREngine(model_path=str(folder), models=models).resolve_model() == ("my-converted-model", str(folder))

    def test_explicit_model_folder_that_does_not_exist(self, tmp_path, models, fake_whisper):
        with pytest.raises(SylvaError) as caught:
            ASREngine(model_path=str(tmp_path / "nope"), models=models).resolve_model()
        assert caught.value.code == SylvaErrorCode.MODEL_MISSING

    def test_ram_guard_uses_an_installed_smaller_model(self, models, fake_whisper, monkeypatch):
        install_fake_model(models.models_dir, "tiny")
        monkeypatch.setattr("engine.asr.engine.get_memory_info", lambda: {"available_mb": 1200, "total_mb": 4096})
        asr = ASREngine("medium", models=models, ram_guard=True)
        assert asr.resolve_model()[0] == "tiny"

    def test_ram_guard_never_blocks_a_run_when_nothing_smaller_is_installed(self, models, fake_whisper, monkeypatch):
        install_fake_model(models.models_dir, "medium")
        monkeypatch.setattr("engine.asr.engine.get_memory_info", lambda: {"available_mb": 700, "total_mb": 4096})
        assert ASREngine("medium", models=models, ram_guard=True).resolve_model()[0] == "medium"

    def test_ram_guard_never_downloads_anything(self, models, fake_whisper, monkeypatch):
        monkeypatch.setattr("engine.asr.engine.get_memory_info", lambda: {"available_mb": 700, "total_mb": 4096})
        with pytest.raises(SylvaError) as caught:
            ASREngine("medium", models=models, ram_guard=True).resolve_model()
        assert caught.value.code == SylvaErrorCode.MODEL_MISSING
        assert fake_whisper.downloads == []

    def test_label(self, engine):
        assert engine.model_label == "faster-whisper:small"
        engine.transcribe_array(audio())
        assert engine.model_label == "faster-whisper:small"


class TestLoading:
    def test_model_is_loaded_lazily_with_low_memory_settings(self, engine, fake_whisper):
        assert not engine.loaded and fake_whisper.WhisperModel.instances == []
        engine.transcribe_array(audio())
        [model] = fake_whisper.WhisperModel.instances
        assert engine.loaded
        assert (model.device, model.compute_type, model.cpu_threads, model.num_workers) == ("cpu", "int8", 2, 1)
        assert model.kwargs == {"local_files_only": True}

    def test_model_is_reused_until_settings_change(self, engine, fake_whisper):
        engine.transcribe_array(audio())
        engine.transcribe_array(audio())
        assert len(fake_whisper.WhisperModel.instances) == 1
        engine.cpu_threads = 1
        engine.transcribe_array(audio())
        assert len(fake_whisper.WhisperModel.instances) == 2

    def test_unsupported_compute_type_falls_back_to_int8(self, engine, fake_whisper):
        fake_whisper.WhisperModel.unsupported = ("float16",)
        engine.compute_type = "float16"
        engine.transcribe_array(audio())
        assert fake_whisper.WhisperModel.instances[0].compute_type == "int8"

    def test_nothing_works_is_a_clear_error(self, engine, fake_whisper):
        fake_whisper.WhisperModel.unsupported = ("float16", "int8", "float32")
        engine.compute_type = "float16"
        with pytest.raises(SylvaError) as caught:
            engine.transcribe_array(audio())
        assert caught.value.code == SylvaErrorCode.ASR_FAILED

    @pytest.mark.parametrize(
        "error", [MemoryError(), RuntimeError("std::bad_alloc"), RuntimeError("Cannot allocate memory")]
    )
    def test_out_of_memory_while_loading(self, engine, fake_whisper, error):
        fake_whisper.WhisperModel.load_error = error
        with pytest.raises(SylvaError) as caught:
            engine.transcribe_array(audio())
        assert caught.value.code == SylvaErrorCode.OUT_OF_MEMORY
        assert caught.value.details["recommendation"] == "use_smaller_model"
        assert not engine.loaded

    def test_a_broken_model_is_explained(self, engine, fake_whisper):
        fake_whisper.WhisperModel.load_error = RuntimeError("Unable to open file 'model.bin'")
        with pytest.raises(SylvaError) as caught:
            engine.transcribe_array(audio())
        assert caught.value.code == SylvaErrorCode.ASR_FAILED
        assert "download it again" in caught.value.message

    def test_without_the_package(self, engine, no_faster_whisper):
        with pytest.raises(NotAvailableError) as caught:
            engine.transcribe_array(audio())
        assert caught.value.code == SylvaErrorCode.NOT_AVAILABLE
        assert isinstance(caught.value, RuntimeError)  # older callers catch RuntimeError
        assert "faster-whisper" in str(caught.value)
        assert caught.value.details["install"] == 'pip install -e "engine[asr]"'

    def test_unload(self, engine):
        engine.transcribe_array(audio())
        assert engine.unload() is True
        assert not engine.loaded
        assert engine.unload() is True  # nothing to do is not an error

    def test_unload_does_not_interrupt_a_running_transcription(self, engine, fake_whisper):
        started, release = threading.Event(), threading.Event()

        def slow(samples, kwargs):
            started.set()
            release.wait(5)
            return [FakeSegment(0, 1, "done")], FakeInfo()

        fake_whisper.WhisperModel.script = slow
        worker = threading.Thread(target=engine.transcribe_array, args=(audio(),))
        worker.start()
        assert started.wait(5)
        assert engine.unload(blocking=False) is False
        assert engine.loaded
        release.set()
        worker.join(5)
        assert engine.unload(blocking=False) is True

    def test_idle_unload(self, engine):
        engine.transcribe_array(audio())
        assert engine.unload_if_idle(60) is False and engine.loaded
        engine._last_used -= 120
        assert engine.unload_if_idle(60) is True and not engine.loaded

    def test_configure_adopts_the_settings(self, models, fake_whisper):
        config = Config()
        config.apply(
            {"model_size": "base", "memory_saver_mode": True, "compute_type": "int8", "ram_guard": True}, strict=True
        )
        asr = ASREngine()
        asr.configure(config, models)
        assert asr.model_size == "base" and asr.beam_size == 1 and asr.ram_guard is True
        assert asr.cpu_threads == config.effective_cpu_threads and asr.models is models


class TestTranscribingAWindow:
    def test_decoder_settings_for_low_memory(self, engine, fake_whisper):
        engine.transcribe_array(audio(), language="hi", initial_prompt="namaste")
        [(samples, kwargs)] = fake_whisper.WhisperModel.instances[0].calls
        assert samples.dtype == np.float32
        assert kwargs["language"] == "hi" and kwargs["initial_prompt"] == "namaste"
        assert kwargs["beam_size"] == 1 and kwargs["best_of"] == 1
        assert kwargs["condition_on_previous_text"] is False
        assert kwargs["word_timestamps"] is False
        assert kwargs["vad_filter"] is True and kwargs["task"] == "transcribe"

    def test_beam_search_when_not_saving_memory(self, engine, fake_whisper):
        engine.beam_size = 5
        engine.transcribe_array(audio())
        kwargs = fake_whisper.WhisperModel.instances[0].calls[0][1]
        assert kwargs["beam_size"] == 5 and kwargs["best_of"] == 5

    def test_auto_language(self, engine, fake_whisper):
        result = engine.transcribe_array(audio(), language="")
        assert fake_whisper.WhisperModel.instances[0].calls[0][1]["language"] is None
        assert result["language"] == "en"
        assert result["language_probability"] == pytest.approx(0.97)

    def test_times_are_shifted_by_the_window_offset(self, engine, fake_whisper):
        fake_whisper.WhisperModel.script = lambda a, k: ([FakeSegment(1.0, 2.5, " hello ")], FakeInfo("en", 0.9, 3.0))
        result = engine.transcribe_array(audio(), offset=100.0)
        assert result["segments"] == [{"start": 101.0, "end": 102.5, "text": "hello", "confidence": -0.3}]

    def test_empty_and_hallucinated_segments_are_dropped(self, engine, fake_whisper):
        fake_whisper.WhisperModel.script = lambda a, k: (
            [
                FakeSegment(0, 1, "   "),
                FakeSegment(1, 2, "Thanks for watching", no_speech_prob=0.95, avg_logprob=-1.4),
                FakeSegment(2, 3, "quiet but plausible", no_speech_prob=0.95, avg_logprob=-0.4),
                FakeSegment(3, 4, "real words"),
            ],
            FakeInfo(),
        )
        texts = [s["text"] for s in engine.transcribe_array(audio())["segments"]]
        assert texts == ["quiet but plausible", "real words"]

    def test_cancelling_between_segments(self, engine, fake_whisper):
        fake_whisper.WhisperModel.script = lambda a, k: ([FakeSegment(i, i + 1, f"s{i}") for i in range(5)], FakeInfo())
        calls = {"n": 0}

        def cancelled():
            calls["n"] += 1
            return calls["n"] > 2

        with pytest.raises(Cancelled):
            engine.transcribe_array(audio(), cancelled=cancelled)
        assert engine.loaded  # cancelling does not unload; the orchestrator decides that

    def test_errors_during_decoding_are_translated(self, engine, fake_whisper):
        def explode(samples, kwargs):
            def generator():
                yield FakeSegment(0, 1, "first")
                raise RuntimeError("CUDA failed")

            return generator(), FakeInfo()

        fake_whisper.WhisperModel.script = explode
        with pytest.raises(SylvaError) as caught:
            engine.transcribe_array(audio())
        assert caught.value.code == SylvaErrorCode.ASR_FAILED and "CUDA failed" in caught.value.message

    def test_memory_error_during_decoding(self, engine, fake_whisper):
        def explode(samples, kwargs):
            raise MemoryError()

        fake_whisper.WhisperModel.script = explode
        with pytest.raises(SylvaError) as caught:
            engine.transcribe_array(audio())
        assert caught.value.code == SylvaErrorCode.OUT_OF_MEMORY

    def test_idle_clock_restarts_after_work(self, engine):
        engine.transcribe_array(audio())
        engine._last_used -= 500
        engine.transcribe_array(audio())
        assert engine.idle_seconds < 5


class TestWholeFiles:
    def test_checks_the_package_before_the_file(self, engine, tmp_path, no_faster_whisper):
        with pytest.raises(RuntimeError, match="faster-whisper"):
            engine.transcribe(tmp_path / "missing.wav")

    def test_missing_file(self, engine, tmp_path):
        with pytest.raises(SylvaError) as caught:
            engine.transcribe(tmp_path / "missing.wav")
        assert caught.value.code == SylvaErrorCode.NOT_FOUND

    def test_missing_model_is_reported_before_any_audio_work(self, models, fake_whisper, speech_wav):
        with pytest.raises(SylvaError) as caught:
            ASREngine("small", models=models).transcribe(speech_wav)
        assert caught.value.code == SylvaErrorCode.MODEL_MISSING

    def test_windows_follow_the_speech_and_skip_silence(self, engine, fake_whisper, speech_wav):
        seen = []
        result = engine.transcribe(speech_wav, language="en", window_seconds=240, progress=lambda f, m: seen.append(f))
        model = fake_whisper.WhisperModel.instances[0]
        assert len(model.calls) == 2
        lengths = sorted(len(samples) / SAMPLE_RATE for samples, _ in model.calls)
        assert lengths[0] == pytest.approx(12.5, abs=0.3) and lengths[1] == pytest.approx(12.5, abs=0.3)
        assert result["language"] == "en" and result["model"] == "faster-whisper:small"
        assert [s["text"] for s in result["segments"]] == ["window 1", "window 2"]
        assert result["segments"][0]["start"] == pytest.approx(0.75, abs=0.1)
        assert result["segments"][1]["start"] == pytest.approx(42.75, abs=0.1)
        assert seen == sorted(seen)

    def test_the_previous_windows_tail_becomes_the_prompt(self, engine, fake_whisper, speech_wav):
        engine.transcribe(speech_wav)
        prompts = [kwargs["initial_prompt"] for _, kwargs in fake_whisper.WhisperModel.instances[0].calls]
        assert prompts[0] is None and prompts[1] == "window 1"

    def test_silent_audio_never_reaches_the_model(self, engine, fake_whisper, silent_wav):
        result = engine.transcribe(silent_wav)
        assert result["text"] == "" and result["segments"] == []
        assert fake_whisper.WhisperModel.instances == []

    def test_other_formats_are_converted_first(self, engine, fake_whisper, stereo_44k_wav):
        pytest.importorskip("av")
        engine.transcribe(stereo_44k_wav)
        samples = fake_whisper.WhisperModel.instances[0].calls[0][0]
        assert 2.5 < len(samples) / SAMPLE_RATE < 3.5  # 3 s of 16 kHz mono, not 44.1 kHz stereo

    def test_legacy_chunk_api(self, engine, tmp_path):
        chunk = write_wav(tmp_path / "chunk.wav", make_speechlike(2))
        result = engine.transcribe_chunk(chunk, "en")
        assert result["text"] == "window 1" and result["model"] == "faster-whisper:small"
        assert result["segments"][0]["end"] == pytest.approx(2.0)
        started = time.monotonic()
        assert engine.idle_seconds < started
