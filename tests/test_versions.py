import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def versions() -> dict[str, str]:
    return {
        "src-tauri/tauri.conf.json": json.loads(read("src-tauri/tauri.conf.json"))["version"],
        "src-tauri/Cargo.toml": tomllib.loads(read("src-tauri/Cargo.toml"))["package"]["version"],
        "engine/pyproject.toml": tomllib.loads(read("engine/pyproject.toml"))["project"]["version"],
        "engine/engine/__init__.py": re.search(
            r'^__version__\s*=\s*"([^"]+)"', read("engine/engine/__init__.py"), re.M
        )[1],
    }


def test_every_file_carries_the_same_version():
    found = versions()
    assert len(set(found.values())) == 1, f"the version differs between files: {found}"
