"""#7811 C3(261205) — padiem-bright-readability.css 잔여 정리 계약.

이번 정리에서 일어난 일:

* ``.sidebar .side-icon`` 덮개 규칙을 지웠다 — foundation의
  ``var(--side-icon-text)``가 light·padiem-home 블록에서 이미 ``--muted``와
  같은 값(#6f7079·#5a6578)을 가져 덮개가 지는 계산값을 바꾸지 않는다.
* ``.mini-badge`` 덮개의 ``color: var(--muted)``는 accessibility-polish.css의
  ``html:root .mini-badge`` !important에 항상 지는 죽은 선언이라 지웠다.
* 시네마틱 ``.starter``·``.composer``의 마지막 색 리터럴 4선언을 cinematic
  블록 토큰으로 옮겼다. 바탕 시트(styles.css)는 바이트 고정이라 규칙을 지우고
  바탕 선언을 var()로 바꾸는 절차를 쓰지 못하므로 규칙은 이 시트에 남는다.
* 나머지 규칙(밝은 사이드바 글자·입력창 단추·12px 소복사 바닥·모바일 테마
  고르기·390px 질문 줄)은 판정 표대로 유지한다.

전체 선언 다이제스트가 소스 순서를 고정하므로 값·순서·중요도가 바뀌면 여기서
실패한다.
"""
from __future__ import annotations

import hashlib
import json

from _support import theme_sheets as sheets

SHEET = "padiem-bright-readability.css"
TOKENS = "padiem-tokens.css"
BASELINE = "14fc28993dd8b28a716a583d3f8c7f399cfff7622222f11b6b4dbbe9bfc826ef"

#: cinematic 블록의 새 토큰 → 값(치환 전 리터럴 그대로).
NEW_FILM_TOKENS = {
    "--starter-film-canvas": (
        "linear-gradient(145deg, rgba(224,242,255,.10), rgba(255,255,255,.024)),"
        " rgba(7,11,18,.62)"),
    "--starter-film-edge": "rgba(136,201,255,.24)",
    "--starter-film-glow": "0 0 26px rgba(96,178,242,.10), inset 0 1px 0 rgba(255,255,255,.08)",
    "--composer-film-canvas": "linear-gradient(145deg, rgba(18,30,46,.8), rgba(8,11,17,.76))",
}
THEMES = ("light", "dark", "cinematic", "padiem-home", "padiem-glass")

#: 지운 덮개가 계산값을 바꾸지 않았음을 지키는 토큰 값(토큰 자체는 기존 것).
SIDE_ICON_TOKEN_VALUES = {
    "light": "#6f7079",
    "padiem-home": "#5a6578",
}


def test_new_film_tokens_hold_the_former_literals_in_cinematic_only() -> None:
    for token, value in NEW_FILM_TOKENS.items():
        assert sheets.token_value("cinematic", token) == value, token
        for theme in THEMES:
            if theme != "cinematic":
                assert sheets.token_value(theme, token) is None, (theme, token)


def test_cinematic_starter_and_composer_read_only_the_film_tokens() -> None:
    declared = {
        rule.selector.strip(): {decl.prop: decl.value for decl in rule.decls}
        for rule in sheets.rules(SHEET)
    }
    starter = declared['html[data-theme="cinematic"] .starter']
    assert starter == {
        "background": "var(--starter-film-canvas)",
        "border-color": "var(--starter-film-edge)",
        "box-shadow": "var(--starter-film-glow)",
    }
    composer = declared['html[data-theme="cinematic"] .composer']
    assert composer == {
        "background": "var(--composer-film-canvas)",
        "border-color": "var(--composer-film-edge)",
        "box-shadow": "var(--composer-film-glow)",
    }


def test_the_side_icon_override_stays_gone_and_the_token_still_carries_muted() -> None:
    for rule in sheets.rules(SHEET):
        assert ".side-icon" not in rule.selector, rule.selector
    for theme, value in SIDE_ICON_TOKEN_VALUES.items():
        assert sheets.token_value(theme, "--side-icon-text") == value, theme
        assert sheets.token_value(theme, "--muted") == value, theme


def test_the_mini_badge_override_keeps_only_the_winning_declarations() -> None:
    for rule in sheets.rules(SHEET):
        if ".mini-badge" in rule.selector:
            values = {decl.prop: decl.value for decl in rule.decls}
            assert set(values) == {"border-color", "background"}, values
            assert values["border-color"] == "var(--line)"
            assert values["background"] == "var(--panel)"


def test_the_sheet_keeps_its_dismantled_shape() -> None:
    rules = sheets.rules(SHEET)
    assert len(rules) == 17
    assert sum(len(rule.decls) for rule in rules) == 52
    assert not any(decl.important for rule in rules for decl in rule.decls)
    restored = [
        (
            rule.selector.strip(),
            [(decl.prop, decl.value, bool(decl.important)) for decl in rule.decls],
        )
        for rule in rules
    ]
    encoded = json.dumps(restored, ensure_ascii=False, separators=(",", ":"))
    assert hashlib.sha256(encoded.encode("utf-8")).hexdigest() == BASELINE
