"""Keep heavy libraries unloaded until they're needed.
Each test uses a fresh interpreter so earlier imports don't affect the results.
"""

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from engine.config import Config
from engine.models import ModelManager
from tests.helpers import REPOS, install_fake_model

ROOT = Path(__file__).resolve().parents[1]
HEAVY = (
    "faster_whisper",
    "ctranslate2",
    "huggingface_hub",
    "av",
    "llama_cpp",
    "sounddevice",
    "tokenizers",
    "httpx",
    "ssl",
)


def loaded_after(script: str, tmp_path: Path) -> list[str]:
    """Run ``script`` in a clean interpreter; it prints a JSON list of the heavy modules that got loaded."""
    code = textwrap.dedent(f"""
        import json, sys
        from pathlib import Path
        root = Path({str(tmp_path / "data")!r})
        {textwrap.indent(textwrap.dedent(script), "        ").lstrip()}
        print(json.dumps(sorted(m for m in {HEAVY!r} if m in sys.modules)))
        """)
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=120,
        env={
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": str(ROOT / "engine"),
            "HOME": str(tmp_path),
            "SYLVA_DATA_ROOT": str(tmp_path / "data"),
            "APPDATA": os.environ.get("APPDATA", ""),
            "USERPROFILE": os.environ.get("USERPROFILE", ""),
        },
        cwd=tmp_path,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


class TestNothingHeavyAtStartUp:
    def test_importing_the_engine_and_creating_the_server(self, tmp_path):
        loaded = loaded_after(
            """
            from engine.ipc_server import IPCServer
            server = IPCServer(root, asr=object())
            server.close()
            """,
            tmp_path,
        )
        assert loaded == [], f"loaded too early: {loaded}"

    def test_the_questions_the_app_asks_while_it_opens(self, tmp_path):
        loaded = loaded_after(
            """
            import json as j
            from engine.ipc_server import IPCServer
            server = IPCServer(root, asr=object())
            for command in ("ping", "get_info", "get_settings", "list_models", "list_recordings", "statistics",
                            "list_tags", "list_backups", "storage_stats", "list_jobs", "recording_status"):
                answer = j.loads(server.handle_request(j.dumps({"id": 1, "command": command})))
                assert answer["ok"], (command, answer)
            answer = j.loads(server.handle_request(j.dumps({"id": 2, "command": "update_settings", "params": {"settings": {"language": "hi", "memory_saver_mode": True}}})))
            assert answer["ok"], answer
            server.close()
            """,
            tmp_path,
        )
        assert loaded == [], f"loaded while the app was only asking questions: {loaded}"

    def test_saving_an_import_does_not_load_them_either_until_processing(self, tmp_path):
        loaded = loaded_after(
            """
            import json as j, wave, base64
            from engine.ipc_server import IPCServer
            wav = root.parent / "a.wav"
            with wave.open(str(wav), "wb") as h:
                h.setnchannels(1); h.setsampwidth(2); h.setframerate(16000); h.writeframes(b"\\0\\0" * 16000 * 2)
            server = IPCServer(root, asr=object())
            ask = lambda command, **p: j.loads(server.handle_request(j.dumps({"id": 1, "command": command, "params": p})))
            begin = ask("import_audio_begin", filename="a.wav", size=wav.stat().st_size)["result"]
            ask("import_audio_chunk", upload_id=begin["upload_id"], data=base64.b64encode(wav.read_bytes()).decode())
            done = ask("import_audio_finish", upload_id=begin["upload_id"], process=False)
            assert done["ok"], done
            server.close()
            """,
            tmp_path,
        )
        assert loaded == [], f"loaded while only saving audio: {loaded}"


class TestLookingForModelsReadsTheFolder:
    def test_model_manager_never_imports_the_whisper_stack(self, tmp_path):
        install_fake_model(tmp_path / "models", "small")
        loaded = loaded_after(
            f"""
            from engine.models import ModelManager
            manager = ModelManager(Path({str(tmp_path / "models")!r}))
            assert manager.installed_asr_names() == ["small"]
            assert [m["installed"] for m in manager.list_models() if m["kind"] == "asr"] == [False, False, True, False, False]
            assert manager.asr_path("small") and manager.asr_path("tiny") is None
            """,
            tmp_path,
        )
        assert loaded == []

    def test_a_missing_model_is_reported_without_loading_it_either(self, tmp_path):
        loaded = loaded_after(
            """
            from engine.errors import SylvaError
            from engine.models import ModelManager
            from engine.asr.engine import ASREngine
            from engine.config import Config
            config = Config(root)
            engine = ASREngine(models=ModelManager(config.models_dir))
            engine.configure(config, ModelManager(config.models_dir))
            try:
                engine.resolve_model()
            except SylvaError as error:
                assert error.code.value == "MODEL_MISSING"
            else:
                raise SystemExit("expected MODEL_MISSING")
            """,
            tmp_path,
        )
        assert loaded == []


