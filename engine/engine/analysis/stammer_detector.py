import re


def detect_stammers(
    text: str, segments: list[dict] | None = None, pause_threshold_seconds: float = 1.2
) -> list[dict]:
    words = list(re.finditer(r"[\w'-]+", text))
    results = []
    for previous, current in zip(words, words[1:]):
        if previous.group().casefold() == current.group().casefold():
            results.append(
                {
                    "start_ms": 0,
                    "end_ms": 0,
                    "type": "repetition",
                    "text": text[previous.start() : current.end()],
                }
            )
    for previous, current in zip(segments or [], (segments or [])[1:]):
        if current["start"] - previous["end"] >= pause_threshold_seconds:
            results.append(
                {
                    "start_ms": int(previous["end"] * 1000),
                    "end_ms": int(current["start"] * 1000),
                    "type": "pause",
                    "text": "pause",
                }
            )
    return results
