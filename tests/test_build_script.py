"""The build script's own checks (scripts/build.py): they must pass a good engine and fail a bad one clearly."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("sylva_build_script", ROOT / "scripts" / "build.py")
build = importlib.util.module_from_spec(spec)
sys.modules["sylva_build_script"] = build
spec.loader.exec_module(build)


def dev_engine_env():
    return {"PYTHONPATH": os.pathsep.join(filter(None, [str(ROOT / "engine"), os.environ.get("PYTHONPATH")]))}


def test_a_good_engine_passes_the_check():
    report = build.check_engine([sys.executable, "-m", "engine"], env=dev_engine_env())
    assert report["protocol"] == 2 and report["version"]
    assert report["start_seconds"] < 30
    assert set(report["capabilities"]) >= {"transcription", "llm", "recording", "audio_decode"}


def test_something_that_is_not_the_engine_is_refused_with_what_it_printed():
    with pytest.raises(build.BuildError, match="ready message"):
        build.check_engine([sys.executable, "-c", 'print(\'{"event": "hello"}\')'], timeout=20)


def test_an_engine_that_dies_at_start_up_reports_its_exit_code_and_error_output():
    script = "import sys; sys.stderr.write('ImportError: libctranslate2.so not found\\n'); sys.exit(3)"
    with pytest.raises(build.BuildError) as error:
        build.check_engine([sys.executable, "-c", script], timeout=20)
    assert "exit code 3" in str(error.value) and "libctranslate2" in str(error.value)


def test_an_engine_that_prints_garbage_is_refused():
    with pytest.raises(build.BuildError, match="not JSON"):
        build.check_engine([sys.executable, "-c", "print('Traceback (most recent call last):')"], timeout=20)


def test_an_engine_that_says_nothing_is_given_up_on():
    with pytest.raises(build.BuildError, match="said nothing"):
        build.check_engine([sys.executable, "-c", "import time; time.sleep(30)"], timeout=1)


def test_components_that_work_from_source_must_work_in_the_build():
    expected = {
        "faster-whisper": {"ok": True},
        "ctranslate2": {"ok": True},
        "sounddevice": {"ok": None, "error": "not installed"},
        "llama-cpp-python": {"ok": True},
    }
    built = {"faster-whisper": {"ok": True}, "ctranslate2": {"ok": False, "error": "OSError: libgomp.so.1 missing"}}
    problems = build.compare_components(expected, built)
    assert len(problems) == 1 and "ctranslate2" in problems[0] and "libgomp" in problems[0]
    # llama.cpp is left out on purpose unless the build asked for it
    assert any("llama-cpp-python" in p for p in build.compare_components(expected, built, with_llm=True))


def test_check_without_a_build_says_how_to_make_one(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(build, "BUNDLE_DIR", tmp_path / "nothing")
    assert build.main(["check"]) == 1
    assert "python scripts/build.py engine" in capsys.readouterr().err


def test_clean_removes_only_its_own_folders(monkeypatch, tmp_path):
    dist, work, other = tmp_path / "dist", tmp_path / "build", tmp_path / "keep"
    for folder in (dist, work, other):
        folder.mkdir()
        (folder / "file").write_text("x")
    monkeypatch.setattr(build, "DIST_DIR", dist)
    monkeypatch.setattr(build, "WORK_DIR", work)
    assert build.main(["clean"]) == 0
    assert not dist.exists() and not work.exists() and (other / "file").exists()


def test_the_spec_and_entry_point_exist_and_the_spec_builds_a_console_folder():
    spec_text = (ROOT / "engine" / "sylva_sidecar.spec").read_text(encoding="utf-8")
    assert (
        "console=True" in spec_text
    ), "the app talks to the engine over stdin/stdout; a windowed program has neither on Windows"
    assert "COLLECT(" in spec_text and "exclude_binaries=True" in spec_text, "one folder, not one self-unpacking file"
    assert "upx=False" in spec_text
    assert (ROOT / "engine" / "sylva_engine_entry.py").is_file()
    assert (ROOT / "engine" / "engine" / "storage" / "schema.sql").is_file()


def test_the_spec_lists_the_engine_modules_by_reading_the_folder():
    """Started from the repository root, importing the package to list it finds the outer folder first."""
    import ast

    tree = ast.parse((ROOT / "engine" / "sylva_sidecar.spec").read_text(encoding="utf-8"))
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "engine_modules")
    scope = {"PACKAGE_DIR": ROOT / "engine" / "engine"}
    exec(compile(ast.Module([function], type_ignores=[]), "sylva_sidecar.spec", "exec"), scope)
    names = scope["engine_modules"]()
    assert {"engine", "engine.config", "engine.ipc_server", "engine.storage.db", "engine.pipeline.windowed"} <= set(
        names
    )
    assert not [name for name in names if name.startswith("engine.engine")]
    on_disk = list((ROOT / "engine" / "engine").rglob("*.py"))
    assert len(names) == len(on_disk), "every module of the package is listed once"


def test_folder_size_counts_a_file_once_however_many_names_it_has(tmp_path):
    big = tmp_path / "big.bin"
    big.write_bytes(b"x" * (2 * 1024 * 1024))
    try:
        (tmp_path / "copy.bin").hardlink_to(big)
        (tmp_path / "link.bin").symlink_to(big)
    except (OSError, NotImplementedError):
        pytest.skip("this file system has no links")
    (tmp_path / "small.txt").write_text("y" * 1024)
    assert build.folder_size_mb(tmp_path) == pytest.approx(2 + 1 / 1024, abs=0.01)


def test_duplicate_library_links_are_dropped_and_nothing_else(tmp_path):
    bundle = tmp_path / "sylva-engine"
    libs = bundle / "_internal" / "av.libs"
    libs.mkdir(parents=True)
    (libs / "libavcodec.so.1").write_bytes(b"code")
    outside = tmp_path / "outside.so"
    outside.write_bytes(b"x")
    (bundle / "_internal" / "plain.txt").write_text("keep")
    try:
        (bundle / "_internal" / "libavcodec.so.1").symlink_to(libs / "libavcodec.so.1")
        (bundle / "_internal" / "libelsewhere.so").symlink_to(outside)  # leaves the bundle: not ours to remove
        (bundle / "_internal" / "folder_link").symlink_to(libs)  # a folder, not a library
    except (OSError, NotImplementedError):
        pytest.skip("this file system has no symbolic links")
    assert build.drop_duplicate_links(bundle) == 1
    assert not (bundle / "_internal" / "libavcodec.so.1").exists()
    assert (libs / "libavcodec.so.1").read_bytes() == b"code", "the real file stays"
    assert (bundle / "_internal" / "libelsewhere.so").is_symlink() and (
        bundle / "_internal" / "folder_link"
    ).is_symlink()
    assert (bundle / "_internal" / "plain.txt").read_text() == "keep"
    assert build.drop_duplicate_links(tmp_path / "missing") == 0
