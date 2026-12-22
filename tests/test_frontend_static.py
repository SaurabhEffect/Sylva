"""Static checks that keep frontend content safe and block internet resources."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "src-ui"
SOURCES = sorted((UI / "js").rglob("*.js"))
CONF = json.loads((ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))


def strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(?m)(^|[^:\"'`])//.*$", r"\1", text)


def test_the_front_end_has_sources():
    assert len(SOURCES) >= 10
    assert (UI / "index.html").is_file() and (UI / "style.css").is_file()


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: str(p.relative_to(UI)))
def test_no_code_builds_markup_or_runs_strings(path):
    code = strip_comments(path.read_text(encoding="utf-8"))
    forbidden = [
        r"\.innerHTML\b",
        r"\.outerHTML\b",
        r"insertAdjacentHTML",
        r"document\.write",
        r"\beval\s*\(",
        r"new\s+Function\b",
        r"setTimeout\s*\(\s*[\"'`]",
        r"setInterval\s*\(\s*[\"'`]",
        r"\.srcdoc\b",
        r"createContextualFragment",
        r"DOMParser",
    ]
    for pattern in forbidden:
        assert not re.search(pattern, code), f"{path.name} uses {pattern}"


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: str(p.relative_to(UI)))
def test_no_code_talks_to_the_network_itself(path):
    code = strip_comments(path.read_text(encoding="utf-8"))
    for pattern in (r"\bfetch\s*\(", r"XMLHttpRequest", r"WebSocket", r"EventSource", r"sendBeacon", r"importScripts"):
        assert not re.search(pattern, code), f"{path.name} uses {pattern}: only the Tauri shell may talk to the engine"
    for url in re.findall(r"https?://[^\s\"'`)]+", code):
        assert url == "http://www.w3.org/2000/svg", f"{path.name} mentions {url}"


def test_index_html_has_no_inline_script_style_or_handlers():
    html = (UI / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)", html), "inline <script>"
    assert "<style" not in html, "inline <style>"
    assert not re.search(r"\son[a-z]+\s*=", html), "inline event handler"
    assert not re.search(r"\sstyle\s*=", html), "inline style attribute"
    assert not re.search(r"(src|href)\s*=\s*[\"']https?://", html), "an external resource"
    assert 'type="module"' in html
    assert '<html lang="' in html and '<meta name="viewport"' in html
    assert html.count("<h1") == 0, "each page supplies its own single <h1>"


def test_the_stylesheet_loads_nothing_from_outside():
    css = (UI / "style.css").read_text(encoding="utf-8")
    assert "@import" not in css
    assert not re.search(r"url\(\s*[\"']?(https?:)?//", css)
    assert "@font-face" not in css, "fonts are the system's; nothing to download"


def test_the_csp_forbids_inline_and_remote_code_and_is_the_one_the_tests_use():
    csp = CONF["app"]["security"]["csp"]
    directives = {part.split()[0]: part.split()[1:] for part in (p.strip() for p in csp.split(";")) if part}
    assert directives["default-src"] == ["'self'"]
    assert directives["script-src"] == ["'self'"]
    assert directives["style-src"] == ["'self'"]
    assert directives["object-src"] == ["'none'"]
    assert directives["base-uri"] == ["'none'"]
    for name, sources in directives.items():
        assert "'unsafe-inline'" not in sources and "'unsafe-eval'" not in sources, name
        assert not any(source in ("*", "https:", "http:") for source in sources), name


def test_every_javascript_file_is_a_module_that_index_html_can_reach():
    html = (UI / "index.html").read_text(encoding="utf-8")
    assert 'src="js/main.js"' in html
    imported = set()
    for path in SOURCES:
        for target in re.findall(r"""(?:from\s+|import\s*\(\s*)["'](\.[^"']+)["']""", path.read_text(encoding="utf-8")):
            imported.add((path.parent / target).resolve())
    for path in SOURCES:
        assert path.name == "main.js" or path.resolve() in imported, f"{path.relative_to(UI)} is never imported"
    for target in imported:
        assert target.is_file(), f"import of a missing file: {target}"


def test_the_app_window_is_only_given_the_permissions_it_uses():
    capability = json.loads((ROOT / "src-tauri" / "capabilities" / "default.json").read_text(encoding="utf-8"))
    permissions = [p if isinstance(p, str) else p["identifier"] for p in capability["permissions"]]
    assert capability["windows"] == ["main"]
    assert not any(p.startswith(("fs:", "shell:", "http:", "opener:", "process:")) for p in permissions), permissions
