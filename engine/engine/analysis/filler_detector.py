"""Filler-word detection for English, Hinglish and Devanagari."""

from __future__ import annotations
import re
from dataclasses import dataclass
from engine.text import TOKEN_RE

TYPE_HESITATION = "hesitation"
TYPE_DISCOURSE = "discourse"
TYPE_HINGLISH = "hinglish"
_HESITATION_RE = re.compile(
    r"^(?:u+m+|u+h+|u+hm+|e+r+m*|e+h+|a+h+|h+m+|m+h?m+|mhm)$", re.IGNORECASE
)
_DEVANAGARI_HESITATIONS = frozenset({"उम", "उम्", "अम्", "हम्म", "ऊँ", "ऊं"})
_SIMPLE_DISCOURSE = frozenset({"basically", "actually"})
_HINGLISH_ALWAYS = frozenset({"yaani", "yani", "yaanii", "यानी", "यानि"})
_HINGLISH_CLAUSE_INITIAL = frozenset({"toh", "तो"})  # only at the start of a clause
_HINGLISH_REPEATED = frozenset(
    {
        "haan",
        "haa",
        "हाँ",
        "हां",
        "acha",
        "accha",
        "achha",
        "अच्छा",
        "vo",
        "wo",
        "woh",
        "वो",
        "वह",
    }
)
_MATLAB = frozenset({"matlab", "मतलब"})
_MATLAB_NOUN_LEFT = frozenset(
    {
        "ka",
        "ke",
        "ki",
        "iska",
        "uska",
        "iske",
        "uske",
        "isse",
        "ye",
        "yeh",
        "is",
        "us",
        "kya",
        "इसका",
        "उसका",
        "का",
        "के",
        "की",
        "ये",
        "यह",
        "इस",
        "उस",
        "क्या",
    }
)
_MATLAB_NOUN_RIGHT = frozenset(
    {"hai", "hain", "nahi", "nahin", "kya", "है", "हैं", "नहीं", "क्या", "tha", "था"}
)

_PHRASES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("kehne", "ka", "matlab"), TYPE_HINGLISH),
    (("kya", "kehte", "hain"), TYPE_HINGLISH),
    (("kya", "kahen"), TYPE_HINGLISH),
    (("you", "know"), TYPE_DISCOURSE),
    (("i", "mean"), TYPE_DISCOURSE),
    (("sort", "of"), TYPE_DISCOURSE),
    (("kind", "of"), TYPE_DISCOURSE),
)

