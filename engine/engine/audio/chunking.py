"""Split recordings into transcription windows without cutting words."""

from __future__ import annotations
from collections.abc import Sequence
import numpy as np

MAX_GAP_IN_WINDOW_S = 4.0
CUT_SEARCH_FRACTION = 0.25
MIN_WINDOW_S = 5.0


def _quietest_cut(
    energies: np.ndarray, frame_seconds: float, low_s: float, high_s: float
) -> float:
    """Time (seconds) of the lowest-energy frame in ``[low_s, high_s]``."""
    if energies.size == 0 or frame_seconds <= 0:
        return high_s
    first = max(0, int(low_s / frame_seconds))
    last = min(energies.size, max(first + 1, int(high_s / frame_seconds)))
    if first >= last:
        return high_s
    section = energies[first:last]
    best = float(section.min())
    candidates = np.flatnonzero(section <= best * 1.0001 + 1e-6)
    index = first + int(candidates[-1])
    return (index + 0.5) * frame_seconds


def plan_windows(
    regions: Sequence[tuple[float, float]],
    window_seconds: float,
    energies: np.ndarray | None = None,
    frame_seconds: float = 0.03,
    max_gap_s: float = MAX_GAP_IN_WINDOW_S,
) -> list[tuple[float, float]]:
    """Group speech ``regions`` into ``(start, end)`` windows of at most ``window_seconds``.
    A window closes at a long silence, or - when speech runs on - at the quietest point near
    the end of the window. ``regions`` are the output of
    :func:`engine.audio.vad.regions_from_energies`.
    """
    if window_seconds < MIN_WINDOW_S:
        raise ValueError(f"window_seconds must be at least {MIN_WINDOW_S}")
    windows: list[tuple[float, float]] = []
    if not regions:
        return windows
    energies = energies if energies is not None else np.zeros(0, dtype=np.float32)

    def flush(group_start: float, group_end: float) -> None:
        start = group_start
        while group_end - start > window_seconds:
            # Leave enough audio for a useful final window.
            target = max(
                start + MIN_WINDOW_S,
                min(start + window_seconds, group_end - MIN_WINDOW_S),
            )
            low = max(
                start + MIN_WINDOW_S, target - window_seconds * CUT_SEARCH_FRACTION
            )
            cut = _quietest_cut(energies, frame_seconds, low, target)
            cut = min(max(cut, start + MIN_WINDOW_S), target)
            windows.append((start, cut))
            start = cut
        if group_end - start > 0.05:
            windows.append((start, group_end))

    group_start, group_end = regions[0]
    for start, end in regions[1:]:
        if start - group_end > max_gap_s:
            flush(group_start, group_end)
            group_start, group_end = start, end
        else:
            group_end = end
    flush(group_start, group_end)
    return windows
