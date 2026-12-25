"""The JSON protocol, exercised in-process through ``IPCServer.handle_request``."""

import base64
import io
import json
import struct
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

from engine import PROTOCOL_VERSION, __version__, ipc_server
from engine.ipc_server import IPCServer
from tests.conftest import BlockingASR, FakeWindowASR, Rpc, error_of, import_and_process, upload
from tests.helpers import EncoderUnavailable, encode_audio, install_fake_model, make_speechlike


class TestProtocol:
    def test_ping(self, rpc):
        pong = rpc("ping")
        assert pong["status"] == "pong" and pong["version"] == __version__ == "0.2.0"
        assert pong["protocol"] == PROTOCOL_VERSION == 2 and pong["pid"] > 0 and pong["uptime_seconds"] >= 0

    @pytest.mark.parametrize("request_id", [1, "abc", None, 0, 2**40])
    def test_the_request_id_is_echoed(self, server, request_id):
        reply = json.loads(server.handle_request(json.dumps({"id": request_id, "command": "ping"})))
        assert reply["id"] == request_id and reply["ok"] is True

    def test_params_may_be_nested_or_flat_and_jsonrpc_method_is_accepted(self, server):
        nested = server.handle({"id": 1, "command": "get_job", "params": {"job_id": "nope"}})
        flat = server.handle({"id": 2, "command": "get_job", "job_id": "nope"})
        rpc_style = server.handle({"id": 3, "jsonrpc": "2.0", "method": "get_job", "params": {"job_id": "nope"}})
        assert [r["error_code"] for r in (nested, flat, rpc_style)] == ["NOT_FOUND"] * 3
        assert server.handle({"id": 4, "method": "ping"})["ok"]

    def test_bad_json(self, server):
        reply = json.loads(server.handle_request("{this is not json"))
        assert reply["ok"] is False and reply["error_code"] == "INVALID_ARGUMENT" and reply["id"] is None

    @pytest.mark.parametrize("payload", ["[1,2,3]", '"ping"', "42", "null"])
    def test_requests_must_be_objects(self, server, payload):
        reply = json.loads(server.handle_request(payload))
        assert reply["ok"] is False and reply["error_code"] == "INVALID_ARGUMENT"

    def test_missing_and_unknown_commands(self, rpc):
        assert error_of(rpc, "")["details"]["field"] == "command"
        unknown = error_of(rpc, "format_hard_drive")
        assert unknown["error_code"] == "UNKNOWN_COMMAND" and unknown["details"] == {"command": "format_hard_drive"}

    def test_every_error_has_the_same_shape(self, rpc):
        answer = error_of(rpc, "get_recording", recording_id="ghost")
        assert set(answer) == {"id", "ok", "error", "error_code", "details"}
        assert answer["error_code"] == "NOT_FOUND" and answer["details"]["recording"] == "ghost"

    def test_replies_are_single_line_ascii_json(self, server, rpc, speech_wav):
        rpc("tag_recording", recording_id=import_and_process(rpc, speech_wav), tag="बैठक 🙂")
        line = server.handle_request(json.dumps({"id": 1, "command": "list_tags"}))
        assert line.isascii() and "\n" not in line
        assert json.loads(line)["result"] == [{"name": "बैठक 🙂", "count": 1}]

    def test_nan_becomes_null(self):
        assert json.loads(ipc_server.dumps({"x": float("nan"), "y": [float("inf"), 1.5]})) == {
            "x": None,
            "y": [None, 1.5],
        }

    def test_a_crashing_handler_becomes_an_error_reply(self, server, monkeypatch):
        monkeypatch.setattr(server, "cmd_ping", lambda params: 1 / 0)
        server._commands["ping"] = server.cmd_ping
        reply = server.handle({"id": 9, "command": "ping"})
        assert reply["ok"] is False and reply["error_code"] == "INTERNAL_ERROR" and reply["id"] == 9

    def test_parameter_type_checks(self, rpc):
        assert error_of(rpc, "get_recording")["details"]["field"] == "recording_id"
        assert error_of(rpc, "get_recording", recording_id=5)["details"]["field"] == "recording_id"
        assert error_of(rpc, "list_recordings", limit="many")["details"]["field"] == "limit"
        assert error_of(rpc, "process", recording_id="x" * 5000)["details"]["field"] == "recording_id"


class TestInfo:
    def test_info(self, rpc, data_root):
        info = rpc("get_info")
        assert info["version"] == "0.2.0" and info["protocol"] == 2
        assert info["data_root"] == str(data_root) and info["db_path"].startswith(str(data_root))
        assert info["models_dir"].endswith("models") and info["logs_dir"].endswith("logs")
        assert set(info["capabilities"]) == {"transcription", "transcription_error", "llm", "recording", "audio_decode"}
        assert info["jobs"] == {"running": 0, "queued": 0} and info["recording_active"] is False
        assert isinstance(info["memory"]["total_mb"], int) and isinstance(info["warnings"], list)

    def test_capabilities_report_missing_packages_with_the_fix(self, rpc, no_faster_whisper):
        capabilities = rpc("get_info")["capabilities"]
        assert capabilities["transcription"] is False and "engine[asr]" in capabilities["transcription_error"]

    def test_capabilities_with_the_package(self, rpc, fake_whisper):
        assert rpc("get_info")["capabilities"]["transcription"] is True

    def test_recording_capability_is_about_the_library_not_the_hardware(self, rpc, fake_sounddevice, monkeypatch):
        assert rpc("get_info")["capabilities"]["recording"] is True
        monkeypatch.setitem(sys.modules, "sounddevice", None)  # a blocked import: the package is missing
        assert rpc("get_info")["capabilities"]["recording"] is False

    def test_get_info_never_asks_the_sound_system_for_devices(self, rpc, fake_sounddevice, monkeypatch):
        def explode(*args, **kwargs):
            raise AssertionError("PortAudio must not be queried by get_info")

        monkeypatch.setattr(fake_sounddevice, "query_devices", explode)
        assert rpc("get_info")["capabilities"]["recording"] is True

    def test_storage_stats(self, rpc):
        stats = rpc("storage_stats")
        assert {
            "raw_audio_bytes",
            "processed_audio_bytes",
            "database_bytes",
            "backups_bytes",
            "models_bytes",
            "free_bytes",
        } <= set(stats)

    def test_first_start_on_a_small_machine_turns_on_memory_saver(self, make_server, data_root, monkeypatch):
        monkeypatch.setattr(
            ipc_server, "get_memory_info", lambda: {"total_mb": 3900, "available_mb": 2000, "rss_mb": 60}
        )
        server, rpc = make_server()
        settings = rpc("get_settings")["settings"]
        assert settings["memory_saver_mode"] is True and settings["model_size"] == "small"
        assert rpc("get_info")["first_run"] is True
        server.close()
        _, again = make_server()
        assert again("get_info")["first_run"] is False

    def test_unload_models(self, rpc, fake_asr):
        result = rpc("unload_models")
        assert result["freed_mb"] >= 0 and fake_asr.unloads >= 1


