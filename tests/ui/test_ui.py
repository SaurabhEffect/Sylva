"""The front end, in a real browser, against the real engine (fake speech model, fake microphone).

Skipped when Playwright or its Chromium is not installed:  pip install playwright && playwright install chromium
Set SYLVA_UI_SHOTS=/some/folder to keep a screenshot of every page the tests visit.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect, sync_playwright

from engine.errors import SylvaError, SylvaErrorCode
from engine.ipc_server import IPCServer
from tests.conftest import FakeWindowASR, Rpc, upload
from tests.helpers import make_speechlike, write_wav
from tests.ui.harness import INIT_SCRIPT, Shell

pytestmark = pytest.mark.ui
logger = logging.getLogger(__name__)

expect.set_options(timeout=int(os.environ.get("SYLVA_UI_TIMEOUT", "12000")))
SHOTS = os.environ.get("SYLVA_UI_SHOTS")


# Fixtures
@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as playwright:
        try:
            chromium = playwright.chromium.launch()
        except Exception as error:
            pytest.skip(f"Chromium is not available: {error}")
        yield chromium
        chromium.close()


class ModelGateASR(FakeWindowASR):
    """A speech model that is "not downloaded" until `installed` is set, like a fresh install."""

    def __init__(self):
        super().__init__()
        self.installed = False

    def resolve_model(self):
        if not self.installed:
            raise SylvaError(
                SylvaErrorCode.MODEL_MISSING,
                "The speech model 'small' has not been downloaded yet.",
                {"model": "small", "size_mb": 480},
            )


class App:
    def __init__(self, browser, tmp_path, data_root, asr, *, viewport=None, scheme="light"):
        self.tmp = tmp_path
        self.asr = asr
        self.server = IPCServer(data_root, asr=asr)
        self.rpc = Rpc(self.server)
        self.shell = Shell(self.server, data_root).start()
        self.context = browser.new_context(
            viewport=viewport or {"width": 1100, "height": 760}, color_scheme=scheme, accept_downloads=False
        )
        self.context.add_init_script(INIT_SCRIPT)
        self.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.shell.url)
        self.page = self.context.new_page()
        self.problems: list[str] = []
        self.allowed: list[str] = []
        self.page.on("console", self._console)
        self.page.on("pageerror", lambda error: self.problems.append(f"page error: {error}"))

    def _console(self, message):
        if message.type == "error":
            self.problems.append(f"console error: {message.text}")

    def allow(self, pattern: str) -> None:
        self.allowed.append(pattern)

    def open(self, hash_: str = "#/record") -> None:
        self.page.goto(f"{self.shell.url}/index.html{hash_}")
        expect(self.page.locator("#nav a")).to_have_count(5)
        expect(self.page.locator("main h1")).to_be_visible()

    def go(self, hash_: str) -> None:
        self.page.evaluate("(hash) => { location.hash = hash; }", hash_)

    def shot(self, name: str) -> None:
        if SHOTS:
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=str(Path(SHOTS) / f"{name}.png"), full_page=True)

    def seed(self, text: str, *, name: str = "sample.wav", tags=(), process: bool = True, seconds: float = 8) -> str:
        """Put a finished recording in the library the way the real engine would."""
        safe_name = re.sub(r'[<>:"/\\|?*]', "_", name)
        wav = write_wav(self.tmp / safe_name, make_speechlike(seconds))
        self.asr.text = text
        result = upload(self.rpc, wav, filename=name, process=process)
        if process:
            self.rpc.wait_job(result["job"]["id"])
        for tag in tags:
            self.rpc("tag_recording", recording_id=result["recording"]["id"], tag=tag)
        return result["recording"]["id"]

    def close(self) -> None:
        self.context.close()
        self.shell.stop()
        self.server.close()


def _make_app(browser, tmp_path, data_root, fake_sounddevice, asr=None, **kwargs):
    app = App(browser, tmp_path, data_root, asr or FakeWindowASR(), **kwargs)
    return app


def _finish(request, instance):
    """After a test: keep a picture if it failed, close everything, and fail if the page logged an error."""
    failed = getattr(request.node, "rep_call", None) is not None and request.node.rep_call.failed
    if failed:
        try:
            folder = Path("ui-failures")
            folder.mkdir(exist_ok=True)
            instance.page.screenshot(path=str(folder / f"{request.node.name}.png"), full_page=True)
        except Exception:
            logger.debug("Could not save a screenshot for the failed test", exc_info=True)
    problems = [p for p in instance.problems if not any(re.search(pattern, p) for pattern in instance.allowed)]
    instance.close()
    if not failed:
        assert not problems, "the page logged errors:\n" + "\n".join(problems)


@pytest.fixture
def app(request, browser, tmp_path, data_root, fake_sounddevice):
    instance = _make_app(browser, tmp_path, data_root, fake_sounddevice)
    yield instance
    _finish(request, instance)


@pytest.fixture
def gated_app(request, browser, tmp_path, data_root, fake_sounddevice, monkeypatch):
    from engine import deps

    real = deps.available
    # the engine checks that faster-whisper is installed before it looks for the model files
    monkeypatch.setattr(deps, "available", lambda name: True if name == "faster_whisper" else real(name))
    instance = _make_app(browser, tmp_path, data_root, fake_sounddevice, asr=ModelGateASR())
    yield instance
    _finish(request, instance)


def poll(page, script, arg=None, timeout=10.0):
    """Wait until a JS function (given as source, e.g. "() => ...") returns something truthy.

    ``page.wait_for_function`` compiles a string with eval(), which the app's Content-Security-Policy forbids.
    """
    deadline = time.monotonic() + timeout
    while True:
        value = page.evaluate(script, arg)
        if value:
            return value
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for: {script}")
        page.wait_for_timeout(50)


# Shell and navigation
def test_every_page_opens_without_errors_and_moves_focus_to_its_heading(app):
    app.seed("namaste dosto", tags=["work"])
    app.open("#/record")
    expect(app.page.locator("#nav a[aria-current=page]")).to_have_text("Record")
    for link, heading in [("History", "History"), ("Statistics", "Statistics"), ("Settings", "Settings")]:
        app.page.locator("#nav a", has_text=link).click()
        expect(app.page.locator("main h1")).to_have_text(heading)
        expect(app.page.locator("#nav a[aria-current=page]")).to_have_text(link)
        expect(app.page.locator("main h1")).to_be_focused()
        assert app.page.title() == f"{heading} · Sylva"
        app.shot(f"page-{heading.lower()}")
    app.page.locator("#nav a", has_text="Search").click()
    expect(app.page.locator("main h1")).to_have_text("Search")
    expect(app.page.locator("#search-input")).to_be_focused()  # the page that wants typing keeps focus


def test_the_slash_key_opens_search_from_anywhere(app):
    app.open("#/history")
    app.page.locator("main h1").click()
    app.page.keyboard.press("/")
    expect(app.page.locator("main h1")).to_have_text("Search")
    expect(app.page.locator("#search-input")).to_be_focused()
    app.page.keyboard.type("a/b")  # typing a slash in the box must not navigate away
    expect(app.page.locator("#search-input")).to_have_value("a/b")


def test_an_unknown_address_shows_the_record_page(app):
    app.open("#/nothing-here")
    expect(app.page.locator("main h1")).to_have_text("Record")


def test_nothing_outside_the_app_is_loaded(app):
    requested = []
    app.page.on("request", lambda request: requested.append(request.url))
    app.open("#/record")
    for hash_ in ("#/history", "#/search", "#/stats", "#/settings"):
        app.go(hash_)
        app.page.wait_for_load_state("networkidle")
    foreign = [url for url in requested if not url.startswith(app.shell.url) and not url.startswith("data:")]
    assert foreign == []


# Recording and import
def test_record_page_opens_the_three_most_recent_recordings(app):
    for name in ("memo", "lecture", "walk", "interview"):
        app.seed("sample", name=f"{name}.wav", process=False, seconds=1)
    newest = app.rpc("list_recordings", limit=3)["items"]
    app.open("#/record")
    rows = app.page.locator(".recent-row")
    expect(rows.locator("strong")).to_have_text([item["original_name"] for item in newest])
    rows.first.click()
    expect(app.page.locator("main h1")).to_have_text(newest[0]["original_name"])


def test_record_with_the_microphone_then_read_the_transcript(app):
    app.asr.text = "namaste dosto aaj ka topic"
    app.open("#/record")
    expect(app.page.get_by_label("Microphone")).to_contain_text("USB Microphone")
    start = app.page.get_by_role("button", name="Start recording")
    expect(start).to_be_enabled()
    app.page.keyboard.press("Space")  # the shortcut
    stop = app.page.get_by_role("button", name="Stop recording")
    expect(stop).to_be_visible()
    expect(app.page.locator(".recorder-status")).to_contain_text("Recording")
    expect(app.page.locator(".timer")).not_to_have_text("0:00")
    expect(app.page.locator(".level-trace span").first).to_be_visible()
    poll(
        app.page, "() => document.querySelector('.meter-fill').style.transform !== 'scaleX(1.000)'"
    )  # the bar rises as the cover shrinks
    app.shot("record-recording")
    stop.click()
    expect(app.page.locator(".recorder-status")).to_have_text("Saved.")
    expect(app.page.locator(".level-trace span")).to_have_count(0)
    expect(app.page.get_by_text("Transcribed", exact=True)).to_be_visible(timeout=30_000)
    app.shot("record-done")
    app.page.get_by_role("link", name="Open transcript").click()
    expect(app.page.locator(".segment-text").first).to_contain_text("namaste dosto")
    expect(app.page.locator("audio.audio")).to_have_attribute("src", re.compile(r"^/__audio\?path="))


def test_a_recording_can_be_discarded(app):
    app.open("#/record")
    app.page.get_by_role("button", name="Start recording").click()
    expect(app.page.get_by_role("button", name="Stop recording")).to_be_visible()
    app.page.get_by_role("button", name="Discard").click()
    app.page.get_by_role("dialog").get_by_role("button", name="Discard").click()
    expect(app.page.locator(".recorder-status")).to_have_text("Recording discarded.")
    assert app.rpc("list_recordings")["total"] == 0


def test_reloading_the_page_during_a_recording_picks_it_up_again(app):
    app.open("#/record")
    app.page.get_by_role("button", name="Start recording").click()
    expect(app.page.get_by_role("button", name="Stop recording")).to_be_visible()
    app.page.reload()
    expect(app.page.get_by_role("button", name="Stop recording")).to_be_visible()
    app.page.get_by_role("button", name="Stop recording").click()
    expect(app.page.locator(".recorder-status")).to_have_text("Saved.")


def test_import_a_wav_file_in_pieces_and_open_it(app, tmp_path):
    wav = write_wav(tmp_path / "meeting notes.wav", make_speechlike(9))
    app.asr.text = "pehla point yeh hai"
    app.open("#/record")
    app.page.set_input_files("#audio-file", str(wav))
    expect(app.page.get_by_text("Transcribed", exact=True)).to_be_visible(timeout=30_000)
    commands = [c for c, _ in app.shell.calls]
    assert commands.count("import_audio_begin") == 1 and commands.count("import_audio_finish") == 1
    assert commands.count("import_audio_chunk") >= 1
    app.page.get_by_role("link", name="Open transcript").click()
    expect(app.page.locator("main h1")).to_have_text("meeting notes.wav")


def test_a_big_import_is_sent_in_chunks_of_at_most_one_mebibyte(app, tmp_path):
    wav = write_wav(tmp_path / "long.wav", make_speechlike(150))  # ~4.8 MB
    app.open("#/record")
    app.page.set_input_files("#audio-file", str(wav))
    expect(app.page.get_by_text("Transcribed", exact=True)).to_be_visible(timeout=60_000)
    sizes = [len(p["data"]) for p in app.shell.commands("import_audio_chunk")]
    assert len(sizes) >= 5
    assert max(sizes) <= 1_400_000  # 1 MiB of audio is 1,398,104 base64 characters


def test_a_file_that_is_not_audio_is_refused_with_the_engines_reason(app, tmp_path):
    notes = tmp_path / "notes.txt"
    notes.write_text("this is not audio", encoding="utf-8")
    app.open("#/record")
    app.page.set_input_files("#audio-file", str(notes))
    expect(app.page.locator(".toast-error")).to_be_visible()
    assert app.rpc("list_recordings")["total"] == 0
    app.allow("")  # a refused import is an expected, handled failure


def test_an_empty_file_is_refused_before_anything_is_sent(app, tmp_path):
    empty = tmp_path / "empty.wav"
    empty.write_bytes(b"")
    app.open("#/record")
    app.page.set_input_files("#audio-file", str(empty))
    expect(app.page.locator(".toast-error")).to_contain_text("is empty")
    assert app.shell.commands("import_audio_begin") == []


def test_dropping_a_file_on_the_drop_zone_imports_it(app, tmp_path):
    wav = write_wav(tmp_path / "dropped.wav", make_speechlike(4))
    app.open("#/record")
    data = list(wav.read_bytes())
    app.page.evaluate(
        """(bytes) => {
            const file = new File([new Uint8Array(bytes)], "dropped.wav", { type: "audio/wav" });
            const transfer = new DataTransfer();
            transfer.items.add(file);
            const zone = document.querySelector(".dropzone");
            zone.dispatchEvent(new DragEvent("dragover", { dataTransfer: transfer, bubbles: true, cancelable: true }));
            zone.dispatchEvent(new DragEvent("drop", { dataTransfer: transfer, bubbles: true, cancelable: true }));
        }""",
        data,
    )
    expect(app.page.get_by_text("Transcribed", exact=True)).to_be_visible(timeout=30_000)


def test_without_a_speech_model_the_recording_is_kept_and_the_model_can_be_downloaded(gated_app, tmp_path):
    app = gated_app
    wav = write_wav(tmp_path / "first.wav", make_speechlike(5))
    app.asr.text = "pehli baar"

    def fake_download(name, progress=None):
        for step in range(1, 5):
            time.sleep(0.15)
            progress(step / 4, f"Downloading {name}")
        app.asr.installed = True

    app.server.models.download_asr = fake_download
    app.open("#/record")
    app.page.set_input_files("#audio-file", str(wav))
    expect(app.page.get_by_text("Saved. Transcription needs a model first")).to_be_visible()
    download = app.page.get_by_role("button", name=re.compile(r"Download the small model \(about 480 MB\)"))
    expect(download).to_be_visible()
    assert app.shell.commands("download_model") == [], "nothing may be downloaded before the button is pressed"
    app.shot("record-model-missing")
    download.click()
    expect(app.page.get_by_text("Downloading small").first).to_be_visible()
    expect(app.page.get_by_text("Transcribed", exact=True)).to_be_visible(timeout=30_000)
    expect(app.page.get_by_text("pehli baar")).to_be_visible()
    expect(app.page.get_by_role("button", name=re.compile("Download the small model"))).to_have_count(0)
    assert app.shell.commands("download_model") == [{"name": "small"}]
    assert len(app.shell.commands("process")) == 1


def test_a_failed_download_explains_itself_and_can_be_retried(gated_app, tmp_path):
    app = gated_app
    wav = write_wav(tmp_path / "x.wav", make_speechlike(3))

    def failing_download(name, progress=None):
        raise SylvaError(SylvaErrorCode.MODEL_DOWNLOAD_FAILED, "Could not reach huggingface.co.")

    app.server.models.download_asr = failing_download
    app.open("#/record")
    app.page.set_input_files("#audio-file", str(wav))
    app.page.get_by_role("button", name=re.compile("Download the small model")).click()
    expect(app.page.get_by_text("The download failed")).to_be_visible()
    expect(app.page.get_by_text("Could not reach huggingface.co.")).to_be_visible()
    expect(app.page.get_by_text("needs an internet connection")).to_be_visible()
    expect(app.page.get_by_role("button", name=re.compile("Download the small model"))).to_be_enabled()


# History
def test_an_empty_history_invites_a_first_recording(app):
    app.open("#/history")
    expect(app.page.get_by_role("heading", name="No recordings yet")).to_be_visible()
    app.page.get_by_role("link", name="Go to Record").click()
    expect(app.page.locator("main h1")).to_have_text("Record")


def test_history_lists_recordings_and_filters_by_tag(app):
    first = app.seed("pehli recording", name="one.wav", tags=["work"])
    app.seed("doosri recording", name="two.wav", tags=["home"])
    app.seed("teesri recording", name="three.wav", tags=["work", "home"])
    app.open("#/history")
    rows = app.page.locator(".recording-row")
    expect(rows).to_have_count(3)
    expect(app.page.locator(".chip-filter").first).to_be_visible()
    expect(app.page.locator(".day-heading").first).to_have_text("Today")
    app.shot("history")
    app.page.locator(".chip-filter", has_text="work").click()
    expect(rows).to_have_count(2)
    expect(app.page.locator(".chip-filter.active")).to_contain_text("work")
    expect(app.page.locator(".chip-filter[aria-current=true]")).to_have_count(
        1
    )  # a link that is "current", not "pressed"
    assert app.page.locator(".chip-filter[aria-pressed]").count() == 0
    app.page.locator(".chip-filter", has_text="All").click()
    expect(rows).to_have_count(3)
    app.page.locator(".recording-row", has_text="one.wav").click()
    expect(app.page).to_have_url(re.compile(rf"#/recording/{first}"))


def test_history_filters_by_status_and_shows_failures(app, tmp_path):
    app.seed("theek hai", name="good.wav")
    app.seed("", name="waiting.wav", process=False)
    app.open("#/history")
    app.page.get_by_label("Filter by status").select_option("recorded")
    expect(app.page.locator(".recording-row")).to_have_count(1)
    expect(app.page.locator(".recording-row")).to_contain_text("Not transcribed")
    app.page.get_by_label("Filter by status").select_option("done")
    expect(app.page.locator(".recording-row")).to_have_count(1)


def test_a_long_history_is_loaded_a_page_at_a_time(app):
    for index in range(55):
        app.seed("", name=f"r{index:02d}.wav", process=False, seconds=1)
    app.open("#/history")
    expect(app.page.locator(".recording-row")).to_have_count(50)
    app.page.get_by_role("button", name="Show 5 more").click()
    expect(app.page.locator(".recording-row")).to_have_count(55)
    expect(app.page.get_by_role("button", name=re.compile("Show .* more"))).to_have_count(0)


def test_history_shows_progress_while_a_recording_is_being_transcribed_and_updates_itself(app, tmp_path):
    release = threading.Event()
    entered = threading.Event()

    class Slow(FakeWindowASR):
        def transcribe_array(self, *args, **kwargs):
            entered.set()
            assert release.wait(20)
            return super().transcribe_array(*args, **kwargs)

    app.server.asr = Slow()
    wav = write_wav(tmp_path / "slow.wav", make_speechlike(6))
    upload(app.rpc, wav, filename="slow.wav", process=True)
    assert entered.wait(10)
    app.open("#/history")
    row = app.page.locator(".recording-row")
    expect(row.locator(".chip-status-processing")).to_be_visible()
    expect(row.locator("[role=progressbar]")).to_be_visible()
    release.set()
    expect(row.locator(".chip-status-processing")).to_have_count(0, timeout=15_000)
    expect(row.locator(".row-preview")).not_to_contain_text("Working on it")


# Transcript viewer
def test_the_viewer_marks_fillers_and_stammers_on_the_raw_version_only(app):
    recording_id = app.seed("um namaste dosto main main aaj बात करेंगे", name="talk.wav")
    app.open(f"#/recording/{recording_id}?tier=raw")
    expect(app.page.locator("main h1")).to_have_text("talk.wav")
    segment = app.page.locator(".segment-text").first
    expect(segment).to_have_text(re.compile(r"um namaste dosto main main aaj बात करेंगे"))
    expect(segment.locator("mark.hl-filler")).to_have_text("um")
    expect(segment.locator("mark.hl-stammer")).to_have_text("main main")
    app.shot("viewer-raw")
    app.page.get_by_label("Fillers (1)").uncheck()
    expect(segment.locator("mark.hl-filler")).to_have_count(0)
    expect(segment.locator("mark.hl-stammer")).to_have_count(1)
    app.page.get_by_label("Fillers (1)").check()
    app.page.get_by_role("tab", name="Clean").click()
    expect(app.page.locator(".segment-text").first).not_to_contain_text("um ")
    expect(app.page.locator(".segment-text").first).to_contain_text("main main")
    expect(app.page.locator("mark.hl")).to_have_count(0)
    expect(app.page.get_by_text("Filler and stammer marks are shown on the Raw version")).to_be_visible()
    app.page.get_by_role("tab", name="Rephrased").click()
    expect(app.page.locator(".segment-text").first).to_contain_text("Namaste")
    app.shot("viewer-rephrased")


def test_tabs_work_with_the_arrow_keys(app):
    recording_id = app.seed("namaste dosto", name="keys.wav")
    app.open(f"#/recording/{recording_id}?tier=raw")
    app.page.get_by_role("tab", name="Raw").focus()
    app.page.keyboard.press("ArrowRight")
    expect(app.page.get_by_role("tab", name="Clean")).to_have_attribute("aria-selected", "true")
    expect(app.page.get_by_role("tab", name="Clean")).to_be_focused()
    expect(app.page).to_have_url(re.compile(r"\?tier=clean$"))
    app.page.keyboard.press("ArrowLeft")
    app.page.reload()
    expect(app.page.get_by_role("tab", name="Raw")).to_have_attribute("aria-selected", "true")


def test_transcript_text_is_never_interpreted_as_html(app):
    hostile = '<img src=x onerror="window.__pwned = 1"> <script>window.__pwned = 2</script> <b>bold</b> & "quotes"'
    recording_id = app.seed(hostile, name='<i>weird</i> "name".wav')
    app.open(f"#/recording/{recording_id}?tier=raw")
    expect(app.page.locator(".segment-text").first).to_contain_text("<img src=x")
    expect(app.page.locator("main h1")).to_have_text('<i>weird</i> "name".wav')
    assert app.page.locator("main img, main b, main i, main script").count() == 0
    assert app.page.evaluate("() => window.__pwned") is None
    app.go("#/history")
    expect(app.page.locator(".recording-row").first).to_contain_text("<i>weird</i>")
    assert app.page.locator("main img, main b, main i").count() == 0
    app.go("#/search")
    app.page.locator("#search-input").fill("bold")
    expect(app.page.locator(".snippet").first).to_contain_text("<b>")
    assert app.page.locator(".results b, .results img").count() == 0
    assert app.page.evaluate("() => window.__pwned") is None


def test_clicking_a_segment_or_its_time_seeks_the_audio(app):
    recording_id = app.seed("namaste dosto", name="seek.wav")
    app.open(f"#/recording/{recording_id}")
    poll(app.page, "() => document.querySelector('audio').readyState >= 1")
    app.page.locator(".stamp").first.click()
    poll(app.page, "() => document.querySelector('audio').currentTime >= 0.15")
    app.page.evaluate("() => document.querySelector('audio').pause()")


def test_copy_text_puts_the_transcript_on_the_clipboard(app):
    recording_id = app.seed("kuch likha hua hai", name="copy.wav")
    app.open(f"#/recording/{recording_id}?tier=raw")
    app.page.get_by_role("button", name="Copy text").click()
    expect(app.page.locator(".toast", has_text="Copied")).to_be_visible()
    assert "kuch likha hua hai" in app.page.evaluate("() => navigator.clipboard.readText()")


def test_tags_can_be_added_and_removed(app):
    recording_id = app.seed("namaste", name="tags.wav", tags=["work"])
    app.rpc("tag_recording", recording_id=app.seed("doosri", name="other.wav"), tag="personal")
    app.open(f"#/recording/{recording_id}")
    box = app.page.get_by_label("New tag")
    box.fill("meeting")
    box.press("Enter")
    expect(app.page.locator(".chip-tag", has_text="meeting")).to_be_visible()
    expect(box).to_be_focused()
    assert app.rpc("get_recording", recording_id=recording_id)["tags"] == ["meeting", "work"]
    app.page.get_by_role("button", name="Remove the tag work").click()
    expect(app.page.locator(".chip-tag", has_text="work")).to_have_count(0)
    # tags that already exist elsewhere are offered as suggestions
    assert "personal" in app.page.locator("#tag-suggestions option").evaluate_all("els => els.map(e => e.value)")


def test_transcribe_again_asks_first_and_replaces_the_transcript(app):
    recording_id = app.seed("pehla version", name="again.wav")
    app.asr.text = "doosra version"
    app.open(f"#/recording/{recording_id}?tier=raw")
    app.page.get_by_role("button", name="Transcribe again").click()
    expect(app.page.get_by_role("heading", name="Transcribe this recording again?")).to_be_visible()
    app.page.get_by_role("button", name="Cancel").click()
    assert app.shell.commands("process") == []
    app.page.get_by_role("button", name="Transcribe again").click()
    app.page.get_by_role("dialog").get_by_role("button", name="Transcribe again").click()
    expect(app.page.locator(".segment-text").first).to_contain_text("doosra version", timeout=20_000)


def test_delete_asks_first_then_removes_everything(app):
    recording_id = app.seed("hata do", name="bye.wav")
    app.open(f"#/recording/{recording_id}")
    app.page.get_by_role("button", name="Delete recording").click()
    app.page.get_by_role("dialog").get_by_role("button", name="Cancel").click()
    assert app.rpc("list_recordings")["total"] == 1
    app.page.get_by_role("button", name="Delete recording").click()
    app.page.get_by_role("dialog").get_by_role("button", name="Delete").click()
    expect(app.page.locator("main h1")).to_have_text("History")
    expect(app.page.get_by_role("heading", name="No recordings yet")).to_be_visible()
    assert app.rpc("list_recordings")["total"] == 0


def test_a_recording_that_was_never_transcribed_can_be_transcribed_from_its_page(app):
    recording_id = app.seed("", name="later.wav", process=False)
    app.asr.text = "ab transcribe hua"
    app.open(f"#/recording/{recording_id}")
    expect(app.page.get_by_text("Not transcribed yet")).to_be_visible()
    app.page.get_by_role("button", name="Transcribe now").click()
    expect(app.page.locator(".segment-text").first).to_contain_text("ab transcribe hua", timeout=20_000)


def test_a_recording_that_does_not_exist_says_so(app):
    app.open("#/recording/not-a-real-id")
    expect(app.page.get_by_role("heading", name="This recording no longer exists")).to_be_visible()


def test_a_recording_whose_audio_file_is_gone_still_shows_its_transcript(app):
    recording_id = app.seed("sirf text bacha hai", name="gone.wav")
    detail = app.rpc("get_recording", recording_id=recording_id)
    Path(detail["audio_path"]).unlink()
    for key in ("raw_audio_path", "processed_audio_path"):
        if detail.get(key):
            Path(detail[key]).unlink(missing_ok=True)
    app.open(f"#/recording/{recording_id}?tier=raw")
    expect(app.page.locator(".segment-text").first).to_contain_text("sirf text bacha hai")
    expect(app.page.get_by_text("The audio file is not available")).to_be_visible()


# Search
def test_search_finds_hindi_and_english_and_marks_the_match(app):
    app.seed("kal meeting hai office mein", name="a.wav")
    app.seed("मुझे चाय पीनी है", name="b.wav")
    app.open("#/search")
    box = app.page.locator("#search-input")
    expect(app.page.get_by_role("heading", name="Search your recordings")).to_be_visible()
    box.fill("meet")  # the last word matches the start of words
    expect(app.page.locator(".result")).to_have_count(1)
    expect(app.page.locator(".snippet mark").first).to_have_text("meeting")
    app.shot("search")
    box.fill("चाय")
    expect(app.page.locator(".result")).to_have_count(1)
    expect(app.page.locator(".snippet mark").first).to_have_text("चाय")
    box.fill("zzzzqq")
    expect(app.page.get_by_role("heading", name="No matches")).to_be_visible()
    box.fill("")
    expect(app.page.get_by_role("heading", name="Search your recordings")).to_be_visible()


def test_search_shows_each_recording_once_and_links_to_the_matching_version(app):
    recording_id = app.seed("um namaste dosto", name="three tiers.wav")
    app.open("#/search")
    app.page.locator("#search-input").fill("namaste")
    results = app.page.locator(".result")
    expect(results).to_have_count(1)  # raw, clean and rephrased all match, but it is one recording
    chips = results.locator(".chip-filter")
    expect(chips).to_have_count(3)
    chips.filter(has_text="Raw").click()
    expect(app.page).to_have_url(re.compile(rf"#/recording/{recording_id}\?tier=raw"))
    expect(app.page.get_by_role("tab", name="Raw")).to_have_attribute("aria-selected", "true")


def test_only_the_answer_to_the_latest_search_is_shown(app):
    app.seed("alpha beta", name="a.wav")
    app.seed("gamma delta", name="b.wav")
    gate = threading.Event()
    original = app.shell.invoke

    def slow_for_alpha(cmd, args):
        answer = original(cmd, args)  # the engine answers at once; the reply is what arrives late
        if args.get("command") == "search" and args["payload"].get("query") == "alpha":
            assert gate.wait(10)
        return answer

    app.shell.invoke = slow_for_alpha  # type: ignore[method-assign]
    app.open("#/search")
    box = app.page.locator("#search-input")
    box.fill("alpha")
    app.page.wait_for_timeout(500)  # the slow search is now in flight
    box.fill("gamma")
    expect(app.page.locator(".snippet mark").first).to_have_text("gamma")
    gate.set()
    app.page.wait_for_timeout(500)
    expect(app.page.locator(".snippet mark").first).to_have_text("gamma")  # the late "alpha" answer was dropped
    expect(app.page.locator(".result")).to_have_count(1)


def test_search_filters_by_tag_and_version_and_remembers_what_was_typed(app):
    app.seed("project update", name="a.wav", tags=["work"])
    app.seed("project holiday", name="b.wav", tags=["home"])
    app.open("#/search")
    app.page.locator("#search-input").fill("project")
    expect(app.page.locator(".result")).to_have_count(2)
    app.page.get_by_label("Tag").select_option("work")
    expect(app.page.locator(".result")).to_have_count(1)
    app.go("#/history")
    expect(app.page.locator("main h1")).to_have_text("History")
    app.go("#/search")
    expect(app.page.locator("#search-input")).to_have_value("project")
    expect(app.page.get_by_label("Tag")).to_have_value("work")
    expect(app.page.locator(".result")).to_have_count(1)


# Statistics
def test_statistics_start_empty_then_show_the_numbers(app):
    app.open("#/stats")
    expect(app.page.get_by_role("heading", name="Nothing to show yet")).to_be_visible()
    app.seed("um namaste dosto main main aaj", name="one.wav")
    app.seed("um doosri recording", name="two.wav")
    app.page.get_by_role("button", name="Refresh").click()
    expect(app.page.locator(".stat", has_text="Recordings").locator(".stat-value")).to_have_text("2")
    expect(app.page.locator(".stat", has_text="Filler words").locator(".stat-value")).to_have_text("2")
    expect(app.page.locator(".bar-list").first).to_contain_text("um")
    assert app.page.locator(".bars .bar").count() >= 1
    expect(app.page.get_by_text("Disk space")).to_be_visible()
    app.page.get_by_role("button", name="Minutes").click()
    expect(app.page.get_by_role("button", name="Minutes")).to_have_attribute("aria-pressed", "true")
    # Small values remain visible without making one bar dominate.
    assert app.page.locator(".bar").evaluate_all("bars => bars.map(bar => bar.style.height)") == ["100%"]
    assert app.page.locator(".bar").first.bounding_box()["width"] <= 36
    app.page.locator("details summary", has_text="Show as a table").click()
    expect(app.page.locator("table.table tbody tr")).to_have_count(1)
    app.shot("statistics")


# Settings
def test_settings_shortcuts_reach_each_section_below_the_sticky_header(app):
    app.open("#/settings")
    picker = app.page.get_by_label("Jump to settings section")
    for name in ["Models", "Low memory", "Speech to text"]:
        picker.select_option(name)
        heading = app.page.get_by_role("heading", name=name, exact=True)
        expect(heading).to_be_focused()
        expect(heading).to_be_in_viewport()
        header = app.page.locator(".settings-head").bounding_box()
        assert heading.bounding_box()["y"] >= header["y"] + header["height"]


def test_settings_save_as_you_go_and_survive_a_reload(app):
    app.open("#/settings")
    app.page.get_by_label("Language").select_option("hi")
    expect(app.page.locator(".save-line")).to_have_text("All changes are saved.")
    assert app.rpc("get_settings")["settings"]["language"] == "hi"
    app.page.get_by_label("Vocabulary hint").fill("Sylva, Saurabh, Delhi")  # saved by itself after a short pause
    poll(app.page, "() => document.querySelector('.save-line').textContent === 'All changes are saved.'")
    deadline = time.monotonic() + 5
    while app.rpc("get_settings")["settings"]["initial_prompt"] != "Sylva, Saurabh, Delhi":
        assert time.monotonic() < deadline, "the vocabulary hint was never saved"
        app.page.wait_for_timeout(50)
    filler_switch = app.page.get_by_role("switch", name=re.compile("Find filler words"))
    expect(filler_switch).to_be_checked()
    filler_switch.click()
    expect(filler_switch).not_to_be_checked()
    expect(app.page.locator(".save-line")).to_have_text("All changes are saved.")
    assert app.rpc("get_settings")["settings"]["filler_detection"] is False
    app.page.reload()
    expect(app.page.get_by_label("Language")).to_have_value("hi")
    expect(app.page.get_by_label("Vocabulary hint")).to_have_value("Sylva, Saurabh, Delhi")
    expect(app.page.get_by_role("switch", name=re.compile("Find filler words"))).not_to_be_checked()
    app.shot("settings")


def test_a_value_the_engine_refuses_is_explained_and_reverted(app):
    app.open("#/settings")
    app.page.locator("summary", has_text="Advanced").click()
    beam = app.page.get_by_label("Beam size", exact=True)
    beam.fill("99")
    beam.press("Tab")
    expect(app.page.locator(".field-error").filter(has_text="beam")).to_be_visible()
    expect(beam).to_have_value("5")  # back to what is stored
    assert app.rpc("get_settings")["settings"]["beam_size"] == 5
    # both audio copies off is refused, too
    app.page.get_by_role("switch", name=re.compile("Keep the original audio")).uncheck()
    app.page.get_by_role("switch", name=re.compile("Keep the converted audio")).click()
    expect(app.page.locator(".save-line")).to_contain_text("Not saved")
    expect(app.page.get_by_role("switch", name=re.compile("Keep the converted audio"))).to_be_checked()
    app.allow("")


def test_the_low_memory_preset_and_the_hinglish_preset(app):
    app.open("#/settings")
    app.page.get_by_role("button", name="Apply").click()
    expect(app.page.locator(".toast", has_text="Low-memory settings applied")).to_be_visible()
    settings = app.rpc("get_settings")["settings"]
    assert settings["memory_saver_mode"] is True and settings["beam_size"] == 1 and settings["compute_type"] == "int8"
    assert settings["idle_unload_seconds"] == 0
    expect(app.page.get_by_role("switch", name=re.compile("Memory-saver mode"))).to_be_checked()
    expect(app.page.get_by_text("Memory-saver mode", exact=True).first).to_be_visible()
    app.page.get_by_role("button", name="Use this preset").click()
    expect(app.page.locator(".toast", has_text="Hinglish preset applied")).to_be_visible()
    settings = app.rpc("get_settings")["settings"]
    assert settings["language"] == "hi" and "Hinglish" in settings["initial_prompt"]
    app.shot("settings-presets")


def test_models_can_be_listed_and_a_download_is_only_started_by_a_click(app):
    started = []

    def fake_download(name, progress=None):
        started.append(name)
        for step in range(1, 4):
            time.sleep(0.1)
            progress(step / 3, f"Downloading {name}")

    app.server.models.download_asr = fake_download
    app.open("#/settings")
    row = app.page.locator(".model-row", has_text="Whisper tiny")
    expect(row).to_be_visible()
    expect(row.get_by_text("Not downloaded", exact=True)).to_be_visible()
    assert started == []
    row.get_by_role("button", name=re.compile("Download")).click()
    expect(row.get_by_text("Downloading Whisper tiny")).to_be_visible()
    expect(app.page.locator(".toast", has_text="is ready")).to_be_visible(timeout=15_000)
    assert started == ["tiny"]


def test_backups_can_be_made_listed_and_restored(app):
    app.seed("pehle ka text", name="before.wav")
    app.open("#/settings")
    app.page.get_by_label("Name for the next backup").fill("before-trip")
    app.page.get_by_role("button", name="Back up the database").click()
    expect(app.page.locator(".backup-row", has_text="before-trip")).to_be_visible()
    app.seed("baad ka text", name="after.wav")
    assert app.rpc("list_recordings")["total"] == 2
    app.page.locator(".backup-row").get_by_role("button", name="Restore").click()
    app.page.get_by_role("dialog").get_by_role("button", name="Restore").click()
    expect(app.page.locator(".toast", has_text="Restored 1 recordings")).to_be_visible()
    assert app.rpc("list_recordings")["total"] == 1


def test_about_shows_where_the_data_lives_and_the_engine_state(app, data_root):
    app.open("#/settings")
    about = app.page.locator("section[aria-label='About and health']")
    expect(about).to_contain_text(str(data_root))
    expect(about).to_contain_text("Engine process")
    expect(about).to_contain_text("Microphone library")
    expect(about.get_by_role("button", name="Copy diagnostics")).to_be_visible()
    about.get_by_role("button", name="Copy diagnostics").click()
    expect(app.page.locator(".toast", has_text="Diagnostics copied")).to_be_visible()
    copied = json.loads(app.page.evaluate("() => navigator.clipboard.readText()"))
    assert "initial_prompt" not in copied["settings"]


# Engine shutdown
def test_when_the_engine_is_unreachable_a_banner_explains_and_restart_fixes_it(app):
    app.open("#/history")
    app.shell.broken = True
    app.allow("")
    app.go("#/stats")
    banner = app.page.locator("#banner-slot")
    expect(banner).to_contain_text("Sylva's engine is not running")
    expect(banner).to_contain_text("exit code 3")
    banner.locator("summary", has_text="Technical details").click()
    expect(banner).to_contain_text("No module named 'numpy'")
    app.shot("engine-banner")
    banner.get_by_role("button", name="Restart engine").click()
    expect(banner).to_be_empty()
    expect(app.page.locator("main h1")).to_have_text("Statistics")
    assert app.shell.restarts == 1


def test_a_page_without_the_desktop_shell_says_what_is_wrong(browser, tmp_path):
    context = browser.new_context()
    page = context.new_page()
    shell = Shell(IPCServer(tmp_path / "data", asr=FakeWindowASR()), tmp_path / "data").start()
    try:
        page.goto(f"{shell.url}/index.html#/history")  # no init script: there is no window.__TAURI__
        expect(page.locator("#banner-slot")).to_contain_text("Not running inside the Sylva app")
        expect(page.locator("#banner-slot").get_by_role("button")).to_have_count(0)
    finally:
        context.close()
        shell.stop()
        shell.engine.close()


# Layout, themes, and accessibility
@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [760, 1100])
def test_no_page_scrolls_sideways_and_every_page_renders_in_both_themes(
    browser, tmp_path, data_root, fake_sounddevice, scheme, width
):
    instance = _make_app(
        browser, tmp_path, data_root, fake_sounddevice, viewport={"width": width, "height": 800}, scheme=scheme
    )
    try:
        recording_id = instance.seed(
            "um namaste dosto main main aaj बात करेंगे",
            name="a very long file name for a recording that goes on.wav",
            tags=["work"],
        )
        for hash_ in (
            "#/record",
            "#/history",
            f"#/recording/{recording_id}?tier=raw",
            "#/search",
            "#/stats",
            "#/settings",
        ):
            instance.open(hash_)
            instance.page.wait_for_load_state("networkidle")
            assert instance.page.evaluate(
                "() => document.documentElement.scrollWidth <= window.innerWidth + 1"
            ), f"{hash_} at {width}px"
            if width < 900:  # the navigation becomes a slim bar on top, however short the page is
                assert instance.page.locator(".sidebar").bounding_box()["height"] < 90, f"{hash_} at {width}px"
            instance.shot(f"{scheme}-{width}-{hash_.strip('#/').split('/')[0].split('?')[0]}")
    finally:
        problems = list(instance.problems)
        instance.close()
    assert not problems


def test_every_control_has_a_name_and_every_page_has_one_main_and_one_h1(app):
    recording_id = app.seed("um namaste dosto", name="names.wav", tags=["work"])
    script = """() => [...document.querySelectorAll('button, a[href], input, select, textarea, [role=tab], [role=switch]')]
        .filter(el => el.offsetParent !== null || el.type === 'file')
        .filter(el => !(el.classList.contains('offscreen')))
        .filter(el => {
          const labelled = el.getAttribute('aria-label') || el.getAttribute('aria-labelledby');
          const text = (el.textContent || '').trim();
          const byLabel = el.id && document.querySelector(`label[for="${el.id}"]`);
          const wrapped = el.closest('label');
          return !(labelled || text || byLabel || wrapped || el.getAttribute('title'));
        }).map(el => el.outerHTML.slice(0, 120))"""
    for hash_ in ("#/record", "#/history", f"#/recording/{recording_id}", "#/search", "#/stats", "#/settings"):
        app.open(hash_)
        app.page.wait_for_load_state("networkidle")
        assert app.page.evaluate(script) == [], hash_
        assert app.page.locator("main").count() == 1
        assert app.page.locator("h1").count() == 1, hash_


def test_modal_dialogs_trap_focus_and_close_with_escape(app):
    recording_id = app.seed("x", name="dialog.wav")
    app.open(f"#/recording/{recording_id}")
    app.page.get_by_role("button", name="Delete recording").click()
    dialog = app.page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name="Cancel")).to_be_focused()
    app.page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    assert app.rpc("list_recordings")["total"] == 1


def test_reduced_motion_is_respected(browser, tmp_path, data_root, fake_sounddevice):
    instance = _make_app(browser, tmp_path, data_root, fake_sounddevice)
    try:
        instance.page.emulate_media(reduced_motion="reduce")
        instance.open("#/record")
        duration = instance.page.evaluate(
            "() => getComputedStyle(document.querySelector('.record-button')).transitionDuration"
        )
        assert float(duration.rstrip("s")) < 0.01
    finally:
        instance.close()
