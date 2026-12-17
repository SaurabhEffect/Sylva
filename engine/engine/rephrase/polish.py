"""Format transcripts into readable paragraphs without loading a model."""

from __future__ import annotations
import re
from collections.abc import Iterable
from engine.text import TOKEN_RE, WORD_CLASS, nfc

PARAGRAPH_GAP_S = 2.0
SOFT_PARAGRAPH_CHARS = 450
HARD_PARAGRAPH_CHARS = 900

FUNCTION_WORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "and",
        "but",
        "or",
        "so",
        "if",
        "of",
        "to",
        "in",
        "on",
        "at",
        "by",
        "for",
        "with",
        "as",
        "is",
        "am",
        "are",
        "was",
        "were",
        "be",
        "been",
        "it",
        "its",
        "this",
        "that",
        "i",
        "we",
        "you",
        "he",
        "she",
        "they",
        "me",
        "my",
        "our",
        "your",
        "his",
        "her",
        "their",
        "them",
        "us",
        "main",
        "mein",
        "mai",
        "hum",
        "tum",
        "aap",
        "wo",
        "vo",
        "woh",
        "ye",
        "yeh",
        "toh",
        "to",
        "hai",
        "hain",
        "tha",
        "thi",
        "the",
        "ho",
        "hoon",
        "hun",
        "hu",
        "ki",
        "ka",
        "ke",
        "ko",
        "se",
        "me",
        "par",
        "pe",
        "aur",
        "lekin",
        "kyunki",
        "ki",
        "jo",
        "jab",
        "tab",
        "ab",
        "phir",
        "fir",
        "bhi",
        "hi",
        "na",
        "nahi",
        "nahin",
        "मैं",
        "में",
        "हम",
        "तुम",
        "आप",
        "वो",
        "वह",
        "ये",
        "यह",
        "तो",
        "है",
        "हैं",
        "था",
        "थी",
        "थे",
        "हो",
        "हूँ",
        "हूं",
        "की",
        "का",
        "के",
        "को",
        "से",
        "पर",
        "और",
        "लेकिन",
        "जो",
        "जब",
        "तब",
        "अब",
        "फिर",
        "भी",
        "ही",
        "न",
        "नहीं",
    ]
)
_ABBREVIATIONS = frozenset(
    {
        "e.g",
        "i.e",
        "etc",
        "vs",
        "mr",
        "mrs",
        "ms",
        "dr",
        "no",
        "approx",
        "st",
        "inc",
        "ltd",
        "jr",
        "sr",
    }
)
_STUTTER = re.compile(r"\b(\w)(?:-\1){1,4}-(\1\w+)", re.IGNORECASE | re.UNICODE)
_SPACE_BEFORE = re.compile(r"\s+([,.;:!?।॥])")
_NO_SPACE_AFTER = re.compile(r"([,;:!?।॥])(?=[^\s\d,.;:!?।॥\"')\]])")
_SENTENCE_START = re.compile(r"(^|[.!?]\s+)([a-z])")
_PRONOUN_I = re.compile(r"\bi\b(?=(?:['’](?:m|ll|ve|d)\b)|\s|[,.;:!?]|$)")
_DEVANAGARI = re.compile("[ऀ-ॿ]")
_LATIN = re.compile(r"[A-Za-z]")
_ENDS_IN_WORD = re.compile("[" + WORD_CLASS + "\\)\\]\"'’”]$")


def collapse_repeats(text: str) -> str:
    """Remove stutters and immediate repeats of function words (see module docstring)."""
    text = _STUTTER.sub(r"\2", text)
    out: list[str] = []
    last_end = 0
    previous: str | None = None
    pieces: list[tuple[int, int, str]] = []
    for match in TOKEN_RE.finditer(text):
        pieces.append((match.start(), match.end(), match.group(0)))
    skip_from: list[tuple[int, int]] = []
    for index, (_start, end, token) in enumerate(pieces):
        key = token.casefold()
        if previous == key and (key in FUNCTION_WORDS or len(key) <= 1):
            before = pieces[index - 1][1]
            skip_from.append((before, end))
        previous = key
    for start, end in skip_from:
        out.append(text[last_end:start])
        last_end = end
    out.append(text[last_end:])
    return "".join(out)


def tidy_spacing(text: str) -> str:
    text = nfc(text).replace(" ", " ")
    text = re.sub(r"\s+", " ", text).strip()
    text = _SPACE_BEFORE.sub(r"\1", text)
    text = _NO_SPACE_AFTER.sub(r"\1 ", text)
    return text


def _capitalise_sentences(text: str) -> str:
    def fix(match: re.Match) -> str:
        lead, letter = match.group(1), match.group(2)
        if lead:
            before = text[: match.start(1) + 1]
            word = re.search(r"([A-Za-z.]+)$", before)
            if word and word.group(1).lower().rstrip(".") in _ABBREVIATIONS:
                return match.group(0)
        return lead + letter.upper()

    return _SENTENCE_START.sub(fix, text)


def polish_text(text: str) -> str:
    """Clean one paragraph of transcript text."""
    text = tidy_spacing(collapse_repeats(text))
    if not text:
        return ""
    if _LATIN.search(text):
        text = _PRONOUN_I.sub("I", text)
        text = _capitalise_sentences(text)
    if _ENDS_IN_WORD.search(text):
        last_letter = next((ch for ch in reversed(text) if ch.isalpha()), "")
        text += "।" if _DEVANAGARI.match(last_letter) else "."
    return text


def paragraphs(
    segments: Iterable[dict], gap_seconds: float = PARAGRAPH_GAP_S
) -> list[dict]:
    """Group ``segments`` (``start``/``end`` in seconds, ``text``) into polished paragraph segments."""
    groups: list[list[dict]] = []
    size = 0
    previous: dict | None = None
    for segment in segments:
        text = tidy_spacing(collapse_repeats(segment.get("text", "")))
        if not text:
            continue
        item = {**segment, "text": text}
        new_paragraph = previous is None
        if previous is not None:
            gap = item["start"] - previous["end"]
            ended = previous["text"][-1:] in ".!?।॥"
            if (
                gap >= gap_seconds
                or size >= HARD_PARAGRAPH_CHARS
                or (size >= SOFT_PARAGRAPH_CHARS and ended)
            ):
                new_paragraph = True
        if new_paragraph:
            groups.append([])
            size = 0
        groups[-1].append(item)
        size += len(text) + 1
        previous = item
    result: list[dict] = []
    for group in groups:
        text = polish_text(" ".join(part["text"] for part in group))
        if not text:
            continue
        scores = [
            part["confidence"] for part in group if part.get("confidence") is not None
        ]
        result.append(
            {
                "start": group[0]["start"],
                "end": group[-1]["end"],
                "text": text,
                "confidence": sum(scores) / len(scores) if scores else None,
            }
        )
    return result


def join_paragraphs(paragraph_segments: Iterable[dict]) -> str:
    return "\n\n".join(item["text"] for item in paragraph_segments)
