"""The rephrased tier: rule-based polish and the optional local language model."""

import sys
import types

import pytest

from engine.errors import Cancelled, NotAvailableError, SylvaError, SylvaErrorCode
from engine.rephrase import llm_runner
from engine.rephrase.llm_runner import LocalRephraser, acceptable_rewrite, split_for_model
from engine.rephrase.polish import collapse_repeats, join_paragraphs, paragraphs, polish_text, tidy_spacing


class TestCollapseRepeats:
    @pytest.mark.parametrize(
        "text,expected",
        [
            ("main main jaa raha hoon", "main jaa raha hoon"),
            ("the the cat", "the cat"),
            ("I I think", "I think"),
            ("w-w-what is that", "what is that"),
            ("वो वो चला गया", "वो चला गया"),
            ("so so so then", "so then"),
        ],
    )
    def test_stammers_are_collapsed(self, text, expected):
        assert collapse_repeats(text) == expected

    @pytest.mark.parametrize(
        "text", ["very very good", "dheere dheere chalo", "no no no", "bye bye", "छोटे छोटे बच्चे", "ek ek karke"]
    )
    def test_emphatic_repeats_survive(self, text):
        assert collapse_repeats(text) == text


class TestSpacing:
    @pytest.mark.parametrize(
        "text,expected",
        [
            ("hello ,world", "hello, world"),
            ("a   b\n c", "a b c"),
            ("price is 3,000 rupees", "price is 3,000 rupees"),
            ("सुनो ,यार", "सुनो, यार"),
            ("wait !what", "wait! what"),
            ("यह क्या है ?", "यह क्या है?"),
            ("a b", "a b"),
        ],
    )
    def test_tidy_spacing(self, text, expected):
        assert tidy_spacing(text) == expected

    def test_decomposed_devanagari_is_normalised(self):
        assert tidy_spacing("é") == "é"


class TestPolish:
    @pytest.mark.parametrize(
        "text,expected",
        [
            ("i think i'm ready. it works", "I think I'm ready. It works."),
            ("hello world", "Hello world."),
            ("kya haal hai?", "Kya haal hai?"),
            ("Already done!", "Already done!"),
            ("मैं ठीक हूँ", "मैं ठीक हूँ।"),
            ("मैं ठीक हूं और आप", "मैं ठीक हूं और आप।"),
            ("main theek hoon", "Main theek hoon."),
            ("main bahut khush hoon aur मैं ठीक हूँ", "Main bahut khush hoon aur मैं ठीक हूँ।"),
            ("मैं ठीक हूँ and I am fine", "मैं ठीक हूँ and I am fine."),
            ("use tools e.g. hammers and so on", "Use tools e.g. hammers and so on."),
            ("he said dr. smith is here", "He said dr. smith is here."),
            ("(see below)", "(see below)."),
            ("", ""),
            ("   ", ""),
        ],
    )
    def test_polish_text(self, text, expected):
        assert polish_text(text) == expected

    def test_polish_is_idempotent(self):
        once = polish_text("main main jaa raha hoon aur i i think so")
        assert polish_text(once) == once

    def test_no_capitalisation_of_devanagari_or_digits(self):
        assert polish_text("123 लोग आए") == "123 लोग आए।"


class TestParagraphs:
    def seg(self, start, end, text, confidence=-0.2):
        return {"start": start, "end": end, "text": text, "confidence": confidence}

    def test_pauses_start_new_paragraphs(self):
        result = paragraphs(
            [self.seg(0, 2, "hello there"), self.seg(2.5, 4, "how are you"), self.seg(9, 11, "next topic")]
        )
        assert [p["text"] for p in result] == ["Hello there how are you.", "Next topic."]
        assert (result[0]["start"], result[0]["end"]) == (0, 4)
        assert (result[1]["start"], result[1]["end"]) == (9, 11)

    def test_confidence_is_averaged_and_missing_confidence_is_tolerated(self):
        result = paragraphs([self.seg(0, 1, "a b", -0.2), self.seg(1, 2, "c d", -0.4), self.seg(2, 3, "e", None)])
        assert result[0]["confidence"] == pytest.approx(-0.3)
        assert paragraphs([{"start": 0, "end": 1, "text": "x", "confidence": None}])[0]["confidence"] is None

    def test_empty_segments_are_skipped(self):
        assert paragraphs([self.seg(0, 1, "   "), self.seg(1, 2, "")]) == []
        assert paragraphs([]) == []

    def test_long_runs_are_broken_into_paragraphs_at_sentence_ends(self):
        sentence = "This is a sentence of moderate length that keeps going. "
        segments = [self.seg(i, i + 0.9, sentence.strip()) for i in range(40)]
        result = paragraphs(segments)
        assert len(result) > 1
        assert all(len(p["text"]) <= 1000 for p in result)
        assert all(p["text"].endswith(".") for p in result)

    def test_join(self):
        assert join_paragraphs([{"text": "a."}, {"text": "b."}]) == "a.\n\nb."


