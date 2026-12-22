"""Filler-word, stammer and clean-up rules (English, Hinglish, Devanagari)."""

import pytest

from engine.analysis.filler_detector import clean_segments, detect_fillers, remove_fillers, tidy_text
from engine.analysis.stammer_detector import detect_stammers
from engine.analysis.stopwords import STOP_WORDS


def found(text):
    return [item["text"] for item in detect_fillers(text)]


def cleaned(text):
    return remove_fillers(text, detect_fillers(text))


class TestFillers:
    @pytest.mark.parametrize(
        "text,expected",
        [
            ("Um, I think uh we should go", ["Um", "uh"]),
            ("hmm okay mhm yes", ["hmm", "mhm"]),
            ("ehh ahh erm", ["ehh", "ahh", "erm"]),
            ("Umbrella ummm errand", ["ummm"]),
            ("Basically it works actually", ["Basically", "actually"]),
            ("You know, it is hard", ["You know"]),
            ("It was, like, really good", ["like"]),
            ("matlab I was like ready", ["matlab", "like"]),
            ("toh main jaa raha hoon", ["toh"]),
            ("haan haan theek hai", ["haan", "haan"]),
            ("यानी मैं सही हूँ", ["यानी"]),
            ("उम मैं जा रहा हूँ", ["उम"]),
            ("वो वो चला गया", ["वो", "वो"]),
        ],
    )
    def test_things_that_are_fillers(self, text, expected):
        assert found(text) == expected

    @pytest.mark.parametrize(
        "text",
        [
            "I like tea",
            "I was ready",
            "Do you know the way?",
            "That is what I mean",
            "I mean it works",
            "Main toh jaa raha hoon",
            "uska matlab kya hai",
            "haan theek hai",
            "I would like to know",
            "He looks like his father",
            "Umbrella",
            "",
            "   ",
        ],
    )
    def test_things_that_must_stay(self, text):
        assert found(text) == []
        assert cleaned(text) == text.strip()

    def test_contract_from_the_original_spec(self):
        assert len(detect_fillers("matlab I was like ready")) == 2
        assert detect_fillers("I was ready") == []

    def test_offsets_point_at_the_filler_text(self):
        text = "So um I think you know it works"
        for item in detect_fillers(text):
            assert text[item["start_char"] : item["end_char"]] == item["text"]
            assert item["segment"] is None

    def test_offsets_with_unicode_text(self):
        text = "मैं उम जा रहा हूँ और uh वापस आऊँगा"
        for item in detect_fillers(text):
            assert text[item["start_char"] : item["end_char"]] == item["text"]

    def test_segments_get_their_own_offsets_and_interpolated_times(self):
        segments = [
            {"start": 10.0, "end": 12.0, "text": "hello there"},
            {"start": 20.0, "end": 22.0, "text": "um okay"},
        ]
        [item] = detect_fillers("", segments)
        assert item["segment"] == 1 and item["start_char"] == 0 and item["end_char"] == 2
        assert 20_000 <= item["start_ms"] < item["end_ms"] <= 22_000

    def test_types(self):
        types = {item["text"].lower(): item["type"] for item in detect_fillers("um actually yaani")}
        assert types == {"um": "hesitation", "actually": "discourse", "yaani": "hinglish"}


class TestRemovingFillers:
    @pytest.mark.parametrize(
        "text,expected",
        [
            ("Um, I think uh we should go", "I think we should go"),
            ("We went, um, to the store", "We went, to the store"),
            ("We went um, to the store", "We went to the store"),
            ("I was like, ready to go", "I was ready to go"),
            ("So, um, yeah.", "So, yeah."),
            ("Hello, um", "Hello"),
            ("Hello, um.", "Hello."),
            ("Um. Hello there", "Hello there"),
            ("Hello. Um, there", "Hello. There"),
            ("Umm... hello", "Hello"),
            ("ok um… hello", "ok hello"),
            ("Actually, I disagree. Basically, no.", "I disagree. No."),
            ("matlab I was like ready", "I was ready"),
            ("उम, मैं जा रहा हूँ।", "मैं जा रहा हूँ।"),
            ("ehh ahh erm", ""),
        ],
    )
    def test_clean_text(self, text, expected):
        assert cleaned(text) == expected

    def test_a_sentence_never_starts_with_punctuation(self):
        for text in ("Um, hello", "Uh. Hi", "um… ok", "Hello. Um, ok", ", um, yes"):
            assert not cleaned(text).startswith((",", ".", ";", ":", "…"))

    def test_tidy_text(self):
        assert tidy_text("a  ,  b") == "a, b"
        assert tidy_text("hello , , world") == "hello, world"
        assert tidy_text(", hello") == "hello"
        assert tidy_text("end ,") == "end"

    def test_clean_segments_drops_empty_ones_and_keeps_timing(self):
        segments = [
            {"start": 0, "end": 1, "text": "um"},
            {"start": 1, "end": 3, "text": "so uh we start", "confidence": -0.2},
        ]
        fillers = detect_fillers("", segments)
        result = clean_segments(segments, fillers)
        assert [s["text"] for s in result] == ["so we start"]
        assert result[0]["start"] == 1 and result[0]["confidence"] == -0.2

    def test_removal_without_offsets_is_a_no_op(self):
        assert remove_fillers("hello", [{"text": "x"}]) == "hello"


