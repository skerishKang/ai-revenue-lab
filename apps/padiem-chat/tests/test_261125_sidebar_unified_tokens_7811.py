"""Style contract for #7811 C2's sidebar-unified wash palette.

The unified sidebar action focus uses one fixed neutral palette in all five
themes. C4 removed the two washes whose later row rules already owned every
visible state, and moved the still-visible row border/display caps here without
increasing the two sheets' combined ``!important`` count.

This module reads the sheets through shared helpers without editing them, so
the PR changes only this sheet's CSS, its token group and this test.
"""

from __future__ import annotations

import re

from _support.claw_static import sheet
from _support.calendar_palette import root_token_families
from css_rules import parse_rules

SHEET_TOKENS = {
    "--sidebar-unified-action-hover-wash": "rgba(127,127,127,.15)",
}

REUSED_TOKENS = {
    "--editorial-chip-edge": "rgba(255, 255, 255, .10)",
    "--control-wash-strong": "rgba(127, 127, 127, .14)",
}

THEMES = ("light", "dark", "cinematic", "padiem-home", "padiem-glass")
COLOR = re.compile(r"#[0-9a-fA-F]{3,8}(?![0-9a-fA-F])|rgba?\([^()]*\)", re.I)
THEMED = re.compile(r'html\[data-theme="[^"]+"\]')


def _facts():
    text = sheet("padiem-tokens.css")
    found = dict(re.findall(r"(--[\w-]+):\s*([^;]+);", text))
    overridden = set()
    for theme in THEMES:
        match = re.search(rf'html\[data-theme="{theme}"\]\s*\{{(.*?)\n\}}', text, re.S)
        assert match, theme
        overridden.update(re.findall(r"(--[\w-]+):", match.group(1)))
    return found, overridden


def _rules():
    return parse_rules(sheet("sidebar-unified.css"))


def test_token_group_has_its_own_family_marker():
    families = root_token_families()
    assert set(SHEET_TOKENS) <= families["--sidebar-unified"]


def test_all_tokens_hold_the_pre_change_literals_and_are_theme_invariant():
    found, overridden = _facts()
    for name, expected in {**SHEET_TOKENS, **REUSED_TOKENS}.items():
        assert found.get(name) == expected, f"{name} = {found.get(name)}"
    assert all(name not in overridden for name in SHEET_TOKENS | REUSED_TOKENS)


def test_sheet_reads_through_every_token_not_literals():
    rules = _rules()
    values = [value for rule in rules for value in rule.declarations.values()]
    for name in SHEET_TOKENS | REUSED_TOKENS:
        assert any(f"var({name})" in value for value in values), name
    unthemed = [
        f"{rule.selectors} {prop}: {value}"
        for rule in rules if not any(THEMED.search(s) for s in rule.selectors)
        for prop, value in rule.declarations.items()
        if not prop.startswith("--") and COLOR.search(value)
    ]
    assert unthemed == []


def test_c4_removes_the_row_caps_without_growing_important():
    important = [
        (rule.selectors, prop, value)
        for rule in _rules() for prop, value in rule.declarations.items()
        if not prop.startswith("--") and "!important" in value
    ]
    assert len(important) == 2, important
    owners = {(prop, value) for _, prop, value in important}
    assert owners == {
        ("box-shadow", "none !important"),
        ("background", "transparent !important"),
    }
    polish = parse_rules(sheet("sidebar-section-polish.css"))
    polish_important = sum("!important" in value for rule in polish for value in rule.declarations.values())
    controls = parse_rules(sheet("sidebar-section-controls.css"))
    controls_important = sum("!important" in value for rule in controls for value in rule.declarations.values())
    # Bundle 5 removed all three create-button priority caps as well.
    assert polish_important == 0
    assert controls_important == 0
    assert len(important) + polish_important + controls_important == 2
    unified = _rules()
    manage, = (rule.declarations for rule in unified
               if rule.selectors == ["html body .app-shell .sidebar .project-row > .project-manage"])
    common_selectors = [
        "html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item, .project-manage, .history-actions)",
        "html body .app-shell .sidebar .history-row .history-actions > .history-more",
    ]
    common, = (rule.declarations for rule in unified if rule.selectors == common_selectors)
    assert manage["display"] == "flex"
    assert common["border"] == "0"


def test_only_the_visible_keyboard_action_wash_token_remains():
    families = root_token_families()
    assert families["--sidebar-unified"] == set(SHEET_TOKENS)
    focus = [
        rule for rule in _rules()
        if rule.selectors == [
            "html body .app-shell .sidebar :is(.project-manage, .history-more):focus-visible"
        ]
    ]
    assert len(focus) == 1
    assert focus[0].declarations == {"background": "var(--sidebar-unified-action-hover-wash)"}