@pytest.fixture
def llama(monkeypatch):
    """A fake ``llama_cpp``; set ``llama.replies`` to a function of the paragraph text."""
    module = types.ModuleType("llama_cpp")

    class Llama:
        instances: list = []

        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.prompts: list = []
            Llama.instances.append(self)

        def create_chat_completion(self, messages, **kwargs):
            text = messages[-1]["content"]
            self.prompts.append(text)
            self.last_kwargs = kwargs
            self.system = messages[0]["content"]
            reply = module.replies(text)
            if isinstance(reply, Exception):
                raise reply
            return {"choices": [{"message": {"content": reply}}]}

    module.Llama = Llama
    module.replies = lambda text: text  # echo
    monkeypatch.setitem(sys.modules, "llama_cpp", module)
    return module


@pytest.fixture
def gguf(tmp_path):
    path = tmp_path / "tiny-model.gguf"
    path.write_bytes(b"GGUF")
    return path


def segs(*texts):
    return [{"start": i * 10.0, "end": i * 10.0 + 5, "text": text, "confidence": -0.2} for i, text in enumerate(texts)]


class TestWithoutAModel:
    def test_it_is_just_the_polish(self, llama):
        rephraser = LocalRephraser()
        result = rephraser.rephrase_segments(segs("main main jaa raha hoon"))
        assert [p["text"] for p in result] == ["Main jaa raha hoon."]
        assert rephraser.model_label == "polish" and not rephraser.loaded
        assert llama.Llama.instances == []

    def test_legacy_string_api(self):
        assert LocalRephraser().rephrase("hello hello\n\nthe the end") == "Hello hello.\n\nThe end."


