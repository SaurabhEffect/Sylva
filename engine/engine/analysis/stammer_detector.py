"""Detect repeated words, stuttered starts, and long pauses."""

from __future__ import annotations
import re
from engine.analysis.filler_detector import _span_ms, _Tok, _tokens

TYPE_REPETITION = "repetition"
TYPE_STUTTER = "stutter"
TYPE_PAUSE = "pause"
MAX_PAUSE_SECONDS = 15.0
_REPEAT_GAP = re.compile(r"^[\s,…\-–]*$")
_SENTENCE_END = re.compile(r"[.!?।॥]")


def _is_stutter(token: str) -> bool:
    """``w-w-what``, ``b-but``, ``I-I``: every part before the last starts the last."""
    parts = [p for p in token.casefold().split("-") if p]
    if len(parts) < 2 or any(len(p) > 4 for p in parts[:-1]):
        return False
    final = parts[-1]
    return all(final.startswith(p) for p in parts[:-1]) and any(
        ch.isalpha() for ch in final
    )


def _repetition(
    text: str,
    toks: list[_Tok],
    first: int,
    last: int,
    index: int | None,
    segment: dict | None,
) -> dict:
    start_char, end_char = toks[first].start, toks[last].end
    start_ms, end_ms = _span_ms(segment, start_char, end_char, len(text))
    return {
        "start_ms": start_ms,
        "end_ms": end_ms,
        "type": TYPE_REPETITION,
        "text": text[start_char:end_char],
        "segment": index,
        "start_char": start_char,
        "end_char": end_char,
    }


def detect_stammers(
    text: str,
    segments: list[dict] | None = None,
    pause_threshold_seconds: float = 1.2,
    max_pause_seconds: float = MAX_PAUSE_SECONDS,
) -> list[dict]:
    units: list[tuple[int | None, str, dict | None]]
    if segments:
        units = [(i, seg.get("text", "") or "", seg) for i, seg in enumerate(segments)]
    else:
        units = [(None, text or "", None)]
    results: list[dict] = []
    previous_last: tuple[str, bool] | None = (
        None  # (normalised last word, ended a sentence)
    )
    for index, unit_text, segment in units:
        toks = _tokens(unit_text)
        i = 0
        while i < len(toks):
            tok = toks[i]
            if _is_stutter(tok.text):
                start_ms, end_ms = _span_ms(segment, tok.start, tok.end, len(unit_text))
                results.append(
                    {
                        "start_ms": start_ms,
                        "end_ms": end_ms,
                        "type": TYPE_STUTTER,
                        "text": tok.text,
                        "segment": index,
                        "start_char": tok.start,
                        "end_char": tok.end,
                    }
                )
                i += 1
                continue
            j = i
            while (
                j + 1 < len(toks)
                and toks[j + 1].norm == tok.norm
                and _REPEAT_GAP.match(unit_text[toks[j].end : toks[j + 1].start])
            ):
                j += 1
            if j > i and not tok.norm.isdigit():
                results.append(_repetition(unit_text, toks, i, j, index, segment))
            i = j + 1
        if previous_last and toks and not previous_last[1]:
            first = toks[0]
            if (
                first.norm == previous_last[0]
                and not first.norm.isdigit()
                and segment is not None
            ):
                item = _repetition(unit_text, toks, 0, 0, index, segment)
                item["text"] = f"{first.text} {first.text}"
                results.append(item)
        if toks:
            tail = unit_text[toks[-1].end :]
            previous_last = (toks[-1].norm, bool(_SENTENCE_END.search(tail)))
    if segments:
        for index in range(1, len(segments)):
            gap = float(segments[index]["start"]) - float(segments[index - 1]["end"])
            if pause_threshold_seconds <= gap <= max_pause_seconds:
                results.append(
                    {
                        "start_ms": int(
                            round(float(segments[index - 1]["end"]) * 1000)
                        ),
                        "end_ms": int(round(float(segments[index]["start"]) * 1000)),
                        "type": TYPE_PAUSE,
                        "text": f"{gap:.1f}s pause",
                        "segment": index,
                        "start_char": None,
                        "end_char": None,
                    }
                )
    results.sort(
        key=lambda item: (
            item["start_ms"],
            item["segment"] or 0,
            item["start_char"] or 0,
        )
    )
    return results
