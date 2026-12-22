"""``python -m engine.profiling``: the tool people run to see what Sylva costs on *their* computer."""

import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from engine import __version__, profiling
from engine.config import Config
from engine.errors import SylvaError, SylvaErrorCode
from tests.helpers import install_fake_model, make_speechlike, write_wav

ROOT = Path(__file__).resolve().parents[1]


def leftovers() -> set[str]:
    return {name for name in os.listdir(tempfile.gettempdir()) if name.startswith("sylva-profile-")}


class TestProfile:
    def test_audio_side_only_needs_no_model(self):
        before = leftovers()
        report = profiling.profile(None, synthetic_seconds=20, run_asr=False)
        assert report["sylva"] == __version__
        assert report["audio"]["source"].startswith("synthetic 20 s")
        assert 19.5 <= report["audio"]["duration_seconds"] <= 20.5
        assert 0 < report["audio"]["speech_seconds"] <= report["audio"]["duration_seconds"]
        assert set(report["seconds"]) == {"prepare", "voice_activity", "total"}
        assert report["rss_mb"]["peak"] >= report["rss_mb"]["baseline"] > 0
        assert report["real_time_factor"] < 5
        assert "transcript" not in report
        assert report["system"]["cpu_count"] and report["system"]["total_ram_mb"]
        assert leftovers() == before, "the temporary work folder must be removed"

    def test_a_real_file_is_measured_where_it_is(self, tmp_path):
        wav = write_wav(tmp_path / "talk.wav", make_speechlike(6))
        report = profiling.profile(wav, run_asr=False)
        assert report["audio"]["source"] == str(wav)
        assert 5.9 <= report["audio"]["duration_seconds"] <= 6.1
        assert wav.is_file(), "the user's own file must not be touched"

    def test_other_formats_are_converted_first(self, stereo_44k_wav):
        pytest.importorskip("av")
        report = profiling.profile(stereo_44k_wav, run_asr=False)
        assert 2.9 <= report["audio"]["duration_seconds"] <= 3.1
        assert report["seconds"]["prepare"] >= 0

    def test_the_work_folder_is_removed_even_when_it_fails(self, tmp_path):
        before = leftovers()
        broken = tmp_path / "broken.wav"
        broken.write_bytes(b"this is not audio at all")
        with pytest.raises(SylvaError) as caught:
            profiling.profile(broken, run_asr=False)
        assert caught.value.code in (SylvaErrorCode.AUDIO_FORMAT_INVALID, SylvaErrorCode.NOT_AVAILABLE)
        assert leftovers() == before

    def test_with_a_model_it_reports_load_time_and_memory_after_unload(self, fake_whisper, data_root):
        install_fake_model(Config(data_root).models_dir, "tiny")
        report = profiling.profile(None, synthetic_seconds=30, model="tiny", memory_saver=True, data_root=data_root)
        assert {"prepare", "voice_activity", "model_load", "transcribe", "total"} <= set(report["seconds"])
        assert {"baseline", "after_model_load", "after_unload", "peak", "peak_over_baseline"} <= set(report["rss_mb"])
        assert report["transcript"]["segments"] >= 1 and report["transcript"]["characters"] > 0
        assert report["settings"] == {
            "model": "tiny",
            "memory_saver": True,
            "beam_size": 1,
            "window_seconds": 240,
            "cpu_threads": report["settings"]["cpu_threads"],
        }

    def test_without_the_app_data_root_it_looks_where_the_app_keeps_models(self, fake_whisper, tmp_path, monkeypatch):
        """Regression: the models used to be searched for in an empty temporary folder."""
        root = tmp_path / "appdata"
        install_fake_model(Config(root).models_dir, "tiny")
        monkeypatch.setenv("SYLVA_DATA_ROOT", str(root))
        report = profiling.profile(None, synthetic_seconds=12, model="tiny")
        assert report["transcript"]["segments"] >= 1


class TestCommandLine:
    def test_no_model_run_prints_a_readable_summary_and_can_save_json(self, tmp_path, capsys):
        output = tmp_path / "report.json"
        assert profiling.main(["--synthetic", "15", "--no-model", "--output", str(output)]) == 0
        printed = capsys.readouterr().out
        assert "Memory (MB resident)" in printed and "real-time factor" in printed and str(output) in printed
        saved = json.loads(output.read_text(encoding="utf-8"))
        assert saved["audio"]["duration_seconds"] > 14 and saved["rss_mb"]["peak"] > 0

    def test_a_missing_model_is_explained_and_exit_code_is_two(self, fake_whisper, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("SYLVA_DATA_ROOT", str(tmp_path / "empty"))
        assert profiling.main(["--synthetic", "10", "--model", "small"]) == 2
        error = capsys.readouterr().err
        assert "Cannot profile" in error and "small" in error

    def test_nothing_to_measure_is_a_usage_error(self, capsys):
        with pytest.raises(SystemExit) as stop:
            profiling.main([])
        assert stop.value.code == 2 and "--synthetic" in capsys.readouterr().err

    def test_a_missing_file_is_a_usage_error(self, tmp_path, capsys):
        with pytest.raises(SystemExit) as stop:
            profiling.main([str(tmp_path / "nope.wav")])
        assert stop.value.code == 2 and "not found" in capsys.readouterr().err

    def test_download_option_uses_the_model_manager(self, fake_whisper, tmp_path, capsys):
        root = tmp_path / "appdata"
        assert profiling.main(["--download", "tiny", "--data-root", str(root)]) == 0
        assert "Downloaded" in capsys.readouterr().out
        assert fake_whisper.downloads == ["tiny"]

    def test_runs_as_a_module(self, tmp_path):
        done = subprocess.run(
            [sys.executable, "-m", "engine.profiling", "--synthetic", "10", "--no-model"],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=tmp_path,
            env={**os.environ, "PYTHONPATH": str(ROOT / "engine")},
        )
        assert done.returncode == 0, done.stderr
        assert "Sylva " + __version__ in done.stdout


class TestPeakSampler:
    def test_it_remembers_the_highest_background_sample(self, monkeypatch):
        sampled_peak = threading.Event()

        def fake_rss():
            if threading.current_thread() is threading.main_thread():
                return 100.0
            sampled_peak.set()
            return 180.0

        monkeypatch.setattr(profiling, "current_rss_mb", fake_rss)
        with profiling.PeakSampler(interval=0.01) as sampler:
            assert sampled_peak.wait(timeout=1)
        assert sampler.peak == 180.0

    def test_current_rss_is_a_plausible_number(self):
        assert 10 < profiling.current_rss_mb() < 100_000