class TestSnapshotLookup:
    """The Hugging Face cache layout, read without Hugging Face."""

    @pytest.fixture
    def manager(self, tmp_path):
        return ModelManager(Config(tmp_path / "data").models_dir)

    def folder(self, manager, name="small"):
        return manager.asr_dir / ("models--" + REPOS[name].replace("/", "--"))

    def snapshot(self, manager, revision, files=("model.bin", "config.json"), name="small"):
        path = self.folder(manager, name) / "snapshots" / revision
        path.mkdir(parents=True, exist_ok=True)
        for file in files:
            (path / file).write_bytes(b"x")
        return path

    def test_nothing_downloaded(self, manager):
        assert manager.asr_path("small") is None and manager.installed_asr_names() == []

    def test_a_complete_snapshot_is_found(self, manager):
        path = self.snapshot(manager, "abc")
        assert manager.asr_path("small") == str(path) and manager.is_asr_installed("small")

    def test_a_half_finished_download_does_not_count(self, manager):
        self.snapshot(manager, "abc", files=("config.json",))
        assert manager.asr_path("small") is None
        self.snapshot(manager, "def", files=("model.bin",))
        assert manager.asr_path("small") is None

    def test_a_dangling_link_does_not_count(self, manager, tmp_path):
        path = self.snapshot(manager, "abc", files=("config.json",))
        try:
            os.symlink(tmp_path / "blob-that-was-never-finished", path / "model.bin")
        except (OSError, NotImplementedError):
            pytest.skip("symbolic links are not available here")
        assert manager.asr_path("small") is None

    def test_the_pinned_revision_wins_then_the_newest_complete_one(self, manager):
        old = self.snapshot(manager, "old")
        os.utime(old, (1_000_000, 1_000_000))
        newer = self.snapshot(manager, "newer")
        pinned = self.snapshot(manager, "pinned")
        os.utime(pinned, (500_000, 500_000))
        assert manager.asr_path("small") == str(newer)
        (self.folder(manager) / "refs").mkdir()
        (self.folder(manager) / "refs" / "main").write_text("pinned\n")
        assert manager.asr_path("small") == str(pinned)
        (pinned / "model.bin").unlink()  # the pinned one is incomplete: fall back
        assert manager.asr_path("small") == str(newer)

    def test_a_repository_id_works_as_a_model_name(self, manager):
        path = self.snapshot(manager, "abc")
        assert manager.asr_path(REPOS["small"]) == str(path)

    def test_a_folder_path_is_used_as_it_is(self, manager, tmp_path):
        mine = tmp_path / "my-converted-model"
        mine.mkdir()
        assert manager.asr_path(str(mine)) == str(mine)

    def test_a_folder_named_like_a_model_in_the_working_directory_is_not_mistaken_for_it(
        self, manager, tmp_path, monkeypatch
    ):
        (tmp_path / "small").mkdir()
        monkeypatch.chdir(tmp_path)
        assert manager.asr_path("small") is None

    def test_without_an_app_folder_the_standard_hub_cache_is_used(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
        manager = ModelManager(None)
        folder = tmp_path / "hub" / ("models--" + REPOS["tiny"].replace("/", "--")) / "snapshots" / "x"
        folder.mkdir(parents=True)
        (folder / "model.bin").write_bytes(b"x")
        (folder / "config.json").write_text("{}")
        assert manager.asr_path("tiny") == str(folder)

    def test_names_only_faster_whisper_knows_are_resolved_through_it(self, manager, fake_whisper):
        fake_whisper.utils._MODELS["tiny.en"] = "Systran/faster-whisper-tiny.en"
        folder = manager.asr_dir / "models--Systran--faster-whisper-tiny.en" / "snapshots" / "abc"
        folder.mkdir(parents=True)
        (folder / "model.bin").write_bytes(b"x")
        (folder / "config.json").write_text("{}")
        assert manager.asr_path("tiny.en") == str(folder)
        assert manager.asr_path("not-a-model") is None

    def test_unknown_names_are_not_models_when_faster_whisper_is_absent(self, manager, no_faster_whisper):
        assert manager.asr_path("tiny.en") is None and manager._asr_repo("tiny.en") is None
        assert manager._asr_repo("small") == REPOS["small"]
