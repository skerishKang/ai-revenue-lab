"""Style contract for #7811 C3 — glass brand sheet reads role tokens.

``padiem-glass-brand-polish.css`` painted Glass inputs and controls with five
repeated literals: the dark ink ``#17202a`` three times (composer, textarea,
textarea caret), the white ``#ffffff`` three times (avatar text, cancel text,
retry-button hover background), the stop size ``42px`` five times (cancel
button flex/width/min-width/height/min-height), the avatar size ``32px`` twice
and the frost ``blur(16px)`` twice (backdrop-filter and its -webkit- copy).
The values now live once, in the glass block of ``padiem-tokens.css``, as
``--glass-brand-*`` roles; every consumer reads them through ``var()`` and the
sheet carries each replaced literal zero times.

No ``!important`` existed in the sheet and none was added. The three
``display: none`` blocks (composer-note, cancel-stream-button + send-button,
recent-section) were not folded: they target unrelated components and folding
them would group unrelated selectors.
"""
from __future__ import annotations

import re

from _support import theme_sheets as sheets

SHEET = "padiem-glass-brand-polish.css"
TOKENS = "padiem-tokens.css"
THEME = "padiem-glass"

ROLES = {
    "--glass-brand-ink": "#17202a",
    "--glass-brand-white": "#ffffff",
    # #9646: the stop control now matches the 44px send button it replaces.
    "--glass-brand-stop": "44px",
    "--glass-brand-avatar": "32px",
    "--glass-brand-blur": "blur(16px)",
}

AVATAR = (
    'html[data-theme="padiem-glass"] body .app-shell:is([data-state="chat"],'
    '[data-state="claw"]) .assistant-message .assistant-avatar')
COMPOSER = 'html[data-theme="padiem-glass"] body .app-shell[data-state="chat"] .composer'
TEXTAREA = COMPOSER + " textarea"
CANCEL = 'html[data-theme="padiem-glass"] body .app-shell[data-state="chat"] .cancel-stream-button'
RETRY_HOVER = (
    'html[data-theme="padiem-glass"] body .error-box .retry-button:hover:not(:disabled)')


def _norm(text: str) -> str:
    return " ".join(text.split())


def _split(selector: str) -> list[str]:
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


def _rule_for(selector: str, prop: str | None = None):
    matches = [rule for rule in _rules() if _norm(rule.selector) == selector]
    if prop is not None:
        matches = [rule for rule in matches if prop in sheets.decl_map(rule)]
    assert len(matches) == 1, (selector, prop, len(matches))
    return matches[0]


def _decls(rule) -> dict[str, str]:
    return {prop: _norm(value) for prop, value in sheets.decl_map(rule).items()}


def test_each_role_lives_once_in_the_glass_block_with_the_painted_value():
    for token, value in ROLES.items():
        assert sheets.token_value(THEME, token) == value, token
        for other in ("light", "dark", "cinematic", "padiem-home"):
            assert sheets.token_value(other, token) is None, (token, other)
    for rule in _rules(TOKENS):
        if ":root" in _split(rule.selector):
            for token in ROLES:
                assert token not in sheets.decl_map(rule), token


def test_each_control_reads_the_roles_and_keeps_its_exact_body():
    expected = {
        AVATAR: {
            "width": "var(--glass-brand-avatar)",
            "height": "var(--glass-brand-avatar)",
            "border": "1px solid var(--glass-brand-avatar-edge)",
            "border-radius": "var(--radius-sm)",
            "background": "var(--glass-brand-avatar-fill)",
            "color": "var(--glass-brand-white)",
            "box-shadow": "var(--glass-brand-avatar-shadow)",
            "backdrop-filter": "var(--glass-brand-blur)",
            "-webkit-backdrop-filter": "var(--glass-brand-blur)",
            "font-size": "15px",
            "font-weight": "800",
        },
        COMPOSER: {
            "background": "linear-gradient(165deg, rgba(255, 255, 255, .94), "
            "var(--glass-composer-surface))",
            "border-color": "var(--line-veil-faint)",
            "box-shadow": "var(--composer-home-shadow)",
            "color": "var(--glass-brand-ink)",
        },
        TEXTAREA: {
            "min-height": "50px",
            "font-size": "17px",
            "border": "0",
            "border-radius": "0",
            "background": "transparent",
            "box-shadow": "none",
            "color": "var(--glass-brand-ink)",
            "caret-color": "var(--glass-brand-ink)",
        },
        CANCEL: {
            "flex": "0 0 var(--glass-brand-stop)",
            "width": "var(--glass-brand-stop)",
            "min-width": "var(--glass-brand-stop)",
            "height": "var(--glass-brand-stop)",
            "min-height": "var(--glass-brand-stop)",
            "display": "grid",
            "place-items": "center",
            "padding": "0",
            "border": "0",
            "border-radius": "var(--radius-circle)",
            "background": "var(--glass-stop-fill)",
            "color": "var(--glass-brand-white)",
            "box-shadow": "var(--glass-stop-shadow)",
            "font-size": "0",
        },
        RETRY_HOVER: {
            "background": "var(--glass-brand-white)",
            "border-color": "var(--glass-error-retry-hover-edge)",
        },
    }
    for selector, declarations in expected.items():
        prop = "color" if selector == COMPOSER else None
        assert _decls(_rule_for(selector, prop)) == declarations, selector


def test_the_sheet_reads_each_role_exactly_as_often_as_the_literals_it_replaced():
    counts = {token: 0 for token in ROLES}
    for rule in _rules():
        for value in sheets.decl_map(rule).values():
            value = _norm(value)
            for token in ROLES:
                if re.search(rf"var\({re.escape(token)}\)", value):
                    counts[token] += 1
    assert counts == {
        "--glass-brand-ink": 3,
        "--glass-brand-white": 3,
        "--glass-brand-stop": 5,
        "--glass-brand-avatar": 2,
        "--glass-brand-blur": 2,
    }


def test_the_replaced_literals_no_longer_appear_in_the_sheet():
    for rule in _rules():
        for prop, value in sheets.decl_map(rule).items():
            value = _norm(value)
            for literal in ROLES.values():
                assert literal not in value, (prop, value)


def test_no_important_in_the_glass_brand_sheet():
    flagged = [
        (_norm(rule.selector), prop)
        for rule in _rules()
        for prop, value in sheets.decl_map(rule).items()
        if "!important" in value
    ]
    assert flagged == []


def test_the_sheet_totals_are_pinned():
    rules = _rules()
    assert len(rules) == 29
    declarations = sum(len(sheets.decl_map(rule)) for rule in rules)
    # #9646: the stop square is a block box (+3 declarations over the glyph).
    assert declarations == 91
    important = sum(
        1 for rule in rules
        for value in sheets.decl_map(rule).values() if "!important" in value)
    assert important == 0
