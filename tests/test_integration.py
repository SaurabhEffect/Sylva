"""Whole-system scenarios through the protocol: what a person actually does with the app.

The microphone and the speech model are replaced by fakes (see conftest); everything else is real: the
audio pipeline, the database and its search index, backups and the job queue.
"""

import gc
import random
import statistics
import time
import tracemalloc
from pathlib import Path

import numpy as np
import pytest

from engine import ipc_server
from engine.audio.wavio import SAMPLE_RATE, WavWriter
from tests.conftest import FakeWindowASR, error_of, import_and_process, upload
from tests.helpers import make_noise, make_speechlike


def long_wav(path: Path, minutes: float, speak: int = 40, rest: int = 20) -> Path:
    """A recording that talks for ``speak`` s then rests for ``rest`` s, every minute; written in pieces."""
    writer = WavWriter(path, SAMPLE_RATE)
    total, done = int(minutes * 60), 0
    while done < total:
        span = min(60, total - done)
        pieces = [make_speechlike(min(speak, span), frequency=120 + (done % 7) * 10)]
        if span > speak:
            pieces.append(make_noise(span - speak, seed=done))
        writer.write(np.concatenate(pieces).astype("<i2").tobytes())
        done += span
    writer.close()
    return path


def found(rpc, query, **filters) -> set:
    return {hit["recording_id"] for hit in rpc("search", query=query, limit=200, **filters)["items"]}


# ── What a person does ────────────────────────────────────────────────────────
class TestEverydayUse:
    def test_the_whole_story_import_read_search_tag_back_up_lose_restore(self, rpc, server, speech_wav):
        rpc("update_settings", settings={"language": "hi"})
        recording_id = import_and_process(rpc, speech_wav)

        recording = rpc("get_recording", recording_id=recording_id)
        assert recording["status"] == "done" and recording["language"] == "hi" and recording["has_audio"] is True
        assert (
            recording["duration_seconds"] == pytest.approx(57.0, abs=0.1) and recording["original_name"] == "speech.wav"
        )

        tiers = rpc("get_transcripts", recording_id=recording_id)["transcripts"]
        assert set(tiers) == {"raw", "clean", "rephrased"}
        assert "um" in tiers["raw"]["text"].split() and "um" not in tiers["clean"]["text"].split()
        assert tiers["rephrased"]["text"].startswith("Namaste")
        assert [f["filler_text"] for f in tiers["raw"]["fillers"]] == ["um", "um"]
        assert [s["raw_text"] for s in tiers["raw"]["stammers"]] == ["main main", "main main"]
        for mark in tiers["raw"]["fillers"] + tiers["raw"]["stammers"]:  # what the viewer needs to highlight the words
            segment = tiers["raw"]["segments"][mark["seg_index"]]
            assert segment["text"][mark["start_char"] : mark["end_char"]] in ("um", "main main")

        assert found(rpc, "namaste") == {recording_id} and found(rpc, "बात करेंगे") == {recording_id}
        rpc("tag_recording", recording_id=recording_id, tag="खास")
        assert [t["name"] for t in rpc("list_tags")] == ["खास"]
        assert found(rpc, "namaste", tag="खास") == {recording_id} and found(rpc, "namaste", tag="other") == set()

        stats = rpc("statistics")
        assert stats["total_recordings"] == 1 and stats["total_fillers"] == 2 and stats["total_stammers"] == 2
        assert stats["language_distribution"] == {"hi": 1}

        backup = rpc("backup", mode="full", label="story")
        audio = Path(recording["audio_path"])
        rpc("delete_recording", recording_id=recording_id)
        assert not audio.exists() and found(rpc, "namaste") == set() and rpc("list_tags") == []

        restored = rpc("restore_backup", name=Path(backup["db_path"]).name)
        assert restored["recordings"] == 1 and restored["audio_files_restored"] == 1
        assert audio.is_file() and found(rpc, "namaste") == {recording_id}
        assert [t["name"] for t in rpc("list_tags")] == ["खास"]
        assert rpc("get_recording", recording_id=recording_id)["tags"] == ["खास"]
        assert rpc("get_settings")["settings"]["language"] == "hi"

    def test_each_language_is_found_by_its_own_words(self, rpc, fake_asr, speech_wav):
        scripts = {
            "hindi": ("hi", "आज की बैठक में हमने नई योजना पर बात की"),
            "english": ("en", "Today we discussed the quarterly budget and the hiring plan"),
            "hinglish": ("hi", "kal ki meeting mein budget approve ho gaya, bahut achha raha"),
        }
        ids = {}
        for name, (language, text) in scripts.items():
            fake_asr.text, fake_asr.language = text, language
            ids[name] = import_and_process(rpc, speech_wav)
        assert found(rpc, "बैठक") == {ids["hindi"]} and found(rpc, "योजना") == {ids["hindi"]}
        assert found(rpc, "quarterly") == {ids["english"]} and found(rpc, "hiring plan") == {ids["english"]}
        assert found(rpc, "budget") == {ids["english"], ids["hinglish"]}
        assert found(rpc, "meeting") == {ids["hinglish"]} and found(rpc, "achha") == {ids["hinglish"]}
        assert found(rpc, "BUDGET") == found(rpc, "budget")
        assert found(rpc, "रहा") == set(), "a Hindi query must not match Roman-script words"
        assert rpc("statistics")["language_distribution"] == {"hi": 2, "en": 1}

    def test_processing_again_replaces_the_text_instead_of_adding_to_it(self, rpc, fake_asr, speech_wav):
        recording_id = import_and_process(rpc, speech_wav)
        assert found(rpc, "namaste") == {recording_id}
        fake_asr.text = "completely different words about gardening"
        assert rpc.wait_job(rpc("process", recording_id=recording_id)["job"]["id"])["status"] == "done"
        assert found(rpc, "namaste") == set() and found(rpc, "gardening") == {recording_id}
        assert set(rpc("get_transcripts", recording_id=recording_id)["transcripts"]) == {"raw", "clean", "rephrased"}
        stats = rpc("statistics")
        assert stats["total_recordings"] == 1 and stats["total_fillers"] == 0 and stats["total_stammers"] == 0

    def test_deleting_removes_every_trace(self, rpc, server, speech_wav):
        recording_id = import_and_process(rpc, speech_wav)
        rpc("tag_recording", recording_id=recording_id, tag="temporary")
        audio = Path(rpc("get_recording", recording_id=recording_id)["audio_path"])
        assert audio.is_file()
        rpc("delete_recording", recording_id=recording_id)
        assert not audio.exists()
        assert rpc("list_recordings")["total"] == 0 and rpc("list_tags") == []
        assert found(rpc, "namaste") == set()
        stats = rpc("statistics")
        assert stats["total_recordings"] == 0 and stats["top_words"] == [] and stats["total_fillers"] == 0
        assert error_of(rpc, "get_recording", recording_id=recording_id)["error_code"] == "NOT_FOUND"
        for folder in (server.config.raw_audio_dir, server.config.processed_audio_dir):
            assert list(folder.iterdir()) == []

    def test_a_cancelled_or_failed_job_leaves_the_recording_usable(self, rpc, make_server, speech_wav, tmp_path):
        class Failing(FakeWindowASR):
            def transcribe_array(self, *args, **kwargs):
                raise RuntimeError("the speech model crashed")

        _, rpc = make_server(data_root=tmp_path / "other", asr=Failing())
        result = upload(rpc, speech_wav, process=True)
        job = rpc.wait_job(result["job"]["id"])
        assert job["status"] == "failed" and job["error"]
        recording = rpc("get_recording", recording_id=result["recording"]["id"])
        assert recording["status"] == "failed" and recording["error"] and recording["has_audio"] is True
        assert Path(recording["audio_path"]).is_file(), "a failure must never cost the audio"
        assert rpc("list_recordings")["total"] == 1


