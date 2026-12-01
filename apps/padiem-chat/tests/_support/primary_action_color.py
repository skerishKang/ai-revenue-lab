"""Resolve the shared primary-action foreground through five theme palettes."""
from __future__ import annotations
import re
from _support.calendar_palette import THEMES, root_declarations, theme_declarations

_VAR = re.compile(r"var\(\s*(--[A-Za-z0-9_-]+)\s*\)")
_RGB = re.compile(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)")


def _color_to_rgb(color: str) -> tuple[int, int, int]:
    value = color.strip().lower()
    if re.fullmatch(r"#[0-9a-f]{3}", value):
        return tuple(int(c * 2, 16) for c in value[1:])
    if re.fullmatch(r"#[0-9a-f]{6}", value):
        return tuple(int(value[i:i+2], 16) for i in (1, 3, 5))
    match = _RGB.fullmatch(value)
    if match:
        channels = tuple(int(x) for x in match.groups())
        assert all(0 <= c <= 255 for c in channels)
        return channels
    raise AssertionError(f"unsupported primary foreground color: {color!r}")


def primary_foreground_by_theme(css_value: str) -> dict[str, tuple[int, int, int]]:
    root = root_declarations()
    result = {}
    for theme in THEMES:
        effective = {**root, **theme_declarations(theme)}
        value = css_value
        visited = set()
        for _ in range(16):
            match = _VAR.fullmatch(value.strip())
            if not match:
                break
            token = match.group(1)
            assert token not in visited, f"cyclic color token: {token}"
            visited.add(token)
            assert token in effective, f"{theme}: missing foreground token {token}"
            value = effective[token]
        else:
            raise AssertionError(f"{theme}: foreground token chain too deep")
        result[theme] = _color_to_rgb(value)
    return result
