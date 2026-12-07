"""Style contract for #7811 C3 — dark contrast settings controls read role tokens.

``padiem-dark-contrast.css`` painted the settings controls with four repeated
literals: the surface wash ``rgba(255, 255, 255, .08)`` twice, the hover wash
``rgba(255, 255, 255, .14)`` twice, the edge ``rgba(159, 192, 221, .28)`` three
times and the ink ``#dbe8f3`` three times. The values now live once, in the
dark block of ``padiem-tokens.css``, as ``--dark-contrast-control-*`` roles;
every consumer reads them through ``var()`` and the sheet carries each replaced
literal zero times.

Two same-body pairs were folded into one rule each, without moving values:

* the two hover washes (theme/language option and settings action) are one
  rule with two selectors;
* the two ``color: inherit`` rules are one rule with two selectors, kept at the
  earlier position. The later rule sat after the settings copy colours, so the
  fold was checked in the browser: all 90 theme x width x screen x state
  combinations matched origin/main on raw pixels and computed values.

The two ``!important`` declarations are unchanged and still necessary: the
muted copy ink beats the settings sheet's pressed-option rule, and the option
ink beats the accessibility sheet's themed note colour. The exact rule and
declaration counts are pinned so a re-added literal or a new ``!important``
shows up here.
"""
from __future__ import annotations

import re

from _support import theme_sheets as sheets

SHEET = "padiem-dark-contrast.css"
TOKENS = "padiem-tokens.css"

ROLES = {
    "--dark-contrast-control-surface": "rgba(255, 255, 255, .08)",
    "--dark-contrast-control-surface-hover": "rgba(255, 255, 255, .14)",
    "--dark-contrast-control-edge": "rgba(159, 192, 221, .28)",
    "--dark-contrast-control-ink": "#dbe8f3",
    "--dark-contrast-sidebar-footer-base-ink": "#bdcdda",
}

THEME_OPTION = (
    'html[data-theme="dark"] body .app-shell .settings-dialog '
    ':is(.theme-option, .language-option):not([aria-pressed="true"])')
OPTION_HOVER = THEME_OPTION + ":hover"
ACTION = (
    'html[data-theme="dark"] body .app-shell '
    ':is(.settings-dialog, .settings-advanced-view) '
    '.settings-action:not(.settings-action-danger)')
ACTION_HOVER = ACTION + ":hover"
CLOSE = 'html[data-theme="dark"] body .app-shell .settings-dialog .settings-close'
MUTED_COPY = (
    'html[data-theme="dark"] body .app-shell :is(.recent-section h2,'
    '.section-heading-row h2,.sidebar-footer,.sidebar-bottom small,'
    '.assistant-meta,.empty-copy,.composer-note)')
INHERIT_EARLY = (
    'html[data-theme="dark"] body .app-shell '
    ':is(.settings-dialog,.settings-panel) :is(h2,h3,label,p,span)')
INHERIT_LATE = (
    'html[data-theme="dark"] body .app-shell '
    ':is(.settings-dialog, .settings-advanced-view) '
    ':is(.settings-action, .settings-done, .settings-close, .theme-option, '
    '.language-option) :is(span, p, label)')


def _norm(text: str) -> str:
    return " ".join(text.split())


def _split(selector: str) -> list[str]:
    """One parsed selector list, split on top-level commas."""
    parts, depth, current = [], 0, ""
    for char in selector:
        if char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        if char == "," and depth == 0:
            parts.append(_norm(current))
            current = ""
        else:
            current += char
    parts.append(_norm(current))
    return parts


def _rules(sheet_name: str = SHEET):
    return sheets.rules(sheet_name)


def _rule_with(selector: str):
    matches = [rule for rule in _rules() if selector in _split(rule.selector)]
    assert len(matches) == 1, (selector, len(matches))
    return matches[0]


def _decls(rule) -> dict[str, str]:
    return {prop: _norm(value) for prop, value in sheets.decl_map(rule).items()}


def test_each_role_lives_once_in_the_dark_block_with_the_painted_value():
    for token, value in ROLES.items():
        assert sheets.token_value("dark", token) == value, token
        for theme in ("light", "cinematic", "padiem-home", "padiem-glass"):
            assert sheets.token_value(theme, token) is None, (token, theme)
    for rule in _rules(TOKENS):
        if ":root" in _split(rule.selector):
            for token in ROLES:
                assert token not in sheets.decl_map(rule), token


