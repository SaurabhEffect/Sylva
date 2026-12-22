"""Test the engine in a real child process, as the desktop app does.
Check clean JSON-line output, prompt exits on shutdown or closed stdin, and data surviving a hard kill.
"""

import base64
import json
import os
import queue
import struct
import subprocess
import sys
import textwrap
import threading
import time
import uuid
from pathlib import Path

import pytest

from tests.helpers import make_speechlike, write_wav

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.integration


class EngineReplyError(AssertionError):
    pass


class Engine:
    """A running engine process, spoken to the way the shell does."""

    def __init__(self, data_root: Path, argv=None, extra_env=None):
        cwd = data_root.parent / "elsewhere"  # nothing may depend on the working directory
        cwd.mkdir(parents=True, exist_ok=True)
        environment = {
            **os.environ,
            "SYLVA_DATA_ROOT": str(data_root),
            "PYTHONPATH": str(ROOT / "engine"),
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUNBUFFERED": "1",
            "HF_HUB_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
        }
        environment.update(extra_env or {})
        self.data_root = data_root
        self.process = subprocess.Popen(
            argv or [sys.executable, "-m", "engine"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(cwd),
            env=environment,
        )
        self.stdout_raw: list[bytes] = []
        self.stderr_chunks: list[bytes] = []
        self._messages: queue.Queue[dict] = queue.Queue()
        self._by_id: dict = {}
        self._counter = 0
        self.events: list[dict] = []
        threading.Thread(target=self._pump_stdout, daemon=True).start()
        threading.Thread(target=self._pump_stderr, daemon=True).start()
        self.ready = self._next_message(timeout=60)

    def _pump_stdout(self) -> None:
        for line in self.process.stdout:
            self.stdout_raw.append(line)
            try:
                self._messages.put(json.loads(line.decode("utf-8")))
            except ValueError:
                self._messages.put({"__not_json__": line})

    def _pump_stderr(self) -> None:
        for chunk in iter(lambda: self.process.stderr.read1(4096), b""):
            self.stderr_chunks.append(chunk)

    @property
    def stderr(self) -> str:
        return b"".join(self.stderr_chunks).decode("utf-8", "replace")

    def _next_message(self, timeout: float) -> dict:
        try:
            return self._messages.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError(f"the engine said nothing for {timeout} s.\nstderr:\n{self.stderr}") from None

    def send_raw(self, data: bytes) -> None:
        self.process.stdin.write(data)
        self.process.stdin.flush()

    def send(self, message: dict) -> None:
        self.send_raw(json.dumps(message).encode("utf-8") + b"\n")

    def request(self, command: str, **params) -> int:
        self._counter += 1
        self.send({"id": self._counter, "command": command, "params": params})
        return self._counter

    def reply(self, request_id, timeout: float = 30) -> dict:
        deadline = time.monotonic() + timeout
        while request_id not in self._by_id:
            message = self._next_message(max(0.1, deadline - time.monotonic()))
            if "event" in message:
                self.events.append(message)
            else:
                self._by_id.setdefault(message.get("id"), message)
        return self._by_id.pop(request_id)

    def raw(self, command: str, timeout: float = 30, **params) -> dict:
        return self.reply(self.request(command, **params), timeout)

    def __call__(self, command: str, timeout: float = 30, **params):
        answer = self.raw(command, timeout, **params)
        if not answer.get("ok"):
            raise EngineReplyError(f"{command} failed: {answer}")
        return answer["result"]

    # Server lifecycle
    def wait(self, timeout: float = 20) -> int:
        try:
            return self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise AssertionError(f"the engine did not exit within {timeout} s.\nstderr:\n{self.stderr}") from None

    def close_stdin(self) -> None:
        self.process.stdin.close()

    def kill(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(10)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    def upload(self, path: Path, chunk: int = 256 * 1024, **params) -> dict:
        data = Path(path).read_bytes()
        begin = self("import_audio_begin", filename=Path(path).name, size=len(data))
        for index in range(0, len(data), chunk):
            self(
                "import_audio_chunk",
                upload_id=begin["upload_id"],
                data=base64.b64encode(data[index : index + chunk]).decode(),
            )
        return self("import_audio_finish", upload_id=begin["upload_id"], **params)


@pytest.fixture
def start_engine(tmp_path):
    started: list[Engine] = []

    def start(data_root=None, **kwargs) -> Engine:
        engine = Engine(data_root or tmp_path / "data", **kwargs)
        started.append(engine)
        return engine

    yield start
    for engine in started:
        engine.kill()


@pytest.fixture
def speech(tmp_path):
    return write_wav(tmp_path / "talk.wav", make_speechlike(8))


class TestCommandLine:
    def run(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "engine", *args],
            capture_output=True,
            text=True,
            timeout=60,
            env={**os.environ, "PYTHONPATH": str(ROOT / "engine")},
        )

    def test_version(self):
        done = self.run("--version")
        assert done.returncode == 0 and done.stdout.strip() == "sylva-engine 0.2.0 (protocol 2)"

    def test_help_names_the_data_folder_variable(self):
        done = self.run("--help")
        assert done.returncode == 0 and "SYLVA_DATA_ROOT" in done.stdout


class TestLifecycle:
    def test_announces_itself_before_anything_else(self, start_engine):
        engine = start_engine()
        assert engine.ready == {"event": "ready", "version": "0.2.0", "protocol": 2, "pid": engine.process.pid}
        assert engine("ping")["status"] == "pong"

    def test_creates_its_data_folders_and_log_only_inside_the_data_root(self, start_engine, tmp_path):
        engine = start_engine()
        engine("ping")
        engine("shutdown")
        engine.wait()
        top = {entry.name for entry in tmp_path.iterdir()}
        assert top == {"data", "elsewhere"}, "files appeared outside the data folder"
        assert (engine.data_root / "logs").is_dir() and (engine.data_root / "db" / "app.db").is_file()
        assert any((engine.data_root / "logs").iterdir()), "no log file was written"
        assert list((tmp_path / "elsewhere").iterdir()) == []

    def test_shutdown_is_answered_and_exits_with_code_zero(self, start_engine):
        engine = start_engine()
        answer = engine.raw("shutdown")
        assert answer == {"id": 1, "ok": True, "result": {"stopping": True}}
        started = time.monotonic()
        assert engine.wait() == 0
        assert time.monotonic() - started < 10
        assert "Traceback" not in engine.stderr

    def test_a_closed_stdin_means_the_app_is_gone_and_the_engine_leaves(self, start_engine):
        engine = start_engine()
        engine("ping")
        engine.close_stdin()
        assert engine.wait() == 0
        assert "Traceback" not in engine.stderr

    def test_it_can_be_started_again_on_the_same_data_folder(self, start_engine):
        first = start_engine()
        first("update_settings", settings={"model_size": "base"})
        first("shutdown")
        first.wait()
        second = start_engine()
        assert second("get_settings")["settings"]["model_size"] == "base"


class TestWireFormat:
    def test_stdout_carries_only_single_line_ascii_json(self, start_engine, speech):
        engine = start_engine()
        recording = engine.upload(speech)["recording"]["id"]
        engine("tag_recording", recording_id=recording, tag="काम 🎧 ✓")
        assert engine("list_tags")[0]["name"] == "काम 🎧 ✓"
        engine("shutdown")
        engine.wait()
        assert len(engine.stdout_raw) > 5
        for line in engine.stdout_raw:
            assert line.endswith(b"\n") and line.count(b"\n") == 1
            line.decode("ascii")  # raises for anything non-ASCII
            json.loads(line)

    def test_unicode_survives_the_round_trip(self, start_engine, speech):
        engine = start_engine()
        recording = engine.upload(speech)["recording"]["id"]
        for tag in ("मीटिंग नोट्स", "ಕನ್ನಡ", "日本語", "emoji 🎙️", "é"):
            engine("tag_recording", recording_id=recording, tag=tag)
        names = {entry["name"] for entry in engine("list_tags")}
        assert {"मीटिंग नोट्स", "ಕನ್ನಡ", "日本語", "emoji 🎙️"} <= names

    def test_library_output_is_not_mixed_with_the_protocol(self, start_engine):
        """Anything printed by a library or by our own code lands on stderr, never on the protocol stream."""
        script = textwrap.dedent("""
            import sys
            from engine import ipc_server
            original = ipc_server.IPCServer.cmd_ping

            def noisy(self, params):
                print("NOISE ON STDOUT")
                sys.stdout.write("more noise without a newline")
                return original(self, params)

            ipc_server.IPCServer.cmd_ping = noisy
            sys.exit(ipc_server.main([]))
            """)
        engine = start_engine(argv=[sys.executable, "-c", script])
        assert engine("ping")["status"] == "pong"
        engine("shutdown")
        engine.wait()
        assert all(json.loads(line) for line in engine.stdout_raw)
        assert b"NOISE" not in b"".join(engine.stdout_raw)
        assert "NOISE ON STDOUT" in engine.stderr

    def test_many_requests_in_flight_are_all_answered_once(self, start_engine):
        engine = start_engine()
        ids = [engine.request("ping") for _ in range(60)] + [
            engine.request("statistics"),
            engine.request("list_recordings"),
        ]
        answers = [engine.reply(i) for i in ids]
        assert all(a["ok"] for a in answers) and [a["id"] for a in answers] == ids

    def test_junk_does_not_hurt(self, start_engine):
        engine = start_engine()
        engine.send_raw(b'\n   \n}{\n\xff\xfe\xfd not utf-8\n[1, 2, 3]\n"just a string"\n{"id": 99}\n')
        assert engine("ping")["status"] == "pong"
        assert engine.raw("nonsense")["error_code"] == "UNKNOWN_COMMAND"
        assert engine.process.poll() is None

    def test_a_runaway_line_is_refused_and_the_next_request_works(self, start_engine):
        engine = start_engine()
        writer = threading.Thread(
            target=engine.send_raw,
            args=(b'{"id": 5, "command": "ping", "junk": "' + b"x" * (9 * 1024 * 1024) + b'"}\n',),
        )
        writer.start()
        writer.join(30)
        assert not writer.is_alive()
        refusal = engine.reply(None)
        assert (
            refusal["ok"] is False
            and refusal["error_code"] == "INVALID_ARGUMENT"
            and refusal["details"]["max_bytes"] == 8 * 1024 * 1024
        )
        assert engine("ping")["status"] == "pong"
        assert 5 not in engine._by_id


class TestWithoutAModel:
    def test_an_import_is_kept_and_nothing_is_downloaded(self, start_engine, speech):
        engine = start_engine()
        result = engine.upload(speech, process=True)
        assert result["job"] is None
        assert result["recording"]["status"] == "recorded"
        assert result["process_error"]["error_code"] in ("MODEL_MISSING", "NOT_AVAILABLE")
        library = engine("list_recordings")
        assert library["total"] == 1 and library["items"][0]["id"] == result["recording"]["id"]
        downloaded = (
            [p for p in (engine.data_root / "models").rglob("*") if p.is_file()]
            if (engine.data_root / "models").exists()
            else []
        )
        assert downloaded == []

    def test_process_on_demand_explains_what_to_do(self, start_engine, speech):
        engine = start_engine()
        recording = engine.upload(speech)["recording"]["id"]
        answer = engine.raw("process", recording_id=recording)
        assert answer["ok"] is False and answer["error_code"] in ("MODEL_MISSING", "NOT_AVAILABLE")
        assert answer["error"]

    def test_the_model_list_says_nothing_is_installed(self, start_engine):
        engine = start_engine()
        models = engine("list_models")
        assert models and not any(m["installed"] for m in models if m["kind"] == "asr")


class TestHardKill:
    def test_recordings_tags_and_settings_survive_kill_minus_nine(self, start_engine, speech):
        engine = start_engine()
        recording = engine.upload(speech)["recording"]["id"]
        engine("tag_recording", recording_id=recording, tag="before-crash")
        engine("update_settings", settings={"model_size": "base"})
        engine.kill()
        again = start_engine()
        assert again("get_recording", recording_id=recording)["id"] == recording
        assert [t["name"] for t in again("list_tags")] == ["before-crash"]
        assert again("get_settings")["settings"]["model_size"] == "base"
        assert again("list_recordings")["total"] == 1

    def test_a_half_written_upload_is_cleaned_up_after_a_crash(self, start_engine, speech):
        engine = start_engine()
        begin = engine("import_audio_begin", filename="talk.wav", size=100000)
        engine(
            "import_audio_chunk", upload_id=begin["upload_id"], data=base64.b64encode(b"RIFF" + b"\0" * 5000).decode()
        )
        engine.kill()
        again = start_engine()
        assert again("ping")["status"] == "pong"
        leftovers = (
            [p for p in (again.data_root / "tmp" / "uploads").glob("*")]
            if (again.data_root / "tmp" / "uploads").exists()
            else []
        )
        assert leftovers == []
        assert again("list_recordings")["total"] == 0

    def test_a_recording_cut_off_by_a_crash_is_found_again(self, start_engine, tmp_path):
        """Audio on disk without a database row (the app died mid-recording) is re-attached on start."""
        data_root = tmp_path / "data"
        raw = data_root / "audio" / "raw"
        raw.mkdir(parents=True)
        recording_id = str(uuid.uuid4())
        header = (
            b"RIFF"
            + struct.pack("<I", 36)
            + b"WAVEfmt "
            + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16)
            + b"data"
            + struct.pack("<I", 0)
        )
        (raw / f"{recording_id}.wav").write_bytes(header + make_speechlike(3).tobytes())
        engine = start_engine(data_root=data_root)
        recording = engine("get_recording", recording_id=recording_id)
        assert recording["status"] == "recorded" and abs(recording["duration_seconds"] - 3.0) < 0.1
        assert engine("list_recordings")["total"] == 1
