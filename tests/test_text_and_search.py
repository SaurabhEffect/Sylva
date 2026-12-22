"""Tests for Unicode word handling and full-text search, including the Hindi issues that prompted them."""

import pytest

from engine.storage.search import _normalise_query, search_transcripts
from engine.text import TOKEN_RE, WORD_RE, fts_tokenize_option, has_word_character


def words(text):
    return [m.group(0) for m in WORD_RE.finditer(text)]


class TestTokenizing:
    def test_devanagari_words_keep_their_vowel_signs(self):
        assert words("मौसम बहुत अच्छा है") == ["मौसम", "बहुत", "अच्छा", "है"]

    def test_combining_marks_are_part_of_the_word(self):
        assert words("हूँ") == ["हूँ"]
        assert words("क्या हाल है?") == ["क्या", "हाल", "है"]

    def test_mixed_scripts_and_punctuation(self):
        assert words("Main office जा raha hoon, ok?") == ["Main", "office", "जा", "raha", "hoon", "ok"]

    def test_apostrophes_and_hyphens_inside_words(self):
        tokens = [m.group(0) for m in TOKEN_RE.finditer("I don't know the follow-up")]
        assert tokens == ["I", "don't", "know", "the", "follow-up"]

    def test_has_word_character(self):
        assert has_word_character("मैं")
        assert not has_word_character("?! ...")

    def test_fts_tokenizer_declares_devanagari_marks(self):
        option = fts_tokenize_option()
        assert option.startswith("unicode61")
        assert "tokenchars" in option


@pytest.fixture
def library(database):
    def add(recording_id, text, tier="clean"):
        database.add_recording({"id": recording_id, "raw_audio_path": f"{recording_id}.wav", "duration_seconds": 5})
        database.add_transcript(recording_id, text, [], "test", "hi", tier)

    add("r1", "आज मौसम बहुत अच्छा है")
    add("r2", "मैं घर जा रहा हूँ")
    add("r3", "the weather is sunny today, main office ja raha hoon")
    return database


def found(database, query, **kwargs):
    return {row["recording_id"] for row in search_transcripts(database.connection, query, **kwargs)}


class TestHindiSearch:
    def test_finds_exact_hindi_word(self, library):
        assert found(library, "मौसम") == {"r1"}

    def test_does_not_match_when_a_vowel_sign_differs(self, library):
        # The default FTS5 tokenizer splits at vowel signs, so "मीसम" used to match "मौसम".
        assert found(library, "मीसम") == set()

    def test_chandrabindu_words_do_not_collide(self, library):
        assert found(library, "हूँ") == {"r2"}
        assert found(library, "हू") == {"r2"}  # prefix search while typing

    def test_prefix_search_while_typing(self, library):
        assert found(library, "weath") == {"r3"}
        assert found(library, "मौ") == {"r1"}

    def test_mixed_hinglish_query(self, library):
        assert found(library, "office ja") == {"r3"}

    def test_snippet_is_html_safe_and_highlighted(self, library):
        rows = search_transcripts(library.connection, "मौसम")
        assert "<mark>मौसम</mark>" in rows[0]["snippet"]
        library.add_recording({"id": "r4", "raw_audio_path": "r4.wav", "duration_seconds": 1})
        library.add_transcript("r4", "<script>alert(1)</script> weather", [], "test", "en", "clean")
        snippet = search_transcripts(library.connection, "weather")[0]["snippet"]
        assert "<script>" not in snippet
        assert "&lt;script&gt;" in snippet


class TestQueryNormalisation:
    @pytest.mark.parametrize(
        "query",
        ["AND", 'NOT "', "a OR", "-minus", "col:umn", '"unbalanced', "(paren", "*", "weather*", "NEAR(a b)", "\\", "'"],
    )
    def test_operator_like_input_never_raises(self, library, query):
        search_transcripts(library.connection, query)  # must not raise

    def test_empty_queries_return_nothing(self, library):
        assert search_transcripts(library.connection, "") == []
        assert search_transcripts(library.connection, "   ") == []
        assert search_transcripts(library.connection, "?!") == []

    def test_normaliser_quotes_every_word(self):
        assert _normalise_query("sunny today") == '"sunny" "today"*'

    def test_phrase_search(self, library):
        assert found(library, '"main office"') == {"r3"}
        assert found(library, '"office main"') == set()


class TestFilters:
    def test_tier_filter(self, database):
        database.add_recording({"id": "t1", "raw_audio_path": "t1.wav", "duration_seconds": 1})
        database.add_transcript("t1", "raw words here", [], "m", "en", "raw")
        database.add_transcript("t1", "clean words here", [], "m", "en", "clean")
        tiers = {row["tier"] for row in search_transcripts(database.connection, "words", tier="clean")}
        assert tiers == {"clean"}

    def test_tag_filter(self, database):
        for rid in ("a", "b"):
            database.add_recording({"id": rid, "raw_audio_path": f"{rid}.wav", "duration_seconds": 1})
            database.add_transcript(rid, "shared phrase", [], "m", "en", "clean")
        database.tag_recording("a", "work")
        assert found(database, "shared", tag="work") == {"a"}

    def test_pagination(self, database):
        for index in range(5):
            database.add_recording({"id": f"p{index}", "raw_audio_path": "x.wav", "duration_seconds": 1})
            database.add_transcript(f"p{index}", "common word", [], "m", "en", "clean")
        first = search_transcripts(database.connection, "common", limit=2, offset=0)
        second = search_transcripts(database.connection, "common", limit=2, offset=2)
        assert len(first) == len(second) == 2
        assert {r["recording_id"] for r in first}.isdisjoint({r["recording_id"] for r in second})

    def test_results_are_newest_first(self, database):
        for rid in ("old", "new"):
            database.add_recording({"id": rid, "raw_audio_path": "x.wav", "duration_seconds": 1})
            database.add_transcript(rid, "ordering test", [], "m", "en", "clean")
        assert search_transcripts(database.connection, "ordering")[0]["recording_id"] == "new"


def test_rebuild_search_index_after_corruption(library):
    library.connection.execute("INSERT INTO transcript_search(transcript_search) VALUES('delete-all')")
    library.connection.commit()
    assert found(library, "मौसम") == set()
    library.rebuild_search_index()
    assert found(library, "मौसम") == {"r1"}