class TestImport:
    def test_chunked_upload_then_processing(self, rpc, speech_wav):
        result = upload(rpc, speech_wav, process=True)
        recording = result["recording"]
        assert recording["status"] in ("queued", "processing", "done") and recording["source"] == "import"
        assert recording["original_name"] == "speech.wav"
        job = rpc.wait_job(result["job"]["id"])
        assert job["status"] == "done" and job["progress"] == 1.0 and job["recording_id"] == recording["id"]
        tiers = rpc("get_transcripts", recording_id=recording["id"])
        assert list(tiers["transcripts"]) == ["raw", "clean", "rephrased"]
        assert tiers["transcripts"]["raw"]["fillers"] and tiers["transcripts"]["raw"]["stammers"]
        assert tiers["recording"]["status"] == "done" and tiers["recording"]["language"] == "hi"
        assert (
            tiers["recording"]["audio_kind"] in ("raw", "processed")
            and Path(tiers["recording"]["audio_path"]).is_file()
        )

    def test_import_without_processing(self, rpc, speech_wav):
        result = upload(rpc, speech_wav, process=False)
        assert result["job"] is None and result["recording"]["status"] == "recorded"
        assert rpc("get_transcripts", recording_id=result["recording"]["id"])["transcripts"] == {}

    def test_import_by_path_copies_and_keeps_the_original(self, rpc, speech_wav):
        result = rpc("import_audio_path", path=str(speech_wav), process=False)
        assert speech_wav.exists() and result["recording"]["duration_seconds"] == pytest.approx(57.0, abs=0.1)

    def test_import_by_path_missing_file(self, rpc, tmp_path):
        assert error_of(rpc, "import_audio_path", path=str(tmp_path / "ghost.wav"))["error_code"] == "NOT_FOUND"

    def test_unsupported_extension(self, rpc):
        answer = error_of(rpc, "import_audio_begin", filename="malware.exe")
        assert answer["error_code"] == "AUDIO_FORMAT_INVALID" and ".wav" in answer["details"]["supported"]
        assert error_of(rpc, "import_audio_begin", filename="noextension")["error_code"] == "AUDIO_FORMAT_INVALID"

    def test_uploaded_names_never_decide_where_files_go(self, rpc, server, speech_wav):
        begin = rpc("import_audio_begin", filename="../../../../tmp/evil.wav", size=5)
        assert Path(server._uploads[begin["upload_id"]].path).parent == server.config.tmp_dir / "uploads"

    def test_empty_upload(self, rpc):
        begin = rpc("import_audio_begin", filename="a.wav")
        assert error_of(rpc, "import_audio_finish", upload_id=begin["upload_id"])["error_code"] == "INVALID_ARGUMENT"

    def test_incomplete_upload_is_refused_and_cleaned_up(self, rpc, server):
        begin = rpc("import_audio_begin", filename="a.wav", size=1000)
        rpc("import_audio_chunk", upload_id=begin["upload_id"], data=base64.b64encode(b"x" * 100).decode())
        answer = error_of(rpc, "import_audio_finish", upload_id=begin["upload_id"])
        assert answer["error_code"] == "INVALID_ARGUMENT" and "100 of 1000" in answer["error"]
        assert list((server.config.tmp_dir / "uploads").iterdir()) == []

    def test_more_data_than_announced(self, rpc):
        begin = rpc("import_audio_begin", filename="a.wav", size=10)
        assert (
            error_of(
                rpc, "import_audio_chunk", upload_id=begin["upload_id"], data=base64.b64encode(b"x" * 11).decode()
            )["error_code"]
            == "INVALID_ARGUMENT"
        )

    @pytest.mark.parametrize("data", ["not base64 !!!", 12345, None])
    def test_bad_chunk_data(self, rpc, data):
        begin = rpc("import_audio_begin", filename="a.wav")
        assert (
            error_of(rpc, "import_audio_chunk", upload_id=begin["upload_id"], data=data)["details"]["field"] == "data"
        )

    def test_oversized_chunk(self, rpc, monkeypatch):
        monkeypatch.setattr(ipc_server, "MAX_CHUNK_BYTES", 1024)
        begin = rpc("import_audio_begin", filename="a.wav")
        assert (
            error_of(
                rpc, "import_audio_chunk", upload_id=begin["upload_id"], data=base64.b64encode(b"x" * 2048).decode()
            )["error_code"]
            == "INVALID_ARGUMENT"
        )

    def test_unknown_upload(self, rpc):
        assert error_of(rpc, "import_audio_chunk", upload_id="nope", data="AAAA")["error_code"] == "NOT_FOUND"
        assert error_of(rpc, "import_audio_finish", upload_id="nope")["error_code"] == "NOT_FOUND"

    def test_abort_removes_the_partial_file(self, rpc, server):
        begin = rpc("import_audio_begin", filename="a.wav")
        rpc("import_audio_chunk", upload_id=begin["upload_id"], data=base64.b64encode(b"abc").decode())
        assert rpc("import_audio_abort", upload_id=begin["upload_id"]) == {"aborted": True}
        assert rpc("import_audio_abort", upload_id=begin["upload_id"]) == {"aborted": False}
        assert list((server.config.tmp_dir / "uploads").iterdir()) == []

    def test_only_a_few_uploads_at_once(self, rpc, monkeypatch):
        monkeypatch.setattr(ipc_server, "MAX_PARALLEL_UPLOADS", 2)
        rpc("import_audio_begin", filename="a.wav")
        rpc("import_audio_begin", filename="b.wav")
        assert error_of(rpc, "import_audio_begin", filename="c.wav")["error_code"] == "BUSY"

    def test_stale_uploads_are_dropped(self, rpc, server, monkeypatch):
        monkeypatch.setattr(ipc_server, "UPLOAD_TTL_SECONDS", 0)
        first = rpc("import_audio_begin", filename="a.wav")["upload_id"]
        time.sleep(0.01)
        rpc("import_audio_begin", filename="b.wav")
        assert first not in server._uploads

    def test_a_real_mp3_is_imported_converted_and_transcribed(self, rpc, server, tmp_path):
        pytest.importorskip("av")
        try:
            song = encode_audio(tmp_path / "memo.mp3", "libmp3lame", 44100, seconds=3.0)
        except EncoderUnavailable as error:
            pytest.skip(f"this PyAV build cannot write mp3: {error}")
        recording_id = import_and_process(rpc, song)
        detail = rpc("get_recording", recording_id=recording_id)
        assert detail["status"] == "done" and detail["original_name"] == "memo.mp3" and detail["source"] == "import"
        assert detail["duration_seconds"] == pytest.approx(3.0, abs=0.1)
        assert Path(detail["raw_audio_path"]).suffix == ".mp3", "the original is kept as it came"
        assert Path(detail["processed_audio_path"]).suffix == ".wav" and detail["audio_kind"] == "processed"
        assert "clean" in rpc("get_transcripts", recording_id=recording_id)["transcripts"]

    def test_a_corrupt_file_is_rejected_not_stored(self, rpc, server, tmp_path):
        pytest.importorskip("av")
        bad = tmp_path / "bad.mp3"
        bad.write_bytes(b"\x00garbage" * 300)
        begin = rpc("import_audio_begin", filename="bad.mp3", size=bad.stat().st_size)
        rpc("import_audio_chunk", upload_id=begin["upload_id"], data=base64.b64encode(bad.read_bytes()).decode())
        assert (
            error_of(rpc, "import_audio_finish", upload_id=begin["upload_id"])["error_code"] == "AUDIO_FORMAT_INVALID"
        )
        assert list(server.config.raw_audio_dir.iterdir()) == [] and rpc("list_recordings")["total"] == 0

    def test_temporary_uploads_are_cleared_at_start_up(self, data_root, make_server):
        leftovers = data_root / "tmp" / "uploads"
        leftovers.mkdir(parents=True)
        (leftovers / "leftover.wav").write_bytes(b"x")
        make_server()
        assert list(leftovers.iterdir()) == []