class TestStammers:
    @pytest.mark.parametrize(
        "text,expected",
        [
            ("I I think we we should go", ["I I", "we we"]),
            ("very very good", ["very very"]),
            ("dheere dheere chalo", ["dheere dheere"]),
            ("no no no", ["no no no"]),
            ("w-w-what is that", ["w-w-what"]),
            ("b-but I", ["b-but"]),
        ],
    )
    def test_detected(self, text, expected):
        assert [item["text"] for item in detect_stammers(text)] == expected

    @pytest.mark.parametrize("text", ["1 1 1", "this is fine", "well-known fact", "co-op", "x-ray"])
    def test_not_stammers(self, text):
        assert detect_stammers(text) == []

    def test_every_repeat_is_reported_but_function_words_only_are_collapsed_later(self):
        assert detect_stammers("dheere dheere")[0]["type"] == "repetition"

    def test_repetition_across_a_segment_boundary(self):
        segments = [
            {"start": 0.0, "end": 2.0, "text": "main main jaa raha hoon"},
            {"start": 2.2, "end": 3.0, "text": "hoon"},
        ]
        texts = [item["text"] for item in detect_stammers("", segments)]
        assert "main main" in texts and "hoon hoon" in texts

    def test_no_boundary_repetition_after_a_full_stop(self):
        segments = [{"start": 0, "end": 1, "text": "I agree."}, {"start": 1.1, "end": 2, "text": "agree with me"}]
        assert detect_stammers("", segments) == []

    def test_long_pauses_between_segments(self):
        segments = [
            {"start": 0.0, "end": 2.0, "text": "first"},
            {"start": 6.0, "end": 7.0, "text": "second"},
            {"start": 7.1, "end": 8.0, "text": "third"},
        ]
        [pause] = [item for item in detect_stammers("", segments) if item["type"] == "pause"]
        assert (pause["start_ms"], pause["end_ms"]) == (2000, 6000)
        assert pause["start_char"] is None

    def test_very_long_silences_are_not_hesitations(self):
        segments = [
            {"start": 0.0, "end": 2.0, "text": "before the break"},
            {"start": 42.7, "end": 44.0, "text": "after the break"},
        ]
        assert [item for item in detect_stammers("", segments) if item["type"] == "pause"] == []

    def test_pause_threshold_is_configurable(self):
        segments = [{"start": 0, "end": 1, "text": "a"}, {"start": 1.5, "end": 2, "text": "b"}]
        assert detect_stammers("", segments) == []
        assert len(detect_stammers("", segments, pause_threshold_seconds=0.4)) == 1

    def test_results_are_sorted_by_time(self):
        segments = [
            {"start": 0, "end": 2, "text": "I I am here"},
            {"start": 8, "end": 9, "text": "we we go"},
        ]
        starts = [item["start_ms"] for item in detect_stammers("", segments)]
        assert starts == sorted(starts)

    def test_offsets_match_text(self):
        text = "वो वो आ गया और main main hoon"
        for item in detect_stammers(text):
            assert text[item["start_char"] : item["end_char"]].split() == item["text"].split()


class TestStopWords:
    def test_common_words_in_three_scripts(self):
        for word in ("the", "and", "hai", "main", "है", "और"):
            assert word in STOP_WORDS

    def test_content_words_are_kept(self):
        for word in ("recording", "sylva", "मौसम"):
            assert word not in STOP_WORDS