# ── Long recordings on a small computer ───────────────────────────────────────
class TestLongRecordings:
    @staticmethod
    def peak_megabytes(rpc, wav: Path) -> float:
        """Python-level peak (tracemalloc sees numpy too) while an imported file is processed."""
        gc.collect()
        tracemalloc.start()
        try:
            result = rpc("import_audio_path", path=str(wav), process=True)
            job = rpc.wait_job(result["job"]["id"], timeout=600)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert job["status"] == "done", job
        return peak / 1e6

    def test_memory_does_not_grow_with_the_length_of_the_recording(self, make_server, tmp_path):
        peaks = {}
        for minutes in (10, 60):
            _, rpc = make_server(data_root=tmp_path / f"data{minutes}", asr=FakeWindowASR())
            rpc("update_settings", settings={"memory_saver_mode": True})
            wav = long_wav(tmp_path / f"{minutes}.wav", minutes)
            peaks[minutes] = self.peak_megabytes(rpc, wav)
            wav.unlink()
        one_hour_as_float32 = 60 * 60 * SAMPLE_RATE * 4 / 1e6  # what "load it all" would cost: about 230 MB
        assert peaks[60] < one_hour_as_float32 / 6, peaks
        assert peaks[60] < peaks[10] * 1.5 + 4, peaks

    @pytest.mark.slow
    def test_two_hours_on_a_four_gigabyte_budget(self, make_server, tmp_path):
        _, rpc = make_server(asr=FakeWindowASR())
        rpc("update_settings", settings={"memory_saver_mode": True})
        wav = long_wav(tmp_path / "two-hours.wav", 120)
        assert self.peak_megabytes(rpc, wav) < 40
        recording = rpc("list_recordings")["items"][0]
        assert recording["duration_seconds"] == pytest.approx(7200, abs=1) and recording["status"] == "done"

    def test_windows_stay_small_even_for_non_stop_talking(self, make_server, tmp_path):
        sizes = {}
        for saver in (True, False):
            asr = FakeWindowASR()
            _, rpc = make_server(data_root=tmp_path / f"saver-{saver}", asr=asr)
            rpc("update_settings", settings={"memory_saver_mode": saver})
            wav = long_wav(tmp_path / f"talk-{saver}.wav", 25, speak=60, rest=0)
            import_and_process(rpc, wav)
            sizes[saver] = (len(asr.calls), max(call["seconds"] for call in asr.calls))
        assert sizes[True][1] <= 245 and sizes[True][0] >= 6, sizes
        assert sizes[False][1] <= 605 and sizes[False][1] > 245 and sizes[False][0] < sizes[True][0], sizes

    def test_the_previous_window_ends_are_passed_on_as_context_and_the_language_is_kept(self, make_server, tmp_path):
        asr = FakeWindowASR()
        _, rpc = make_server(asr=asr)
        rpc("update_settings", settings={"memory_saver_mode": True})
        import_and_process(rpc, long_wav(tmp_path / "talk.wav", 12, speak=60, rest=0))
        assert asr.calls[0]["prompt"] in (None, "") and asr.calls[0]["language"] is None
        assert all(call["prompt"] for call in asr.calls[1:]), "later windows should see the end of the previous one"
        assert {call["language"] for call in asr.calls[1:]} == {"hi"}, "the language is decided once, then kept"
        offsets = [call["offset"] for call in asr.calls]
        assert offsets == sorted(offsets) and offsets[0] < 5 and offsets[-1] > 500