class TestWithoutAModel:
    """The real ASR wrapper with no Whisper model on disk: nothing is downloaded, nothing is lost."""

    @pytest.fixture
    def real(self, make_server, fake_whisper):
        return make_server(asr=None)  # builds the real ASREngine

    def test_the_recording_is_saved_and_the_problem_is_explained(self, real, speech_wav):
        _, rpc = real
        result = upload(rpc, speech_wav, process=True)
        assert result["job"] is None and result["recording"]["status"] == "recorded"
        assert result["process_error"]["error_code"] == "MODEL_MISSING"
        details = result["process_error"]["details"]
        assert details["model"] == "small" and details["size_mb"] > 0
        assert rpc("list_recordings")["total"] == 1

    def test_process_command_reports_the_missing_model(self, real, speech_wav):
        _, rpc = real
        result = upload(rpc, speech_wav, process=False)
        answer = error_of(rpc, "process", recording_id=result["recording"]["id"])
        assert answer["error_code"] == "MODEL_MISSING" and answer["details"]["size_mb"] == 485

    def test_nothing_was_downloaded(self, real, speech_wav, fake_whisper):
        _, rpc = real
        upload(rpc, speech_wav, process=True)
        assert fake_whisper.downloads == []

    def test_after_the_download_processing_works(self, real, speech_wav, fake_whisper):
        server, rpc = real
        recording_id = upload(rpc, speech_wav, process=False)["recording"]["id"]
        job = rpc("download_model", name="small")["job"]
        assert rpc.wait_job(job["id"])["status"] == "done"
        assert fake_whisper.downloads == ["small"]
        process = rpc("process", recording_id=recording_id, wait=True)["job"]
        assert process["status"] == "done"
        transcripts = rpc("get_transcripts", recording_id=recording_id)["transcripts"]
        assert transcripts["raw"]["model_used"] == "faster-whisper:small"

    def test_without_the_package_the_error_says_how_to_install_it(self, make_server, no_faster_whisper, speech_wav):
        _, rpc = make_server(asr=None)
        recording_id = upload(rpc, speech_wav, process=False)["recording"]["id"]
        answer = error_of(rpc, "process", recording_id=recording_id)
        assert answer["error_code"] == "NOT_AVAILABLE" and "engine[asr]" in answer["details"]["install"]