_BE = frozenset(
    {
        "is",
        "was",
        "are",
        "were",
        "am",
        "be",
        "been",
        "being",
        "i'm",
        "it's",
        "he's",
        "she's",
        "that's",
        "there's",
        "what's",
        "they're",
        "we're",
        "you're",
        "here's",
        "who's",
    }
)
_CONNECTORS = frozenset(
    {"just", "so", "and", "but", "or", "then", "like", "really", "pretty", "very"}
)
_SUBJECT_PRONOUNS = frozenset({"i", "we", "you", "he", "she", "they", "it"})
_LIKE_VERB_LEFT = frozenset(
    {
        "i",
        "you",
        "we",
        "they",
        "he",
        "she",
        "it",
        "who",
        "would",
        "do",
        "don't",
        "does",
        "doesn't",
        "did",
        "didn't",
        "will",
        "won't",
        "can",
        "can't",
        "could",
        "should",
        "shall",
        "might",
        "may",
        "to",
        "look",
        "looks",
        "looked",
        "looking",
        "feel",
        "feels",
        "felt",
        "feeling",
        "sound",
        "sounds",
        "sounded",
        "seem",
        "seems",
        "seemed",
        "taste",
        "tastes",
        "smell",
        "smells",
        "something",
        "anything",
        "nothing",
        "everything",
        "someone",
        "somebody",
        "anyone",
        "what",
        "i'd",
        "you'd",
        "we'd",
        "they'd",
        "he'd",
        "she'd",
        "i'll",
        "you'll",
        "we'll",
        "they'll",
        "would've",
        "wouldn't",
        "love",
        "loved",
        "hate",
        "enjoy",
        "just",
    }
)
_LIKE_OBJECT_RIGHT = frozenset(
    {
        "this",
        "that",
        "these",
        "those",
        "a",
        "an",
        "the",
        "my",
        "your",
        "his",
        "her",
        "our",
        "their",
        "its",
        "it",
        "him",
        "them",
        "me",
        "us",
        "you",
        "to",
    }
)
_YK_AUX_LEFT = frozenset(
    {
        "do",
        "did",
        "does",
        "if",
        "as",
        "how",
        "what",
        "when",
        "i",
        "we",
        "they",
        "don't",
        "didn't",
        "can",
        "could",
        "would",
        "will",
        "to",
        "let",
        "unless",
        "whether",
        "before",
        "after",
        "who",
        "that",
        "you",
        "he",
        "she",
        "not",
    }
)
_MEAN_AUX_LEFT = frozenset(
    {
        "what",
        "that",
        "if",
        "as",
        "do",
        "does",
        "you",
        "we",
        "they",
        "which",
        "when",
        "this",
        "it",
        "by",
        "not",
        "i",
        "don't",
        "didn't",
        "did",
        "mean",
    }
)
_DET_LEFT = frozenset(
    {
        "a",
        "an",
        "the",
        "this",
        "that",
        "these",
        "those",
        "what",
        "which",
        "some",
        "any",
        "every",
        "each",
        "another",
        "one",
        "same",
        "different",
        "other",
        "my",
        "your",
        "his",
        "her",
        "our",
        "their",
        "no",
        "all",
        "many",
        "various",
        "certain",
        "whatever",
        "such",
        "of",
    }
)
_SUBJECT_LEFT = frozenset(
    {
        "it",
        "i",
        "he",
        "she",
        "we",
        "they",
        "you",
        "just",
        "so",
        "and",
        "but",
        "really",
        "pretty",
    }
)
_PUNCT = ",.;:!?—–-…।॥"


@dataclass(frozen=True)
class _Tok:
    text: str
    start: int
    end: int
    norm: str


def _tokens(text: str) -> list[_Tok]:
    return [
        _Tok(m.group(), m.start(), m.end(), m.group().casefold().replace("’", "'"))
        for m in TOKEN_RE.finditer(text)
    ]


def _gap_has_punct(text: str, start: int, end: int) -> bool:
    return any(ch in _PUNCT for ch in text[start:end])


def _context(
    text: str, toks: list[_Tok], first: int, last: int
) -> tuple[str | None, str | None, bool, bool]:
    """(previous word, next word, punctuation/start before, punctuation/end after)."""
    prev = toks[first - 1] if first > 0 else None
    nxt = toks[last + 1] if last + 1 < len(toks) else None
    left_p = prev is None or _gap_has_punct(text, prev.end, toks[first].start)
    right_p = nxt is None or _gap_has_punct(text, toks[last].end, nxt.start)
    if prev is None:
        left_p = True
    if nxt is None and _gap_has_punct(text, toks[last].end, len(text)):
        right_p = True
    return (prev.norm if prev else None, nxt.norm if nxt else None, left_p, right_p)


def _like_is_filler(
    prev: str | None, nxt: str | None, left_p: bool, right_p: bool
) -> bool:
    if left_p and right_p:
        return True
    if prev in _LIKE_VERB_LEFT:
        return False
    if nxt in _LIKE_OBJECT_RIGHT:
        return False
    if right_p:
        return True
    if prev in _BE or prev in _CONNECTORS:
        return nxt not in _SUBJECT_PRONOUNS
    return bool(left_p and nxt not in _SUBJECT_PRONOUNS)