# ── Speed with a big library ──────────────────────────────────────────────────
@pytest.mark.performance
class TestSpeed:
    WORDS = [
        "meeting",
        "budget",
        "namaste",
        "dosto",
        "aaj",
        "kal",
        "project",
        "deadline",
        "review",
        "plan",
        "hiring",
        "design",
        "server",
        "database",
        "release",
        "बैठक",
        "योजना",
        "बात",
        "करेंगे",
        "आज",
        "कल",
        "काम",
        "समय",
        "ठीक",
        "है",
        "नया",
        "पुराना",
        "खर्च",
        "रिपोर्ट",
        "achha",
        "theek",
        "hai",
        "bahut",
        "mein",
        "ho",
        "gaya",
        "raha",
        "karna",
        "chahiye",
        "bhai",
        "yaar",
        "sir",
        "madam",
    ]

    @pytest.fixture
    def big_library(self, rpc, server):
        generator = random.Random(7)
        with server.database.transaction():
            for index in range(1000):
                recording_id = f"rec{index:04d}"
                language = ("hi", "en")[index % 2]
                server.database.add_recording(
                    {
                        "id": recording_id,
                        "duration_seconds": 60 + index % 600,
                        "raw_audio_path": f"{recording_id}.wav",
                        "status": "done",
                        "language": language,
                        "created_at": f"2026-{1 + index % 12:02d}-{1 + index % 28:02d}T10:00:00+00:00",
                    }
                )
                text = " ".join(generator.choice(self.WORDS) for _ in range(300))
                if index == 500:
                    text += " zebra-crossing yodeling"
                for tier in ("raw", "clean"):
                    server.database.add_transcript(recording_id, text, [], "fake", language, tier)
                if index % 10 == 0:
                    server.database.tag_recording(recording_id, "tenth")
        return rpc

    @staticmethod
    def typical(call, repeats=5) -> float:
        timings = []
        for _ in range(repeats):
            started = time.perf_counter()
            call()
            timings.append(time.perf_counter() - started)
        return statistics.median(timings)

    def test_search_stays_fast(self, big_library):
        rpc = big_library
        assert self.typical(lambda: rpc("search", query="budget", limit=50)) < 0.5
        assert self.typical(lambda: rpc("search", query="बैठक योजना", limit=50)) < 0.5
        assert self.typical(lambda: rpc("search", query="bud", limit=50)) < 0.5  # prefix
        assert self.typical(lambda: rpc("search", query="budget", tag="tenth", limit=50)) < 0.5
        assert found(rpc, "yodeling") == {"rec0500"}

    def test_the_library_pages_and_statistics_stay_fast(self, big_library):
        rpc = big_library
        assert self.typical(lambda: rpc("statistics")) < 1.0
        assert self.typical(lambda: rpc("list_recordings", limit=50, offset=900)) < 0.2
        assert self.typical(lambda: rpc("list_recordings", tag="tenth", limit=50)) < 0.2
        assert self.typical(lambda: rpc("list_tags")) < 0.2
        stats = rpc("statistics")
        assert stats["total_recordings"] == 1000 and stats["language_distribution"] == {"hi": 500, "en": 500}
        assert len(stats["top_words"]) > 0 and rpc("list_recordings", tag="tenth")["total"] == 100

    def test_backup_of_a_big_library_is_quick_and_restorable(self, big_library):
        rpc = big_library
        started = time.perf_counter()
        backup = rpc("backup")
        assert time.perf_counter() - started < 5
        rpc("restore_backup", name=Path(backup["db_path"]).name)
        assert rpc("list_recordings")["total"] == 1000 and found(rpc, "yodeling") == {"rec0500"}


