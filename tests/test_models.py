"""Model registry and downloads: nothing is fetched unless the user asks."""

import sys
import types
from pathlib import Path

import pytest

from engine import models as models_module
from engine.errors import SylvaError, SylvaErrorCode
from engine.models import ASR_MODELS, LLM_MODELS, ModelManager
from tests.helpers import install_fake_model


@pytest.fixture
def manager(tmp_path):
    return ModelManager(tmp_path / "models")


@pytest.fixture
def fake_hub(monkeypatch):
    module = types.ModuleType("huggingface_hub")
    module.calls = []

    def hf_hub_download(repo_id, filename, local_dir=None, **kwargs):
        module.calls.append((repo_id, filename, local_dir))
        target = Path(local_dir) / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"GGUF" + b"\0" * 2048)
        return str(target)

    module.hf_hub_download = hf_hub_download
    monkeypatch.setitem(sys.modules, "huggingface_hub", module)
    return module


class TestRegistry:
    def test_asr_models_have_what_the_ui_shows(self):
        assert list(ASR_MODELS) == ["tiny", "base", "small", "medium", "large-v3"]
        for info in ASR_MODELS.values():
            assert {"label", "size_mb", "description"} <= set(info)

    def test_llm_models_point_at_real_repositories_and_files(self):
        for key, info in LLM_MODELS.items():
            assert info["repo"].count("/") == 1 and info["file"].endswith(".gguf"), key
            assert info["ram_mb"] > info["size_mb"]

    def test_the_hindi_caveat_is_in_the_small_model_descriptions(self):
        assert "Hindi" in LLM_MODELS["qwen2.5-0.5b"]["description"]
        assert "4 GB" in LLM_MODELS["qwen2.5-1.5b"]["description"]


class TestWhisperModels:
    def test_nothing_is_installed_at_first(self, manager, fake_whisper):
        assert manager.installed_asr_names() == []
        assert manager.asr_path("small") is None
        assert not manager.is_asr_installed("small")

    def test_installed_models_are_listed(self, manager, fake_whisper):
        install_fake_model(manager.models_dir, "tiny")
        install_fake_model(manager.models_dir, "small")
        assert manager.installed_asr_names() == ["tiny", "small"]

    def test_a_half_downloaded_model_does_not_count(self, manager, fake_whisper):
        folder = install_fake_model(manager.models_dir, "base")
        (folder / "model.bin").unlink()
        assert manager.asr_path("base") is None

    def test_a_folder_path_is_accepted_but_a_bare_name_is_never_a_folder(
        self, manager, fake_whisper, tmp_path, monkeypatch
    ):
        mine = tmp_path / "my-model"
        mine.mkdir()
        assert manager.asr_path(str(mine)) == str(mine)
        monkeypatch.chdir(tmp_path)
        (tmp_path / "small").mkdir()  # a folder called "small" in the working directory
        assert manager.asr_path("small") is None

    def test_without_the_package_nothing_can_be_found(self, manager, no_faster_whisper):
        assert manager.asr_path("small") is None
        assert manager.installed_asr_names() == []

    def test_download_only_when_asked(self, manager, fake_whisper):
        path = manager.download_asr("tiny")
        assert fake_whisper.downloads == ["tiny"]
        assert manager.asr_path("tiny") == path

    def test_download_failure_is_explained(self, manager, fake_whisper, monkeypatch):
        def fail(*args, **kwargs):
            raise ConnectionError("Name or service not known")

        monkeypatch.setattr(fake_whisper.utils, "download_model", fail)
        with pytest.raises(SylvaError) as caught:
            manager.download_asr("small")
        assert caught.value.code == SylvaErrorCode.MODEL_DOWNLOAD_FAILED
        assert "internet" in caught.value.message and caught.value.details == {"model": "small"}

    def test_download_without_the_package(self, manager, no_faster_whisper):
        with pytest.raises(SylvaError) as caught:
            manager.download_asr("small")
        assert caught.value.code == SylvaErrorCode.NOT_AVAILABLE

    def test_download_checks_disk_space_first(self, manager, fake_whisper, monkeypatch):
        monkeypatch.setattr(models_module, "free_space_mb", lambda path: 300)
        with pytest.raises(SylvaError) as caught:
            manager.download_asr("medium")
        assert caught.value.code == SylvaErrorCode.DISK_FULL
        assert caught.value.details["needed_mb"] > 1530
        assert fake_whisper.downloads == []

    def test_delete_removes_the_cache_folder_and_reports_the_size(self, manager, fake_whisper):
        install_fake_model(manager.models_dir, "small")
        assert manager.delete("small") >= 1024
        assert manager.asr_path("small") is None
        assert manager.delete("small") == 0  # already gone

    def test_delete_unknown(self, manager, fake_whisper):
        with pytest.raises(SylvaError) as caught:
            manager.delete("gigantic")
        assert caught.value.code == SylvaErrorCode.NOT_FOUND

    def test_delete_never_leaves_the_models_folder(self, manager, fake_whisper, tmp_path):
        precious = tmp_path / "precious"
        precious.mkdir()
        (precious / "file").write_text("keep")
        for hostile in ("../precious", "..", "/", str(precious)):
            try:
                assert manager.delete(hostile) == 0
            except SylvaError:
                pass  # refusing is fine too
            assert (precious / "file").exists()
        assert manager.models_dir.parent.exists()