def _phrase_is_filler(words: tuple[str, ...], prev, nxt, left_p, right_p) -> bool:
    if words == ("you", "know"):
        return (left_p and right_p) or (right_p and prev not in _YK_AUX_LEFT)
    if words == ("i", "mean"):
        return (left_p and right_p) or (right_p and prev not in _MEAN_AUX_LEFT)
    if words in (("kind", "of"), ("sort", "of")):
        if prev in _DET_LEFT:
            return False
        return left_p or right_p or prev is None or prev in _BE or prev in _SUBJECT_LEFT
    return True


def detect_fillers(text: str, segments: list[dict] | None = None) -> list[dict]:
    """Find filler words. See the module docstring for the offset/timing convention."""
    units: list[tuple[int | None, str, dict | None]]
    if segments:
        units = [
            (index, segment.get("text", "") or "", segment)
            for index, segment in enumerate(segments)
        ]
    else:
        units = [(None, text or "", None)]
    results: list[dict] = []
    for index, unit_text, segment in units:
        for first, last, filler_type in _scan(unit_text):
            toks = first[1]
            start_char, end_char = toks[first[0]].start, toks[last].end
            start_ms, end_ms = _span_ms(segment, start_char, end_char, len(unit_text))
            results.append(
                {
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "text": unit_text[start_char:end_char],
                    "type": filler_type,
                    "segment": index,
                    "start_char": start_char,
                    "end_char": end_char,
                }
            )
    return results


def _scan(text: str):
    """Yield ``((first_index, tokens), last_index, type)`` for each filler in ``text``."""
    toks = _tokens(text)
    i = 0
    while i < len(toks):
        norm = toks[i].norm
        matched = False
        for words, phrase_type in _PHRASES:
            j = i + len(words) - 1
            if j >= len(toks) or tuple(t.norm for t in toks[i : j + 1]) != words:
                continue
            if any(
                _gap_has_punct(text, toks[k].end, toks[k + 1].start)
                for k in range(i, j)
            ):
                continue
            prev, nxt, left_p, right_p = _context(text, toks, i, j)
            if _phrase_is_filler(words, prev, nxt, left_p, right_p):
                yield (i, toks), j, phrase_type
                i = j + 1
                matched = True
            break
        if matched:
            continue
        prev, nxt, left_p, right_p = _context(text, toks, i, i)
        filler_type: str | None = None
        if _HESITATION_RE.match(norm) or norm in _DEVANAGARI_HESITATIONS:
            filler_type = TYPE_HESITATION
        elif norm in _SIMPLE_DISCOURSE:
            filler_type = TYPE_DISCOURSE
        elif norm in _HINGLISH_ALWAYS:
            filler_type = TYPE_HINGLISH
        elif norm in _MATLAB:
            if prev not in _MATLAB_NOUN_LEFT and nxt not in _MATLAB_NOUN_RIGHT:
                filler_type = TYPE_HINGLISH
        elif norm in _HINGLISH_CLAUSE_INITIAL:
            if left_p:
                filler_type = TYPE_HINGLISH
        elif norm in _HINGLISH_REPEATED:
            if nxt == norm or prev == norm:
                filler_type = TYPE_HINGLISH
        elif norm == "like" and _like_is_filler(prev, nxt, left_p, right_p):
            filler_type = TYPE_DISCOURSE
        if filler_type:
            yield (i, toks), i, filler_type
        i += 1


def _span_ms(
    segment: dict | None, start_char: int, end_char: int, length: int
) -> tuple[int, int]:
    """Interpolate the time of a character span inside its segment."""
    if not segment:
        return 0, 0
    begin = float(segment.get("start", 0.0))
    duration = max(0.0, float(segment.get("end", begin)) - begin)
    size = max(1, length)
    return (
        int(round((begin + duration * start_char / size) * 1000)),
        int(round((begin + duration * end_char / size) * 1000)),
    )