# ── When things go wrong ──────────────────────────────────────────────────────
class TestRecovery:
    def test_a_damaged_database_is_set_aside_and_the_app_starts_fresh(self, make_server, data_root, speech_wav):
        database = data_root / "db" / "app.db"
        database.parent.mkdir(parents=True)
        database.write_bytes(b"this is not a SQLite database " * 500)
        server, rpc = make_server(asr=FakeWindowASR())
        warnings = rpc("get_info")["warnings"]
        assert any("damaged" in warning and "backup" in warning for warning in warnings), warnings
        assert [p.name for p in database.parent.glob("app.db.corrupt-*")], "the damaged file must be kept, not deleted"
        assert rpc("list_recordings")["total"] == 0
        assert import_and_process(rpc, speech_wav) and rpc("list_recordings")["total"] == 1

    def test_the_audio_is_still_there_when_a_recording_is_processed_after_a_restart(
        self, make_server, data_root, speech_wav
    ):
        server, rpc = make_server(asr=FakeWindowASR())
        recording_id = upload(rpc, speech_wav, process=False)["recording"]["id"]
        server.close()
        _, again = make_server(asr=FakeWindowASR())
        assert again("get_recording", recording_id=recording_id)["status"] == "recorded"
        assert again.wait_job(again("process", recording_id=recording_id)["job"]["id"])["status"] == "done"
        assert found(again, "namaste") == {recording_id}

    def test_a_missing_audio_file_is_reported_and_costs_the_recording_nothing(self, rpc, speech_wav):
        recording_id = import_and_process(rpc, speech_wav)
        Path(rpc("get_recording", recording_id=recording_id)["audio_path"]).unlink()
        assert rpc("get_recording", recording_id=recording_id)["has_audio"] is False
        answer = error_of(rpc, "process", recording_id=recording_id)
        assert answer["error_code"] == "NOT_FOUND" and "audio file" in answer["error"]
        recording = rpc("get_recording", recording_id=recording_id)
        assert recording["status"] == "done" and recording["error"] is None, "the text it already has must stay"
        assert found(rpc, "namaste") == {recording_id}
        rpc("delete_recording", recording_id=recording_id)
        assert rpc("list_recordings")["total"] == 0

    def test_a_recording_without_audio_that_never_had_text_is_refused_too(self, rpc, speech_wav):
        recording_id = upload(rpc, speech_wav, process=False)["recording"]["id"]
        Path(rpc("get_recording", recording_id=recording_id)["audio_path"]).unlink()
        assert error_of(rpc, "process", recording_id=recording_id)["error_code"] == "NOT_FOUND"
        assert rpc("get_recording", recording_id=recording_id)["status"] == "recorded"
        assert rpc("list_jobs")["jobs"] == []

    def test_a_full_disk_refuses_an_import_before_writing_anything(self, rpc, server, monkeypatch, speech_wav):
        monkeypatch.setattr(ipc_server, "free_space_mb", lambda *args, **kwargs: 5)
        answer = error_of(rpc, "import_audio_begin", filename="big.wav", size=500 * 1024 * 1024)
        assert answer["error_code"] == "DISK_FULL" and answer["details"]["free_space_mb"] == 5
        assert list(server.config.raw_audio_dir.iterdir()) == []

    def test_the_server_keeps_answering_after_a_bad_request_in_every_command(self, rpc):
        commands = [
            "get_recording",
            "get_transcripts",
            "delete_recording",
            "process",
            "cancel_job",
            "get_job",
            "tag_recording",
            "untag_recording",
            "restore_backup",
            "delete_model",
            "download_model",
            "import_audio_chunk",
            "import_audio_finish",
            "import_audio_abort",
            "import_audio_path",
        ]
        for command in commands:
            answer = rpc.raw(command, bogus=object.__name__)
            assert answer["ok"] is False and answer["error_code"] in ("INVALID_ARGUMENT", "NOT_FOUND"), (
                command,
                answer,
            )
        assert rpc("ping")["status"] == "pong"