class TestRecording:
    def test_record_and_stop(self, rpc, fake_sounddevice):
        assert rpc("list_input_devices")[0]["name"] == "USB Microphone"
        started = rpc("start_recording")
        assert started["sample_rate"] == 16000 and started["device"] == "USB Microphone"
        time.sleep(0.15)
        status = rpc("recording_status")
        assert status["active"] and status["id"] == started["id"] and status["elapsed_seconds"] > 0
        stopped = rpc("stop_recording", process=False)
        assert stopped["job"] is None and stopped["recording"]["id"] == started["id"]
        assert stopped["recording"]["source"] == "microphone" and stopped["recording"]["duration_seconds"] > 0.5
        assert rpc("recording_status") == {"active": False}

    def test_stop_with_processing(self, rpc, fake_sounddevice):
        rpc("start_recording")
        time.sleep(0.1)
        stopped = rpc("stop_recording")
        job = rpc.wait_job(stopped["job"]["id"])
        assert job["status"] == "done"

    def test_cancel(self, rpc, fake_sounddevice, server):
        started = rpc("start_recording")
        assert rpc("cancel_recording") == {"cancelled": True}
        assert rpc("cancel_recording") == {"cancelled": False}
        assert not (server.config.raw_audio_dir / f"{started['id']}.wav").exists()
        assert rpc("list_recordings")["total"] == 0

    def test_stop_without_start(self, rpc, fake_sounddevice):
        assert error_of(rpc, "stop_recording")["error_code"] == "NOT_FOUND"

    def test_only_one_recording_at_a_time(self, rpc, fake_sounddevice):
        rpc("start_recording")
        assert error_of(rpc, "start_recording")["error_code"] == "BUSY"
        rpc("cancel_recording")

    def test_unknown_device(self, rpc, fake_sounddevice):
        assert error_of(rpc, "start_recording", device="no such mic")["error_code"] == "INVALID_ARGUMENT"

    def test_the_selected_device_setting_is_used(self, rpc, fake_sounddevice):
        rpc("update_settings", settings={"input_device": "usb"})
        assert rpc("start_recording")["device"] == "USB Microphone"
        rpc("cancel_recording")

    def test_no_microphone_support(self, rpc, monkeypatch):
        monkeypatch.setitem(sys.modules, "sounddevice", None)
        assert rpc("list_input_devices") == []
        assert error_of(rpc, "start_recording")["error_code"] == "MICROPHONE_NOT_AVAILABLE"

    def test_busy_recordings_cannot_be_processed_or_deleted(self, rpc, fake_sounddevice, server):
        started = rpc("start_recording")
        assert error_of(rpc, "process", recording_id=started["id"])["error_code"] == "BUSY"
        server.database.add_recording(
            {"id": started["id"], "duration_seconds": 1, "raw_audio_path": "x", "sample_rate": 16000}
        )
        assert error_of(rpc, "delete_recording", recording_id=started["id"])["error_code"] == "BUSY"
        rpc("cancel_recording")


class TestLibrary:
    def test_every_view_of_a_recording_carries_the_same_preview(self, rpc, speech_wav):
        recording_id = import_and_process(rpc, speech_wav)
        listed = rpc("list_recordings")["items"][0]
        assert listed["preview"]
        assert rpc("get_recording", recording_id=recording_id)["preview"] == listed["preview"]
        assert rpc("get_transcripts", recording_id=recording_id)["recording"]["preview"] == listed["preview"]

    def test_a_recording_without_a_transcript_has_no_preview_and_no_error(self, rpc, speech_wav):
        recording = upload(rpc, speech_wav, process=False)["recording"]
        assert rpc("get_recording", recording_id=recording["id"])["preview"] is None
        assert rpc("list_recordings")["items"][0]["preview"] is None

    def test_listing_and_pagination(self, rpc, speech_wav):
        ids = [upload(rpc, speech_wav, process=False)["recording"]["id"] for _ in range(5)]
        page = rpc("list_recordings", limit=2, offset=1)
        assert page["total"] == 5 and page["limit"] == 2 and page["offset"] == 1 and len(page["items"]) == 2
        assert {item["id"] for item in rpc("list_recordings")["items"]} == set(ids)
        assert rpc("list_recordings", limit=10_000)["limit"] == 200
        assert rpc("list_recordings", limit=0)["limit"] == 1

    def test_status_filter(self, rpc, speech_wav):
        upload(rpc, speech_wav, process=False)
        done = import_and_process(rpc, speech_wav)
        assert [r["id"] for r in rpc("list_recordings", status="done")["items"]] == [done]
        assert rpc("list_recordings", status="recorded")["total"] == 1
        assert error_of(rpc, "list_recordings", status="exploded")["details"]["field"] == "status"

    def test_summary_fields(self, rpc, speech_wav):
        recording_id = import_and_process(rpc, speech_wav)
        item = rpc("list_recordings")["items"][0]
        assert item["id"] == recording_id and item["has_audio"] is True and item["job"] is None
        assert item["preview"] and item["language"] == "hi" and item["tags"] == []
        assert set(item) >= {
            "created_at",
            "duration_seconds",
            "status",
            "error",
            "sample_rate",
            "source",
            "original_name",
        }

    def test_detail_paths_point_at_real_files_inside_the_data_folder(self, rpc, speech_wav, data_root):
        recording_id = import_and_process(rpc, speech_wav)
        detail = rpc("get_recording", recording_id=recording_id)
        assert Path(detail["audio_path"]).is_file() and str(data_root) in detail["audio_path"]

    def test_unknown_recording(self, rpc):
        for command in ("get_recording", "get_transcripts", "delete_recording", "process"):
            assert error_of(rpc, command, recording_id="ghost")["error_code"] == "NOT_FOUND"

    def test_delete_removes_everything(self, rpc, speech_wav, server):
        recording_id = import_and_process(rpc, speech_wav)
        rpc("tag_recording", recording_id=recording_id, tag="temp")
        result = rpc("delete_recording", recording_id=recording_id)
        assert result["deleted"] is True and result["files_removed"] >= 1
        assert rpc("list_recordings")["total"] == 0 and rpc("list_tags") == []
        assert rpc("search", query="namaste")["items"] == []
        assert list(server.config.raw_audio_dir.iterdir()) == []

    def test_a_recording_that_is_being_processed_cannot_be_deleted(self, make_server, speech_wav):
        asr = BlockingASR()
        _, rpc = make_server(asr=asr)
        recording_id = upload(rpc, speech_wav, process=True)["recording"]["id"]
        assert asr.entered.wait(10)
        assert error_of(rpc, "delete_recording", recording_id=recording_id)["error_code"] == "BUSY"
        asr.release.set()

    def test_tags(self, rpc, speech_wav):
        a = upload(rpc, speech_wav, process=False)["recording"]["id"]
        b = upload(rpc, speech_wav, process=False)["recording"]["id"]
        assert rpc("tag_recording", recording_id=a, tag="work") == {"tags": ["work"]}
        rpc("tag_recording", recording_id=b, tag="work")
        rpc("tag_recording", recording_id=b, tag="बैठक")
        assert rpc("list_tags") == [{"name": "work", "count": 2}, {"name": "बैठक", "count": 1}]
        assert [r["id"] for r in rpc("list_recordings", tag="बैठक")["items"]] == [b]
        assert rpc("untag_recording", recording_id=b, tag="work") == {"tags": ["बैठक"]}
        assert error_of(rpc, "tag_recording", recording_id=a, tag="  ")["error_code"] == "INVALID_ARGUMENT"
        assert error_of(rpc, "tag_recording", recording_id="ghost", tag="x")["error_code"] == "NOT_FOUND"

    def test_statistics(self, rpc, speech_wav):
        import_and_process(rpc, speech_wav)
        stats = rpc("statistics")
        assert stats["total_recordings"] == 1 and stats["total_duration_seconds"] == pytest.approx(57.0, abs=0.1)
        assert stats["language_distribution"] == {"hi": 1} and stats["total_fillers"] == 2
        assert stats["top_words"] and stats["filler_frequency"][0]["text"] == "um"
        assert "free_bytes" in stats["storage"]