def test_each_control_reads_the_roles_and_keeps_its_exact_body():
    expected = {
        THEME_OPTION: {
            "background": "var(--dark-contrast-control-surface)",
            "border-color": "var(--dark-contrast-control-edge)",
            "color": "var(--dark-contrast-control-ink) !important",
        },
        ACTION: {
            "background": "var(--dark-contrast-control-surface)",
            "border-color": "var(--dark-contrast-control-edge)",
            "color": "var(--dark-contrast-control-ink)",
        },
        CLOSE: {
            "border-color": "var(--dark-contrast-control-edge)",
            "color": "var(--dark-contrast-control-ink)",
        },
    }
    for selector, declarations in expected.items():
        assert _decls(_rule_with(selector)) == declarations, selector


def test_the_two_hover_washes_are_one_rule_with_two_selectors():
    merged = [
        rule for rule in _rules()
        if "var(--dark-contrast-control-surface-hover)" in _decls(rule).values()
    ]
    assert len(merged) == 1
    assert _split(merged[0].selector) == [OPTION_HOVER, ACTION_HOVER]
    assert _decls(merged[0]) == {
        "background": "var(--dark-contrast-control-surface-hover)"
    }


def test_the_two_inherit_rules_are_one_rule_at_the_earlier_position():
    inherit = [rule for rule in _rules() if _decls(rule) == {"color": "inherit"}]
    assert len(inherit) == 1
    assert _split(inherit[0].selector) == [INHERIT_EARLY, INHERIT_LATE]
    rules = _rules()
    index = rules.index(inherit[0])
    dialog = [i for i, rule in enumerate(rules) if _norm(rule.selector) == (
        'html[data-theme="dark"] body .app-shell '
        ':is(.settings-dialog,.settings-panel,.dialog-panel,[role="dialog"])')]
    panel = [i for i, rule in enumerate(rules) if _norm(rule.selector) == (
        'html[data-theme="dark"] body .app-shell .settings-panel')]
    assert len(dialog) == 1 and len(panel) == 1
    assert dialog[0] < index < panel[0]


def test_the_sheet_reads_each_role_exactly_as_often_as_the_literals_it_replaced():
    counts = {token: 0 for token in ROLES}
    important_ink = 0
    for rule in _rules():
        for value in sheets.decl_map(rule).values():
            value = _norm(value)
            for token in ROLES:
                if re.search(rf"var\({re.escape(token)}\)", value):
                    counts[token] += 1
            if value == "var(--dark-contrast-control-ink) !important":
                important_ink += 1
    assert counts == {
        "--dark-contrast-control-surface": 2,
        "--dark-contrast-control-surface-hover": 1,
        "--dark-contrast-control-edge": 3,
        "--dark-contrast-control-ink": 3,
        "--dark-contrast-sidebar-footer-base-ink": 1,
    }
    assert important_ink == 1


def test_the_replaced_literals_no_longer_appear_in_the_sheet():
    for rule in _rules():
        for prop, value in sheets.decl_map(rule).items():
            for literal in ROLES.values():
                assert literal not in _norm(value), (prop, value)


def test_both_important_declarations_survive_the_token_migration():
    flagged = {
        (_norm(rule.selector), prop, _norm(value))
        for rule in _rules()
        for prop, value in sheets.decl_map(rule).items()
        if "!important" in value
    }
    assert flagged == {
        (MUTED_COPY, "color", "var(--dark-contrast-sidebar-footer-base-ink) !important"),
        (THEME_OPTION, "color", "var(--dark-contrast-control-ink) !important"),
    }


def test_the_sheet_totals_are_pinned():
    rules = _rules()
    # #9566: .eyebrow가 !important 묶음에서 빠지고 어두운 머리표 글자는
    # padiem-themes.css의 머리표 규칙(--accent-strong)이 맡는다 — 이 시트는
    # 규칙 수를 34로 되돌렸고(!important는 그대로 2), 선언은 묶음에서
    # .eyebrow 선택자만 뺐다(67 그대로).
    assert len(rules) == 34
    declarations = sum(len(sheets.decl_map(rule)) for rule in rules)
    assert declarations == 67
    important = sum(
        1 for rule in rules
        for value in sheets.decl_map(rule).values() if "!important" in value)
    assert important == 2


def test_the_sheet_still_has_no_bare_dark_theme_block():
    assert not any(
        _norm(rule.selector) == 'html[data-theme="dark"]' for rule in _rules())
