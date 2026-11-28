"""Design bundle 2: opaque file chooser, theme contrast, and month readability."""
from __future__ import annotations

import re
from pathlib import Path

from _support.claw_static import sheet
from css_rules import declaration, find_rules_with_selector, parse_rules

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ("light", "dark", "cinematic", "padiem-home", "padiem-glass")


def rule(name, selector):
    matches = find_rules_with_selector(parse_rules(sheet(name)), selector)
    assert matches, (name, selector)
    return matches[0]


def _theme(theme):
    css = sheet("padiem-tokens.css")
    match = re.search(r'html\[data-theme="' + re.escape(theme) + r'"\]\s*\{([\s\S]*?)\n\}', css)
    assert match, theme
    return dict(re.findall(r'(--[\w-]+):\s*([^;]+);', match.group(1)))


def _rgb(color, background=None):
    color = color.strip()
    if color.startswith("#"):
        raw = color[1:]
        if len(raw) == 3:
            raw = "".join(x * 2 for x in raw)
        assert len(raw) == 6, color
        return tuple(int(raw[i:i + 2], 16) / 255 for i in (0, 2, 4))
    m = re.fullmatch(r'rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)(?:\s*,\s*([.\d]+))?\s*\)', color)
    assert m, color
    alpha = float(m.group(4) or "1")
    assert background is not None or alpha == 1
    rgb = tuple(int(m.group(i)) / 255 for i in (1, 2, 3))
    return tuple(rgb[i] * alpha + background[i] * (1 - alpha) for i in range(3)) if alpha != 1 else rgb


def _lum(rgb):
    linear = [(x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4) for x in rgb]
    return sum(a * b for a, b in zip(linear, (0.2126, 0.7152, 0.0722)))


def _contrast(a, b):
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + .05) / (lo + .05)


def test_all_theme_dialog_surfaces_are_opaque_with_readable_ink():
    dialog = rule("pc-file-exchange.css", ".pc-exchange-dialog")
    assert declaration(dialog, "background") == "var(--news-dialog-surface, var(--project-panel-bg))"
    assert declaration(dialog, "color") == "var(--text)"
    for theme in THEMES:
        t = _theme(theme)
        bg = _rgb(t["--news-dialog-surface"])
        for role in ("--text", "--muted", "--danger"):
            fg = _rgb(t[role], bg)
            ratio = _contrast(fg, bg)
            assert ratio >= 4.5, (theme, role, ratio)


def test_file_browser_uses_thin_panel_outline():
    dialog = rule("pc-file-exchange.css", ".pc-exchange-dialog")
    assert declaration(dialog, "border") == "1px solid var(--card-border)"
    assert declaration(dialog, "max-height") == "min(80vh, 720px)"
    assert declaration(rule("pc-file-exchange.css", ".pc-exchange-list"), "overflow") == "auto"


def test_calendar_in_month_and_other_month_colors_match_theme():
    rules = parse_rules(sheet("calendar.css"))
    expected = (
        (".calendar-visual-weekdays", "background", "var(--card-bg)"),
        (".calendar-visual-weekday", "color", "var(--muted)"),
        (".calendar-visual-day", "color", "var(--text)"),
        (".calendar-visual-day.is-outside", "color", "var(--muted)"),
    )
    for selector, prop, value in expected:
        assert any(declaration(item, prop) == value for item in find_rules_with_selector(rules, selector)), selector


def test_error_card_and_retry_use_readable_theme_surface():
    assert declaration(rule("padiem-surfaces.css", ".error-box"), "background") == "var(--news-dialog-surface, var(--surfaces-error-bg))"
    assert declaration(rule("padiem-surfaces.css", ".error-box"), "color") == "var(--text, var(--surfaces-error-text))"
    assert declaration(rule("padiem-surfaces.css", ".retry-button"), "color") == "var(--text, var(--surfaces-retry-text))"
    assert declaration(rule("padiem-surfaces.css", ".retry-button"), "background") == "var(--news-dialog-surface, var(--surface-veil-soft))"


def test_dark_attachment_uses_theme_ink_and_invalid_notice():
    rules = parse_rules(sheet("attachments.css"))
    expected = (
        (".attachment-chip", "background", "var(--news-dialog-surface, var(--attachments-card-wash))"),
        (".attachment-chip-copy strong", "color", "var(--text, var(--attachments-chip-title-ink))"),
        (".attachment-chip-copy small", "color", "var(--muted, var(--attachments-chip-meta-ink))"),
        (".attachment-chip-invalid .attachment-chip-copy small", "color", "var(--danger, var(--attachments-invalid-note-ink))"),
    )
    for selector, prop, value in expected:
        assert any(declaration(item, prop) == value for item in find_rules_with_selector(rules, selector)), selector
    assert declaration(rule("padiem-editorial.css", ".message-attachment-meta"), "opacity") == "1"
    assert declaration(rule("padiem-editorial.css", ".message-attachment-meta"), "color") == "var(--editorial-bubble-text, var(--editorial-meta-text))"