class TestSearch:
    def test_hindi_english_and_prefix(self, rpc, speech_wav):
        import_and_process(rpc, speech_wav)
        for query in ("namaste", "nama", "बात", "बात करेंगे", '"aaj"', "NAMASTE"):
            assert rpc("search", query=query)["items"], query

    def test_hindi_does_not_match_a_different_word(self, rpc, speech_wav):
        import_and_process(rpc, speech_wav)
        assert rpc("search", query="बाट")["items"] == []

    def test_results_carry_what_the_ui_needs(self, rpc, speech_wav):
        recording_id = import_and_process(rpc, speech_wav)
        [first, *_] = rpc("search", query="namaste", tier="clean")["items"]
        assert first["recording_id"] == recording_id and first["tier"] == "clean" and "<mark>" in first["snippet"]
        assert "<script" not in first["snippet"]

    def test_filters_and_validation(self, rpc, speech_wav):
        recording_id = import_and_process(rpc, speech_wav)
        rpc("tag_recording", recording_id=recording_id, tag="work")
        assert rpc("search", query="namaste", tag="work")["items"]
        assert rpc("search", query="namaste", tag="other")["items"] == []
        assert {i["tier"] for i in rpc("search", query="namaste", tier="raw")["items"]} == {"raw"}
        assert error_of(rpc, "search", query="x", tier="shiny")["details"]["field"] == "tier"

    def test_pagination(self, rpc, speech_wav):
        for _ in range(3):
            import_and_process(rpc, speech_wav)
        first = rpc("search", query="namaste", limit=4)
        assert len(first["items"]) == 4 and first["has_more"] is True
        rest = rpc("search", query="namaste", limit=4, offset=4)
        assert rest["has_more"] is True and len(rest["items"]) == 4
        everything = rpc("search", query="namaste", limit=200)
        assert everything["has_more"] is False and len(everything["items"]) == 9

    @pytest.mark.parametrize(
        "query",
        ["AND", "OR NOT", "*", '"unterminated', "a:b", 'col:"x"', "(((", "NEAR(", "-x", "'; DROP TABLE recordings; --"],
    )
    def test_odd_queries_never_error(self, rpc, speech_wav, query):
        import_and_process(rpc, speech_wav)
        assert rpc("search", query=query)["items"] is not None
        assert rpc("list_recordings")["total"] == 1

    def test_empty_query_is_an_empty_result(self, rpc):
        assert rpc("search", query="")["items"] == [] and rpc("search")["items"] == []


