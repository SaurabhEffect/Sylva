"""Unicode helpers for search, analysis, and statistics."""

from __future__ import annotations
import re
import unicodedata

ZWNJ = "‌"
ZWJ = "‍"


def _combining_marks() -> str:
    """All Mn/Mc/Me code points in the Latin-diacritic and Indic/Arabic blocks."""
    return "".join(
        chr(code)
        for code in range(0x0300, 0x0E80)
        if unicodedata.category(chr(code)).startswith("M")
    )


WORD_MARKS: str = _combining_marks() + ZWNJ + ZWJ


def _char_class(chars: str) -> str:
    """Collapse ``chars`` into a compact regex character-class body."""
    codes = sorted({ord(c) for c in chars})
    parts: list[str] = []
    index = 0
    while index < len(codes):
        start = end = codes[index]
        while index + 1 < len(codes) and codes[index + 1] == end + 1:
            index += 1
            end = codes[index]
        if end - start >= 2:
            parts.append(f"\\u{start:04x}-\\u{end:04x}")
        else:
            parts.extend(f"\\u{code:04x}" for code in range(start, end + 1))
        index += 1
    return "".join(parts)


WORD_CLASS = r"\w" + _char_class(WORD_MARKS)
WORD_RE = re.compile(f"[{WORD_CLASS}]+")
TOKEN_RE = re.compile(f"[{WORD_CLASS}]+(?:['’\\-][{WORD_CLASS}]+)*")
_WORD_BEFORE = f"(?<![{WORD_CLASS}])"
_WORD_AFTER = f"(?![{WORD_CLASS}])"


def word_boundary_pattern(body: str) -> str:
    """Wrap ``body`` in Unicode-aware word boundaries (``\\b`` fails on Devanagari)."""
    return f"{_WORD_BEFORE}(?:{body}){_WORD_AFTER}"


def nfc(text: str) -> str:
    """Normalise to NFC so equal-looking Devanagari strings compare equal."""
    return unicodedata.normalize("NFC", text) if text else text


def has_word_character(token: str) -> bool:
    """True if ``token`` contains at least one letter or digit."""
    return any(ch.isalnum() for ch in token)


def fts_tokenize_option() -> str:
    """The FTS5 ``tokenize=`` option value (not yet SQL-quoted)."""
    return f"unicode61 remove_diacritics 2 tokenchars '{WORD_MARKS}'"


def sql_quote(value: str) -> str:
    """Quote ``value`` as an SQL string literal."""
    return "'" + value.replace("'", "''") + "'"


def truncate(text: str, limit: int, ellipsis: str = "…") -> str:
    """Cut ``text`` to ``limit`` characters on a word boundary where possible."""
    if limit <= 0 or len(text) <= limit:
        return text
    cut = text[:limit]
    space = cut.rfind(" ")
    if space > limit * 0.6:
        cut = cut[:space]
    return cut.rstrip() + ellipsis
