"""Style contract for #7811 C3 — glass gutter-alignment sheet reads role tokens.

``padiem-glass-gutter-alignment.css`` 반복되는 간격 값을 역할 토큰으로 옮긴다:

* 아바타 폭 ``32px``는 ``--glass-brand-avatar``(32px)로 이미 정의돼 있어
  재사용한다(``grid-template-columns``와 계산식 각 1회).
* ``var()``를 품은 ``calc(100% + var(--padiem-chat-inner-gutter))``는 토큰으로 빼지 않는다.
  사용자 정의 속성 안의 ``var()``는 그 속성을 정의한 요소(``html``)의 값으로 정해져서, 안쪽
  요소가 ``--padiem-chat-inner-gutter``를 바꿔도 따라가지 않는다(#7811 C3 1920 화면 시험 실패).

``!important``는 없으며 추가하지 않았다. 동일한 선언 블록은 없어 병합 대상이 없다.
시트는 기존 ``--padiem-chat-meta-gap``·``--padiem-chat-inner-gutter`` 토큰을
계속 읽는다.
"""
from __future__ import annotations

import re

from _support import theme_sheets as sheets

SHEET = "padiem-glass-gutter-alignment.css"
TOKENS = "padiem-tokens.css"
THEME = "padiem-glass"

ROLES = {
    "--glass-brand-avatar": "32px",
}

APP_SHELL = (
    'html[data-theme="padiem-glass"] body .app-shell:is([data-state="chat"],'
    '[data-state="claw"])')
CHAT_APP_SHELL = 'html[data-theme="padiem-glass"] body .app-shell[data-state="chat"]'
ASSISTANT_MESSAGE = APP_SHELL + ' .assistant-message'
ASSISTANT_META = APP_SHELL + ' .assistant-meta'
ERROR_BOX = APP_SHELL + ' .error-box'
RICH_RESPONSE = CHAT_APP_SHELL + ' .assistant-content > .rich-response'
ERROR_BOX_CONTENT = CHAT_APP_SHELL + ' .assistant-content > .error-box'
USER_MESSAGE = CHAT_APP_SHELL + ' .user-message'
MESSAGE_BUBBLE = USER_MESSAGE + ' .message-bubble'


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
        ASSISTANT_MESSAGE: {
            "grid-template-columns": "var(--glass-brand-avatar) minmax(0, 1fr)",
            "gap": "var(--padiem-chat-meta-gap)",
        },
        RICH_RESPONSE: {
            "width": "calc(100% + var(--padiem-chat-inner-gutter))",
            "max-width": "none",
        },
        ERROR_BOX_CONTENT: {
            "box-sizing": "border-box",
            "width": "calc(100% - var(--glass-brand-avatar) - var(--padiem-chat-meta-gap))",
            "max-width": "100%",
            "min-width": "0",
        },
        USER_MESSAGE: {
            "width": "calc(100% + var(--padiem-chat-inner-gutter))",
            "padding-left": "clamp(36px, 8vw, 96px)",
        },
    }
    for selector, declarations in expected.items():
        prop = "width" if selector == USER_MESSAGE else None
        assert _decls(_rule_for(selector, prop)) == declarations, selector


def test_the_sheet_reads_each_role_exactly_as_often_as_the_literals_it_replaced():
    counts = {token: 0 for token in ROLES}
    for rule in _rules():
        for value in sheets.decl_map(rule).values():
            value = _norm(value)
            for token in ROLES:
                if re.search(rf"var\({re.escape(token)}\)", value):
                    counts[token] += 1
    assert counts == {"--glass-brand-avatar": 2}


def test_the_replaced_literals_no_longer_appear_in_the_sheet():
    for rule in _rules():
        for prop, value in sheets.decl_map(rule).items():
            value = _norm(value)
            for literal in ROLES.values():
                assert literal not in value, (prop, value)


def test_no_important_in_the_gutter_alignment_sheet():
    flagged = [
        (_norm(rule.selector), prop)
        for rule in _rules()
        for prop, value in sheets.decl_map(rule).items()
        if "!important" in value
    ]
    assert flagged == []


def test_the_sheet_totals_are_pinned():
    rules = _rules()
    assert len(rules) == 18
    declarations = sum(len(sheets.decl_map(rule)) for rule in rules)
    assert declarations == 29
    important = sum(
        1 for rule in rules
        for value in sheets.decl_map(rule).values() if "!important" in value)
    assert important == 0


def test_every_selector_is_rooted_in_the_glass_theme():
    selectors = [part for rule in _rules() for part in _split(rule.selector)]
    assert selectors
    assert all(
        part.startswith('html[data-theme="padiem-glass"]') for part in selectors
    ), [part for part in selectors if not part.startswith('html[data-theme="padiem-glass"]')]


def test_the_sheet_has_no_colour_literals():
    for rule in _rules():
        for prop, value in sheets.decl_map(rule).items():
            value = _norm(value)
            assert not re.search(r"#[0-9a-fA-F]{3,8}\b", value), (prop, value)
            assert not re.search(r"\b(?:rgba?|hsla?)\(", value), (prop, value)


def _all_values(prop: str, selector: str | None = None) -> list[str]:
    return [
        _norm(value)
        for rule in _rules()
        if selector is None or _norm(rule.selector) == selector
        for name, value in sheets.decl_map(rule).items()
        if name == prop
    ]


def test_layout_token_definitions_and_media_overrides_keep_their_exact_values():
    assert _all_values("--padiem-chat-meta-gap") == ["12px", "10px"]
    assert _all_values("--padiem-chat-inner-gutter") == [
        "clamp(24px, 2.5vw, 35px)",
        "clamp(14px, 4vw, 24px)",
    ]
    assert _all_values("--padiem-chat-reading-measure") == ["76ch"]
    assert _all_values("padding-left", USER_MESSAGE) == [
        "clamp(36px, 8vw, 96px)",
        "30px",
        "24px",
    ]
    assert _all_values("max-width", MESSAGE_BUBBLE) == [
        "min(660px, 88%)",
        "min(620px, 92%)",
    ]