class TestJobs:
    def test_process_and_wait(self, rpc, speech_wav):
        recording_id = upload(rpc, speech_wav, process=False)["recording"]["id"]
        job = rpc("process", recording_id=recording_id, wait=True)["job"]
        assert job["status"] == "done" and job["queue_position"] is None
        assert rpc("get_recording", recording_id=recording_id)["status"] == "done"
        assert [j["id"] for j in rpc("list_jobs")["jobs"]] == [job["id"]]

    def test_starting_the_same_recording_twice_shares_one_job(self, make_server, speech_wav):
        asr = BlockingASR()
        _, rpc = make_server(asr=asr)
        recording_id = upload(rpc, speech_wav, process=False)["recording"]["id"]
        first = rpc("process", recording_id=recording_id)["job"]
        assert asr.entered.wait(10)
        second = rpc("process", recording_id=recording_id)["job"]
        assert first["id"] == second["id"]
        asr.release.set()
        assert rpc.wait_job(first["id"])["status"] == "done"

    def test_progress_and_queue_positions(self, make_server, speech_wav):
        asr = BlockingASR()
        _, rpc = make_server(asr=asr)
        ids = [upload(rpc, speech_wav, process=False)["recording"]["id"] for _ in range(3)]
        jobs = [rpc("process", recording_id=i)["job"] for i in ids]
        assert asr.entered.wait(10)
        positions = [rpc("get_job", job_id=job["id"])["queue_position"] for job in jobs]
        assert positions == [0, 1, 2]
        running = rpc("get_job", job_id=jobs[0]["id"])
        assert running["status"] == "running" and running["stage"] == "transcribing" and 0 < running["progress"] < 0.84
        assert rpc("get_recording", recording_id=ids[1])["status"] == "queued"
        assert rpc("get_recording", recording_id=ids[1])["job"]["id"] == jobs[1]["id"]
        asr.release.set()
        assert all(rpc.wait_job(job["id"])["status"] == "done" for job in jobs)

    def test_cancelling_a_queued_job_puts_the_recording_back(self, make_server, speech_wav):
        asr = BlockingASR()
        _, rpc = make_server(asr=asr)
        a, b = (upload(rpc, speech_wav, process=False)["recording"]["id"] for _ in range(2))
        first = rpc("process", recording_id=a)["job"]
        second = rpc("process", recording_id=b)["job"]
        assert asr.entered.wait(10)
        result = rpc("cancel_job", job_id=second["id"])
        assert result["cancelled"] is True and result["job"]["status"] == "cancelled"
        assert rpc("get_recording", recording_id=b)["status"] == "recorded"
        asr.release.set()
        assert rpc.wait_job(first["id"])["status"] == "done"

    def test_cancelling_a_running_job(self, make_server, speech_wav):
        asr = BlockingASR()
        _, rpc = make_server(asr=asr)
        recording_id = upload(rpc, speech_wav, process=False)["recording"]["id"]
        job = rpc("process", recording_id=recording_id)["job"]
        assert asr.entered.wait(10)
        assert rpc("cancel_job", job_id=job["id"])["cancelled"] is True
        asr.release.set()
        assert rpc.wait_job(job["id"])["status"] == "cancelled"
        assert rpc("get_recording", recording_id=recording_id)["status"] == "recorded"

    def test_unknown_job(self, rpc):
        assert error_of(rpc, "get_job", job_id="j_404")["error_code"] == "NOT_FOUND"
        assert error_of(rpc, "cancel_job", job_id="j_404")["error_code"] == "NOT_FOUND"

    def test_a_failing_job_is_reported_and_the_recording_marked_failed(self, make_server, speech_wav):
        class Exploding(FakeWindowASR):
            def transcribe_array(self, *args, **kwargs):
                from engine.errors import SylvaError, SylvaErrorCode

                raise SylvaError(
                    SylvaErrorCode.OUT_OF_MEMORY, "ran out of memory", {"recommendation": "use_smaller_model"}
                )

        _, rpc = make_server(asr=Exploding())
        recording_id = upload(rpc, speech_wav, process=False)["recording"]["id"]
        job = rpc("process", recording_id=recording_id, wait=True)["job"]
        assert (
            job["status"] == "failed" and job["error_code"] == "OUT_OF_MEMORY" and job["error"] == "ran out of memory"
        )
        recording = rpc("get_recording", recording_id=recording_id)
        assert recording["status"] == "failed" and recording["error"] == "ran out of memory"
        assert rpc("process", recording_id=recording_id, wait=True)["job"]["status"] == "failed"  # retrying is allowed

    def test_a_job_warns_when_the_chosen_language_model_is_not_downloaded(self, rpc, speech_wav):
        rpc("update_settings", settings={"rephrase_model": "qwen2.5-0.5b"})
        recording_id = upload(rpc, speech_wav, process=False)["recording"]["id"]
        job = rpc("process", recording_id=recording_id, wait=True)["job"]
        assert job["status"] == "done" and any("not downloaded" in w for w in job["warnings"])
        assert rpc("get_transcripts", recording_id=recording_id)["transcripts"]["rephrased"]["model_used"] == "polish"

    def test_start_up_marks_interrupted_jobs_as_failed(self, data_root, make_server):
        server, rpc = make_server()
        server.database.add_recording(
            {"id": "stuck", "duration_seconds": 1, "raw_audio_path": "x", "sample_rate": 16000, "status": "processing"}
        )
        server.close()
        _, again = make_server()
        item = again("get_recording", recording_id="stuck")
        assert item["status"] == "failed" and "interrupted" in item["error"]

    def test_start_up_recovers_a_recording_that_was_cut_short(self, data_root, make_server):
        raw = data_root / "audio" / "raw"
        raw.mkdir(parents=True)
        lost = uuid.uuid4()
        with open(raw / f"{lost}.wav", "wb") as handle:  # header written, sizes never patched
            handle.write(
                b"RIFF" + struct.pack("<I", 36) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16)
            )
            handle.write(b"data" + struct.pack("<I", 0) + make_speechlike(4).tobytes())
        _, rpc = make_server()
        item = rpc("get_recording", recording_id=str(lost))
        assert item["duration_seconds"] == pytest.approx(4.0) and item["status"] == "recorded" and item["has_audio"]
        assert any("Recovered" in w for w in rpc("get_info")["warnings"])

    def test_a_damaged_database_is_set_aside_with_a_warning(self, data_root, make_server):
        (data_root / "db").mkdir(parents=True)
        (data_root / "db" / "app.db").write_bytes(b"definitely not sqlite" * 100)
        _, rpc = make_server()
        assert any("damaged" in w for w in rpc("get_info")["warnings"])
        assert rpc("list_recordings")["total"] == 0
        assert list((data_root / "db").glob("app.db.corrupt-*"))


class TestSettings:
    def test_get_settings(self, rpc):
        payload = rpc("get_settings")
        assert set(payload) == {"settings", "choices", "runtime"}
        assert payload["settings"]["model_size"] in payload["choices"]["model_size"]
        assert {"code": "hi", "label": "Hindi"} in payload["choices"]["languages"]
        assert {"memory_saver_active", "model_size_effective", "window_seconds", "total_ram_mb", "warnings"} <= set(
            payload["runtime"]
        )

    def test_update_persists_across_restarts(self, make_server, data_root):
        server, rpc = make_server()
        result = rpc("update_settings", settings={"language": "hi", "beam_size": 2, "memory_saver_mode": True})
        assert result["settings"]["language"] == "hi" and result["runtime"]["window_seconds"] == 240
        server.close()
        _, again = make_server()
        saved = again("get_settings")["settings"]
        assert (saved["language"], saved["beam_size"], saved["memory_saver_mode"]) == ("hi", 2, True)

    def test_validation_names_the_field(self, rpc):
        answer = error_of(rpc, "update_settings", settings={"beam_size": 99})
        assert answer["error_code"] == "INVALID_ARGUMENT" and answer["details"]["field"] == "beam_size"
        assert error_of(rpc, "update_settings", settings={"device": "tpu"})["details"]["field"] == "device"
        assert error_of(rpc, "update_settings", settings={"nonsense": 1})["details"]["field"] == "nonsense"
        assert error_of(rpc, "update_settings", settings=[1])["details"]["field"] == "settings"
        assert error_of(rpc, "update_settings")["details"]["field"] == "settings"

    def test_nothing_changes_when_one_value_is_bad(self, rpc):
        error_of(rpc, "update_settings", settings={"language": "hi", "beam_size": 99})
        assert rpc("get_settings")["settings"]["language"] == ""

    def test_the_last_audio_copy_cannot_be_discarded(self, rpc):
        error_of(rpc, "update_settings", settings={"keep_raw_audio": False, "keep_processed_audio": False})
        assert rpc("update_settings", settings={"keep_raw_audio": False})["settings"]["keep_processed_audio"] is True

    def test_old_settings_from_earlier_versions_are_ignored(self, rpc):
        assert rpc("update_settings", settings={"denoising": True})["settings"]["model_size"]

    def test_new_settings_apply_to_the_next_job(self, rpc, speech_wav, fake_asr):
        rpc("update_settings", settings={"language": "en", "initial_prompt": "Sylva"})
        recording_id = upload(rpc, speech_wav, process=False)["recording"]["id"]
        rpc("process", recording_id=recording_id, wait=True)
        assert fake_asr.calls[0]["language"] == "en" and fake_asr.calls[0]["prompt"] == "Sylva"


