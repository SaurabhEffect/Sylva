import re

FILLERS = (
    "you know",
    "i mean",
    "sort of",
    "kind of",
    "basically",
    "actually",
    "matlab",
    "yaani",
    "kya kahen",
    "um",
    "uh",
    "er",
    "like",
    "toh",
    "haan",
    "acha",
    "vo",
)


def detect_fillers(text: str, segments: list[dict] | None = None) -> list[dict]:
    results = []
    pattern = r"\b(?:" + "|".join(re.escape(item) for item in FILLERS) + r")\b"
    for match in re.finditer(pattern, text, re.IGNORECASE):
        start_ms, end_ms = _timing(match.start(), match.end(), text, segments)
        results.append(
            {
                "start_ms": start_ms,
                "end_ms": end_ms,
                "text": match.group(),
                "type": "filler",
                "start_char": match.start(),
                "end_char": match.end(),
            }
        )
    return results


def remove_fillers(text: str, fillers: list[dict]) -> str:
    for filler in sorted(fillers, key=lambda item: item["start_char"], reverse=True):
        text = text[: filler["start_char"]] + text[filler["end_char"] :]
    return re.sub(r"\s+([,.!?])", r"\1", re.sub(r" {2,}", " ", text)).strip()


def _timing(
    start: int, end: int, text: str, segments: list[dict] | None
) -> tuple[int, int]:
    if not segments:
        return 0, 0
    duration = segments[-1]["end"]
    return int(start / max(1, len(text)) * duration * 1000), int(
        end / max(1, len(text)) * duration * 1000
    )
