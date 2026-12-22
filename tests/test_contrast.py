"""Check light and dark theme contrast against WCAG 2.2.

Text needs 4.5:1 contrast; controls and focus rings need 3:1. Values come from
``src-ui/style.css``, so colour changes are checked automatically.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

CSS = (Path(__file__).resolve().parents[1] / "src-ui" / "style.css").read_text(encoding="utf-8")


def tokens(block: str) -> dict[str, str]:
    return dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})\s*;", block))


def _blocks() -> tuple[dict[str, str], dict[str, str]]:
    light_block = CSS[: CSS.index("@media (prefers-color-scheme: dark)")]
    dark_block = CSS[CSS.index("@media (prefers-color-scheme: dark)") : CSS.index("/* Base */")]
    light = tokens(light_block)
    dark = {**light, **tokens(dark_block)}  # the dark theme only overrides what differs
    return light, dark


LIGHT, DARK = _blocks()


def luminance(color: str) -> float:
    channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(first: str, second: str) -> float:
    a, b = sorted((luminance(first), luminance(second)), reverse=True)
    return (a + 0.05) / (b + 0.05)


TEXT = [
    ("text", "bg", "body text"),
    ("text", "surface", "text on a card"),
    ("text", "surface-2", "text on a raised panel"),
    ("text", "sunken", "text on a sunken area"),
    ("muted", "bg", "secondary text"),
    ("muted", "surface", "secondary text on a card"),
    ("muted", "surface-2", "secondary text on a raised panel"),
    ("muted", "sunken", "secondary text on a sunken area"),
    ("accent", "bg", "links and accents"),
    ("accent", "surface", "links and accents on a card"),
    ("on-accent", "accent-bg", "primary button"),
    ("on-accent", "accent-hover", "primary button, hovered"),
    ("accent-ink", "accent-soft", "success message and selected chips"),
    ("danger", "surface", "error text"),
    ("danger", "bg", "error text on the page"),
    ("danger", "danger-soft", "error message"),
    ("warn-ink", "warn-soft", "warning message"),
    ("info-ink", "info-soft", "information message"),
    ("pause-ink", "pause-bg", "pause marker"),
    ("text", "mark", "a search match"),
    ("text", "filler-bg", "a filler word"),
    ("text", "stammer-bg", "a repeated word"),
    ("#ffffff", "danger-bg", "the stop button while recording"),
]

CONTROLS = [
    ("field-border", "surface", "the edge of a field on a card"),
    ("field-border", "bg", "the edge of a field on the page"),
    ("switch-off", "surface", "a switch that is off"),
    ("#ffffff", "switch-off", "the knob of a switch that is off"),
    ("accent-bg", "surface", "a switch that is on"),
    ("focus", "bg", "the focus ring on the page"),
    ("focus", "surface", "the focus ring on a card"),
    ("focus", "sunken", "the focus ring on a sunken area"),
]


def value(theme: dict[str, str], name: str) -> str:
    return name if name.startswith("#") else theme[name]


@pytest.mark.parametrize("theme_name", ["light", "dark"])
@pytest.mark.parametrize(("foreground", "background", "what"), TEXT, ids=[w for _, _, w in TEXT])
def test_text_is_readable(theme_name, foreground, background, what):
    theme = LIGHT if theme_name == "light" else DARK
    ratio = contrast(value(theme, foreground), value(theme, background))
    assert ratio >= 4.5, f"{what} ({theme_name}): {foreground} on {background} is {ratio:.2f}:1, needs 4.5:1"


@pytest.mark.parametrize("theme_name", ["light", "dark"])
@pytest.mark.parametrize(("foreground", "background", "what"), CONTROLS, ids=[w for _, _, w in CONTROLS])
def test_controls_can_be_seen(theme_name, foreground, background, what):
    theme = LIGHT if theme_name == "light" else DARK
    ratio = contrast(value(theme, foreground), value(theme, background))
    assert ratio >= 3.0, f"{what} ({theme_name}): {foreground} on {background} is {ratio:.2f}:1, needs 3:1"


def test_both_themes_define_the_same_tokens():
    assert set(DARK) == set(LIGHT)
    assert len(LIGHT) > 30