class TestModels:
    def test_listing(self, rpc, fake_whisper):
        models = rpc("list_models")
        names = [m["name"] for m in models]
        assert names[:5] == ["tiny", "base", "small", "medium", "large-v3"] and "qwen2.5-0.5b" in names
        small = next(m for m in models if m["name"] == "small")
        assert small["selected"] and not small["installed"] and small["kind"] == "asr" and small["size_mb"] == 485

    def test_download_and_delete(self, rpc, fake_whisper):
        job = rpc("download_model", name="tiny")["job"]
        assert job["type"] == "download_model" and job["model"] == "tiny"
        assert rpc.wait_job(job["id"])["status"] == "done"
        assert next(m for m in rpc("list_models") if m["name"] == "tiny")["installed"] is True
        removed = rpc("delete_model", name="tiny")
        assert removed["deleted"] is True and removed["freed_bytes"] > 0
        assert next(m for m in rpc("list_models") if m["name"] == "tiny")["installed"] is False

    def test_a_download_in_progress_is_shared(self, make_server, fake_whisper, monkeypatch):
        release, entered = threading.Event(), threading.Event()
        original = fake_whisper.utils.download_model

        def slow(*args, **kwargs):
            entered.set()
            release.wait(10)
            return original(*args, **kwargs)

        monkeypatch.setattr(fake_whisper.utils, "download_model", slow)
        _, rpc = make_server()
        first = rpc("download_model", name="tiny")["job"]
        assert entered.wait(5), "the download never started"
        second = rpc("download_model", name="tiny")["job"]
        assert first["id"] == second["id"]
        assert error_of(rpc, "delete_model", name="tiny")["error_code"] == "BUSY"
        cancel = rpc("cancel_job", job_id=first["id"])
        assert cancel["cancelled"] is False and "cannot be interrupted" in cancel["reason"]
        release.set()
        assert rpc.wait_job(first["id"])["status"] == "done"

    def test_a_download_that_has_not_started_can_be_cancelled(self, make_server, fake_whisper, monkeypatch):
        release, entered = threading.Event(), threading.Event()
        original = fake_whisper.utils.download_model

        def slow(*args, **kwargs):
            entered.set()
            release.wait(10)
            return original(*args, **kwargs)

        monkeypatch.setattr(fake_whisper.utils, "download_model", slow)
        _, rpc = make_server()
        running = rpc("download_model", name="tiny")["job"]
        assert entered.wait(5)
        waiting = rpc("download_model", name="base")["job"]
        assert waiting["status"] == "queued" and waiting["queue_position"] >= 1
        cancel = rpc("cancel_job", job_id=waiting["id"])
        assert cancel["cancelled"] is True and cancel["job"]["status"] == "cancelled"
        release.set()
        assert rpc.wait_job(running["id"])["status"] == "done"
        assert rpc.wait_job(waiting["id"])["status"] == "cancelled"
        names = {m["name"]: m for m in rpc("list_models")}
        assert names["tiny"]["installed"] is True and names["base"]["installed"] is False

    def test_download_failures_are_reported_on_the_job(self, rpc, fake_whisper, monkeypatch):
        monkeypatch.setattr(
            fake_whisper.utils, "download_model", lambda *a, **k: (_ for _ in ()).throw(ConnectionError("offline"))
        )
        job = rpc.wait_job(rpc("download_model", name="tiny")["job"]["id"])
        assert job["status"] == "failed" and job["error_code"] == "MODEL_DOWNLOAD_FAILED" and "internet" in job["error"]

    def test_unknown_models(self, rpc):
        assert error_of(rpc, "download_model", name="gpt-17")["error_code"] == "NOT_FOUND"
        assert error_of(rpc, "delete_model", name="gpt-17")["error_code"] == "NOT_FOUND"
        assert error_of(rpc, "download_model")["details"]["field"] == "name"

    def test_models_cannot_be_deleted_while_a_job_runs(self, make_server, speech_wav, fake_whisper):
        asr = BlockingASR()
        server, rpc = make_server(asr=asr)
        install_fake_model(server.config.models_dir, "tiny")
        recording_id = upload(rpc, speech_wav, process=False)["recording"]["id"]
        rpc("process", recording_id=recording_id)
        assert asr.entered.wait(10)
        assert error_of(rpc, "delete_model", name="tiny")["error_code"] == "BUSY"
        asr.release.set()