class TestWithAModel:
    def test_paragraphs_are_rewritten(self, llama, gguf):
        llama.replies = lambda text: "Here is the rewritten text:\n" + text.replace("Hello", "Hello,")
        rephraser = LocalRephraser(gguf, n_threads=2)
        result = rephraser.rephrase_segments(segs("hello there my friend"))
        assert result[0]["text"] == "Hello, there my friend."
        assert rephraser.model_label == "llama.cpp:tiny-model.gguf"
        [instance] = llama.Llama.instances
        assert instance.kwargs["n_threads"] == 2 and instance.kwargs["use_mmap"] is True
        assert instance.kwargs["use_mlock"] is False and instance.kwargs["verbose"] is False
        assert "never translate" in instance.system
        assert instance.last_kwargs["temperature"] < 0.5

    def test_the_model_is_freed_when_done(self, llama, gguf):
        rephraser = LocalRephraser(gguf)
        rephraser.rephrase_segments(segs("hello there my friend"))
        assert not rephraser.loaded

    def test_keep_loaded_reuses_the_model(self, llama, gguf):
        rephraser = LocalRephraser(gguf, keep_loaded=True)
        rephraser.rephrase_segments(segs("hello there my friend"))
        rephraser.rephrase_segments(segs("another sentence here"))
        assert rephraser.loaded and len(llama.Llama.instances) == 1
        rephraser.unload()
        assert not rephraser.loaded

    def test_quotes_around_the_reply_are_removed(self, llama, gguf):
        llama.replies = lambda text: f'"{text}"'
        assert (
            LocalRephraser(gguf).rephrase_segments(segs("hello there my friend"))[0]["text"] == "Hello there my friend."
        )

    @pytest.mark.parametrize(
        "bad_reply",
        [
            "ok",
            "hello there my friend " * 6,
            "नमस्ते मेरे दोस्त कैसे हो आप",
        ],
    )
    def test_unreliable_rewrites_are_discarded_with_a_warning(self, llama, gguf, bad_reply):
        llama.replies = lambda text: bad_reply
        rephraser = LocalRephraser(gguf)
        result = rephraser.rephrase_segments(segs("hello there my friend"))
        assert result[0]["text"] == "Hello there my friend."
        assert any("unreliable" in warning for warning in rephraser.last_warnings)

    def test_numbers_must_survive(self, llama, gguf):
        llama.replies = lambda text: "We paid about two hundred rupees for it today"
        result = LocalRephraser(gguf).rephrase_segments(segs("we paid 250 rupees for it today"))
        assert "250" in result[0]["text"]

    def test_hindi_stays_in_devanagari(self, llama, gguf):
        llama.replies = lambda text: "मैं आज बाज़ार जा रहा हूँ।"
        result = LocalRephraser(gguf).rephrase_segments(segs("मैं आज बाजार जा रहा हूँ"))
        assert result[0]["text"] == "मैं आज बाज़ार जा रहा हूँ।"

    def test_a_flaky_model_never_loses_the_transcript(self, llama, gguf):
        calls = {"n": 0}

        def flaky(text):
            calls["n"] += 1
            return text if calls["n"] == 1 else RuntimeError("llama_decode returned -1")

        llama.replies = flaky
        rephraser = LocalRephraser(gguf)
        result = rephraser.rephrase_segments(
            segs("first paragraph is here", "second paragraph is here", "third paragraph is here")
        )
        assert [p["text"] for p in result] == [
            "First paragraph is here.",
            "Second paragraph is here.",
            "Third paragraph is here.",
        ]
        assert any("failed" in warning for warning in rephraser.last_warnings)
        assert not rephraser.loaded

    def test_cancelling_frees_the_model(self, llama, gguf):
        rephraser = LocalRephraser(gguf)
        with pytest.raises(Cancelled):
            rephraser.rephrase_segments(segs("one two three", "four five six"), cancelled=lambda: True)
        assert not rephraser.loaded

    def test_progress(self, llama, gguf):
        seen = []
        LocalRephraser(gguf).rephrase_segments(
            segs("one two three", "four five six"), progress=lambda f, m: seen.append(f)
        )
        assert seen == [0.0, 0.5]

    def test_missing_model_file(self, llama, tmp_path):
        with pytest.raises(SylvaError) as caught:
            LocalRephraser(tmp_path / "absent.gguf").rephrase_segments(segs("hello there my friend"))
        assert caught.value.code == SylvaErrorCode.MODEL_MISSING

    def test_missing_library(self, gguf, monkeypatch):
        monkeypatch.setitem(sys.modules, "llama_cpp", None)
        with pytest.raises(NotAvailableError) as caught:
            LocalRephraser(gguf).rephrase_segments(segs("hello there my friend"))
        assert caught.value.code == SylvaErrorCode.NOT_AVAILABLE
        assert "rule-based" in caught.value.message

    def test_token_budget_fits_the_context(self, llama, gguf):
        rephraser = LocalRephraser(gguf, n_ctx=2048)
        rephraser.rephrase_segments(segs("word " * 150))
        assert llama.Llama.instances[0].last_kwargs["max_tokens"] < 2048

    def test_legacy_string_api(self, llama, gguf):
        rephraser = LocalRephraser(gguf)
        assert (
            rephraser.rephrase("hello there my friend\n\nsecond one here")
            == "Hello there my friend.\n\nSecond one here."
        )
        assert len(llama.Llama.instances) == 1
        assert not rephraser.loaded


class TestHelpers:
    def test_acceptable_rewrite(self):
        assert acceptable_rewrite("hello there my friend", "Hello there, my friend.")
        assert not acceptable_rewrite("hello there my friend", "")
        assert not acceptable_rewrite("hello there my friend", "  ")
        assert not acceptable_rewrite("I have 12 apples", "I have some apples today")

    def test_split_for_model(self):
        assert split_for_model("short text") == ["short text"]
        text = " ".join(f"Sentence number {i} goes here." for i in range(100))
        pieces = split_for_model(text, limit=200)
        assert all(len(p) <= 200 for p in pieces)
        assert " ".join(pieces) == text

    def test_one_endless_sentence_is_cut_at_spaces(self):
        text = "word " * 500
        pieces = split_for_model(text.strip(), limit=100)
        assert all(len(p) <= 100 for p in pieces)
        assert " ".join(pieces).split() == text.split()

    def test_module_constants_are_sane(self):
        assert llm_runner.MAX_CHUNK_CHARS <= 1200