class TestLanguageModels:
    def test_paths(self, manager):
        assert manager.llm_path("qwen2.5-0.5b") is None
        target = manager.llm_dir / "qwen2.5-0.5b" / LLM_MODELS["qwen2.5-0.5b"]["file"]
        target.parent.mkdir(parents=True)
        target.write_bytes(b"GGUF")
        assert manager.llm_path("qwen2.5-0.5b") == target
        assert manager.is_llm_installed("qwen2.5-0.5b")

    def test_a_file_you_point_at_must_be_a_gguf(self, manager, tmp_path):
        good = tmp_path / "mine.gguf"
        good.write_bytes(b"GGUF")
        other = tmp_path / "mine.bin"
        other.write_bytes(b"x")
        assert manager.llm_path(str(good)) == good
        assert manager.llm_path(str(other)) is None
        assert manager.llm_path("") is None

    def test_download(self, manager, fake_hub):
        path = manager.download_llm("qwen2.5-0.5b")
        assert path.name == "qwen2.5-0.5b-instruct-q4_k_m.gguf"
        assert fake_hub.calls == [("Qwen/Qwen2.5-0.5B-Instruct-GGUF", path.name, str(manager.llm_dir / "qwen2.5-0.5b"))]
        assert manager.is_llm_installed("qwen2.5-0.5b")

    def test_unknown_model(self, manager, fake_hub):
        with pytest.raises(SylvaError) as caught:
            manager.download_llm("gpt-17")
        assert caught.value.code == SylvaErrorCode.NOT_FOUND

    def test_missing_library(self, manager, monkeypatch):
        monkeypatch.setitem(sys.modules, "huggingface_hub", None)
        with pytest.raises(SylvaError) as caught:
            manager.download_llm("qwen2.5-0.5b")
        assert caught.value.code == SylvaErrorCode.NOT_AVAILABLE

    def test_failed_download_is_explained(self, manager, fake_hub, monkeypatch):
        def fail(**kwargs):
            raise OSError("network down")

        monkeypatch.setattr(fake_hub, "hf_hub_download", fail)
        with pytest.raises(SylvaError) as caught:
            manager.download_llm("qwen2.5-0.5b")
        assert caught.value.code == SylvaErrorCode.MODEL_DOWNLOAD_FAILED

    def test_delete(self, manager, fake_hub):
        manager.download_llm("qwen2.5-0.5b")
        assert manager.delete("qwen2.5-0.5b") > 0
        assert not manager.is_llm_installed("qwen2.5-0.5b")


class TestListing:
    def test_listing_marks_installed_selected_and_downloadable(self, manager, fake_whisper, fake_hub):
        install_fake_model(manager.models_dir, "small")
        items = {item["name"]: item for item in manager.list_models(selected_asr="small", selected_llm="qwen2.5-0.5b")}
        assert items["small"]["installed"] and items["small"]["selected"] and items["small"]["kind"] == "asr"
        assert not items["tiny"]["installed"] and not items["tiny"]["selected"]
        assert items["qwen2.5-0.5b"]["selected"] and not items["qwen2.5-0.5b"]["installed"]
        assert all(item["downloadable"] for item in items.values())
        assert items["small"]["ram_mb"] > 0 and items["small"]["size_mb"] == 485

    def test_downloads_are_not_offered_without_the_libraries(self, manager, no_faster_whisper, monkeypatch):
        monkeypatch.setitem(sys.modules, "huggingface_hub", None)
        assert not any(item["downloadable"] for item in manager.list_models())

    def test_listing_never_downloads(self, manager, fake_whisper, fake_hub):
        manager.list_models()
        assert fake_whisper.downloads == [] and fake_hub.calls == []