class TestBackups:
    def test_database_backup_and_listing(self, rpc, speech_wav):
        import_and_process(rpc, speech_wav)
        result = rpc("backup", label="before trip")
        assert result["mode"] == "database" and Path(result["db_path"]).is_file()
        [item] = rpc("list_backups")
        assert item["kind"] == "database" and item["size_bytes"] > 0 and "before-trip" in item["name"]

    def test_full_backup_includes_audio(self, rpc, speech_wav):
        import_and_process(rpc, speech_wav)
        result = rpc("backup", mode="full")
        assert result["mode"] == "full" and result["audio_files_total"] == 1 and result["audio_files_copied"] == 1
        assert rpc("list_backups")[0]["kind"] == "full"

    def test_invalid_mode(self, rpc):
        assert error_of(rpc, "backup", mode="everything")["details"]["field"] == "mode"

    def test_restore_brings_back_deleted_recordings_and_their_audio(self, rpc, speech_wav, server):
        recording_id = import_and_process(rpc, speech_wav)
        backup = rpc("backup", mode="full")
        name = Path(backup["db_path"]).name
        rpc("delete_recording", recording_id=recording_id)
        assert rpc("list_recordings")["total"] == 0
        result = rpc("restore_backup", name=name)
        assert result["restored"] == name and result["recordings"] == 1 and result["audio_files_restored"] == 1
        assert Path(result["safety_backup"]).is_file()
        assert rpc("get_recording", recording_id=recording_id)["has_audio"] is True
        assert rpc("search", query="namaste")["items"]

    def test_restore_keeps_this_computers_settings(self, rpc, speech_wav):
        rpc("update_settings", settings={"language": "en"})
        name = Path(rpc("backup")["db_path"]).name
        rpc("update_settings", settings={"language": "hi"})
        rpc("restore_backup", name=name)
        assert rpc("get_settings")["settings"]["language"] == "hi"

    def test_restore_refuses_files_that_are_not_backups(self, rpc, tmp_path, server):
        assert error_of(rpc, "restore_backup", name="nothing.db")["error_code"] == "NOT_FOUND"
        outside = tmp_path / "outside.db"
        outside.write_bytes(b"x")
        assert error_of(rpc, "restore_backup", name=str(outside))["error_code"] == "NOT_FOUND"
        fake = server.config.backups_dir / "sylva_backup_fake.db"
        fake.write_bytes(b"not a database" * 100)
        assert error_of(rpc, "restore_backup", name=fake.name)["error_code"] == "BACKUP_FAILED"
        assert rpc("get_info")["warnings"] is not None  # the server is still healthy

    def test_restore_waits_for_running_work(self, make_server, speech_wav):
        asr = BlockingASR()
        _, rpc = make_server(asr=asr)
        name = Path(rpc("backup")["db_path"]).name
        recording_id = upload(rpc, speech_wav, process=False)["recording"]["id"]
        rpc("process", recording_id=recording_id)
        assert asr.entered.wait(10)
        assert error_of(rpc, "restore_backup", name=name)["error_code"] == "BUSY"
        asr.release.set()

    def test_restore_is_refused_while_recording(self, rpc, fake_sounddevice):
        name = Path(rpc("backup")["db_path"]).name
        rpc("start_recording")
        assert error_of(rpc, "restore_backup", name=name)["error_code"] == "BUSY"
        rpc("cancel_recording")


class TestServe:
    def run(self, data_root, lines, fake_asr):
        server = IPCServer(data_root, asr=fake_asr)
        stdin = io.BytesIO(("\n".join(lines) + "\n").encode("utf-8"))
        stdout = io.StringIO()
        thread = threading.Thread(target=server.serve, kwargs={"stdin": stdin, "stdout": stdout}, daemon=True)
        thread.start()
        thread.join(20)
        assert not thread.is_alive(), "serve() did not return"
        return [json.loads(line) for line in stdout.getvalue().splitlines()]

    def test_ready_event_then_one_reply_per_request(self, data_root, fake_asr):
        out = self.run(data_root, [json.dumps({"id": i, "command": "ping"}) for i in range(1, 6)], fake_asr)
        assert out[0] == {"event": "ready", "version": "0.2.0", "protocol": 2, "pid": out[0]["pid"]}
        assert sorted(r["id"] for r in out[1:]) == [1, 2, 3, 4, 5] and all(r["ok"] for r in out[1:])

    def test_shutdown_is_answered_and_stops_the_loop(self, data_root, fake_asr):
        out = self.run(data_root, [json.dumps({"id": 1, "command": "shutdown"})], fake_asr)
        assert out[1] == {"id": 1, "ok": True, "result": {"stopping": True}}

    def test_garbage_and_blank_lines_do_not_stop_the_server(self, data_root, fake_asr):
        out = self.run(data_root, ["", "}{", json.dumps({"id": 7, "command": "ping"}), "   "], fake_asr)
        replies = {r["id"]: r for r in out[1:]}
        assert len(out) == 3, "blank lines must be ignored, garbage answered exactly once"
        assert replies[None]["ok"] is False and replies[None]["error_code"] == "INVALID_ARGUMENT"
        assert replies[7]["ok"] is True and replies[7]["result"]["status"] == "pong"

    def test_a_runaway_line_is_dropped_and_the_next_request_still_works(self, data_root, fake_asr, monkeypatch):
        monkeypatch.setattr(ipc_server, "MAX_LINE_BYTES", 1000)
        runaway = json.dumps({"id": 1, "command": "ping", "junk": "x" * 5000})
        out = self.run(data_root, [runaway, json.dumps({"id": 2, "command": "ping"})], fake_asr)
        replies = {r["id"]: r for r in out[1:]}
        assert len(out) == 3 and 1 not in replies
        assert replies[None]["ok"] is False and replies[None]["error_code"] == "INVALID_ARGUMENT"
        assert replies[None]["details"] == {"max_bytes": 1000}
        assert replies[2]["ok"] is True

    def test_a_line_exactly_at_the_limit_is_accepted(self, data_root, fake_asr, monkeypatch):
        base = json.dumps({"id": 3, "command": "ping", "pad": ""})
        limit = len(base.encode()) + 200
        monkeypatch.setattr(ipc_server, "MAX_LINE_BYTES", limit)
        exact = json.dumps({"id": 3, "command": "ping", "pad": "p" * 200})
        assert len(exact.encode()) == limit
        too_long = json.dumps({"id": 4, "command": "ping", "pad": "p" * 201})
        out = self.run(data_root, [exact, too_long], fake_asr)
        replies = {r["id"]: r for r in out[1:]}
        assert replies[3]["ok"] is True
        assert replies[None]["ok"] is False and 4 not in replies

    def test_close_is_idempotent(self, data_root, fake_asr):
        server = IPCServer(data_root, asr=fake_asr)
        server.close()
        server.close()

    def test_a_recording_in_progress_survives_shutdown_as_a_recoverable_file(
        self, data_root, fake_asr, fake_sounddevice
    ):
        server = IPCServer(data_root, asr=fake_asr)
        rpc = Rpc(server)
        try:
            started = rpc("start_recording")
            # Recovery requires one second of written audio. Callback timing varies on CI.
            deadline = time.monotonic() + 5
            while True:
                status = rpc("recording_status")
                assert status["active"] and "error" not in status, status
                if status["elapsed_seconds"] >= 1.0:
                    break
                assert time.monotonic() < deadline, f"Too little audio for recovery: {status}"
                time.sleep(0.01)
        finally:
            server.close()
        assert (data_root / "audio" / "raw" / f"{started['id']}.wav").stat().st_size > 1000
        again = IPCServer(data_root, asr=fake_asr)
        try:
            assert Rpc(again)("get_recording", recording_id=started["id"])["status"] == "recorded"
        finally:
            again.close()
