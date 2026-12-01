"""#9183: exact per-theme source ink values and WCAG contrast on source card backdrops."""
from __future__ import annotations

import re

from _support.calendar_palette import root_declarations, theme_declarations


SOURCE_COLORS = {
    "light": ("#252a35", "#19191d", "#394150", "#253449", "#394150"),
    "dark": ("#e5f2ff", "#edf4fa", "#d0dce8", "#e5f2ff", "#d0dce8"),
    "cinematic": ("#e6effa", "#f7f8fa", "#ced8e4", "#e6effa", "#ced8e4"),
    "padiem-home": ("#25344b", "#1a2230", "#3d4d61", "#25344b", "#3d4d61"),
    "padiem-glass": ("#26384a", "#17202a", "#334455", "#26384a", "#334455"),
}
KEYS = (
    "--rich-source-number", "--rich-source-strong", "--rich-source-small",
    "--search-sources-number-ink", "--search-sources-copy-ink",
)


def _rgba(value: str) -> tuple[float, float, float, float]:
    if re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        return tuple(int(value[i : i + 2], 16) / 255 for i in (1, 3, 5)) + (1.0,)
    match = re.fullmatch(r"rgba?\(([^)]*)\)", value)
    assert match, f"Unexpected palette color: {value}"
    numbers = [float(n.strip()) for n in match.group(1).split(",")]
    assert len(numbers) in (3, 4)
    return tuple(number / 255 for number in numbers[:3]) + (
        numbers[3] if len(numbers) == 4 else 1.0,
    )


def _on(front, back):
    return tuple(front[i] * front[3] + back[i] * (1 - front[3]) for i in range(3)) + (1.0,)


def _lum(rgb):
    def channel(x):
        return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4
    return sum(weight * channel(value) for weight, value in zip(
        (0.2126, 0.7152, 0.0722), rgb[:3],
    ))


def _contrast(a, b):
    high, low = sorted((_lum(a), _lum(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_source_ink_values_are_exact_in_all_five_themes_and_meet_wCAG():
    defaults = root_declarations()
    for theme, expected_values in SOURCE_COLORS.items():
        tokens = theme_declarations(theme)
        ink = [tokens.get(key) for key in KEYS]
        assert tuple(ink) == expected_values, (theme, ink)
        page = _rgba(tokens["--bg"])
        panel = _on(_rgba(tokens["--panel"]), page)
        assistant = _on(_rgba(tokens["--assistant-surface-bg"]), panel)
        search_card = _on(_rgba(defaults["--search-sources-link-wash"]), assistant)
        # Each solid text color is checked against the page, panel, assistant,
        # and source-card backgrounds. Glass and translucent themes are composited.
        backdrops = (page, panel, assistant, search_card)
        for key, value in zip(KEYS, ink):
            actual = _rgba(value)
            assert actual[3] == 1.0, (theme, key, "source ink must be opaque")
            worst = min(_contrast(actual, background) for background in backdrops)
            assert worst >= 4.5, (theme, key, round(worst, 3))