_SPACE_BEFORE_PUNCT = re.compile(r"\s+([,.;:!?।॥])")
_REPEATED_PUNCT = re.compile(r"([,;:])(?:\s*[,;:])+")
_LEADING_PUNCT = re.compile(r"(^|[.!?।॥]\s+)[,;:]\s*")
_PUNCT_AFTER_STOP = re.compile(r"([.!?।॥])\s*[,;:]+")
_COMMA_BEFORE_STOP = re.compile(r"[,;:]+\s*([.!?।॥])")
_TRAILING_COMMA = re.compile(r"[,;:\s]+$")
_COMMA_AFTER = re.compile(r"\s*[,;:]")
_STOP_AFTER = re.compile(r"\s*[.!?।॥…]+")
_ELLIPSIS_AFTER = re.compile(r"\s*(?:…|\.{3,})")
_STOPS = ".!?।॥"


def tidy_text(text: str) -> str:
    """Fix spacing and punctuation left behind after words were cut out."""
    text = re.sub(r"\s+", " ", text)
    text = _SPACE_BEFORE_PUNCT.sub(r"\1", text)
    text = _REPEATED_PUNCT.sub(r"\1", text)
    text = _PUNCT_AFTER_STOP.sub(r"\1", text)
    text = _COMMA_BEFORE_STOP.sub(r"\1", text)
    text = _LEADING_PUNCT.sub(r"\1", text)
    text = _TRAILING_COMMA.sub("", text)
    return re.sub(r"^[,;:\s]+", "", text).strip()


def _extend_span(text: str, start: int, end: int) -> tuple[int, int]:
    """Take the punctuation that belonged to a filler along with it.
    ``We went um, to the store`` loses the comma (it only set the filler off), while
    ``We went, um, to the store`` keeps one comma and ``Um. Hello`` loses the dot.
    """
    before = text[:start].rstrip()
    last = before[-1:] if before else ""
    trailing_off = _ELLIPSIS_AFTER.match(text, end)
    if trailing_off:  # "um… hello": the ellipsis only marked the hesitation
        return start, trailing_off.end()
    comma = _COMMA_AFTER.match(text, end)
    if comma:
        if last in (",", ";", ":"):
            return start, end
        return start, comma.end()
    stop = _STOP_AFTER.match(text, end)
    if stop and (not before or last in _STOPS):
        return start, stop.end()
    return start, end


def _remove_spans(text: str, spans: list[tuple[int, int]]) -> str:
    for start, end in sorted(spans, reverse=True):
        start, end = _extend_span(text, start, end)
        initial = start == 0 or re.search(r"[.!?।॥]\s*$", text[:start]) is not None
        was_capitalised = text[start : start + 1].isupper()
        text = text[:start] + text[end:]
        if initial and was_capitalised:
            match = re.compile(r"[\s,;:]*").match(text, start)
            position = match.end() if match else start
            if position < len(text) and text[position].islower():
                text = text[:position] + text[position].upper() + text[position + 1 :]
    return tidy_text(text)


def remove_fillers(text: str, fillers: list[dict]) -> str:
    """Remove ``fillers`` (offsets relative to ``text``) and tidy the result."""
    spans = [
        (item["start_char"], item["end_char"])
        for item in fillers
        if item.get("start_char") is not None
    ]
    return _remove_spans(text, spans)


def clean_segments(segments: list[dict], fillers: list[dict]) -> list[dict]:
    """Return ``segments`` with ``fillers`` removed; segments that become empty are dropped."""
    by_segment: dict[int, list[tuple[int, int]]] = {}
    for item in fillers:
        index = item.get("segment")
        if index is not None and item.get("start_char") is not None:
            by_segment.setdefault(index, []).append(
                (item["start_char"], item["end_char"])
            )
    cleaned = []
    for index, segment in enumerate(segments):
        text = (
            _remove_spans(segment["text"], by_segment[index])
            if index in by_segment
            else segment["text"]
        )
        if text and any(ch.isalnum() for ch in text):
            cleaned.append({**segment, "text": text})
    return cleaned
