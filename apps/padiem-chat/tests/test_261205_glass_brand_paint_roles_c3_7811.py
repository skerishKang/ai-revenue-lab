"""#7811 C3(261205) — glass brand sheet의 잔여 색 리터럴 계약.

``padiem-glass-brand-polish.css``에 남아 있던 색 리터럴 26선언 가운데 24선언을
glass 블록 토큰으로 옮겼다. 남은 2선언은 var()를 품은 값(작성기 그라디언트,
포커스 그림자의 ``--inset-veil-mist``)이라 원래 자리에 둔다. 덮개 규칙은 지우지
않았다 — 이 시트의 규칙은 styles.css(바이트 고정)와 상태별 시트가 칠하는 같은
요소 위에서 유리 테마의 값을 정하는 유일한 소유자다.

``!important``는 원래 없었고 추가하지 않았다. 규칙 29·선언 88은 변하지 않았다.

#9646에서 정지 아이콘을 글자에서 블록 상자로 바꾸고 보내기 숨김 규칙의
범위를 넓혀 선언이 91개가 됐고 기준 해시를 갱신했다.
"""
from __future__ import annotations

import hashlib
import json
import re

from _support import theme_sheets as sheets

SHEET = "padiem-glass-brand-polish.css"
THEMES = ("light", "dark", "cinematic", "padiem-home", "padiem-glass")
BASELINE = "1f72335b3c392d86623d3eb052944835195d0a4e10eb4f281d1c789ea47f9bc9"

#: 새 토큰 → 값(치환 전 리터럴 그대로).
NEW_ROLES = {
    "--glass-brand-avatar-edge": "rgba(255, 255, 255, .48)",
    "--glass-brand-avatar-fill": "rgba(73, 84, 94, .52)",
    "--glass-brand-avatar-shadow": (
        "0 10px 26px rgba(17, 25, 33, .12), inset 0 1px 0 rgba(255, 255, 255, .16)"),
    "--glass-composer-focus-edge": "rgba(79, 91, 101, .22)",
    "--glass-composer-flat-fill": "rgba(249, 251, 252, .94)",
    "--glass-control-edge-faint": "rgba(45, 69, 87, .08)",
    "--glass-stop-fill": "rgba(47, 57, 66, .90)",
    "--glass-stop-shadow": "0 8px 22px rgba(16, 24, 32, .18)",
    "--glass-stop-hover-fill": "rgba(37, 46, 54, .96)",
    "--glass-error-edge": "rgba(126, 48, 48, .24)",
    "--glass-error-canvas": (
        "linear-gradient(155deg, rgba(255, 249, 249, .96), rgba(246, 229, 229, .90))"),
    "--glass-error-ink": "#5f2929",
    "--glass-error-shadow": "0 12px 28px rgba(73, 35, 35, .08)",
    "--glass-error-strong-ink": "#7f2828",
    "--glass-error-copy-ink": "#633333",
    "--glass-error-retry-edge": "rgba(126, 48, 48, .28)",
    "--glass-error-retry-fill": "rgba(255, 255, 255, .82)",
    "--glass-error-retry-ink": "#762626",
    "--glass-error-retry-glint": "inset 0 1px 0 rgba(255, 255, 255, .80)",
    "--glass-error-retry-hover-edge": "rgba(126, 48, 48, .40)",
}

#: 값이 다른 시트 토큰과 정확히 같아 재사용한 것(glass 블록에 새로 정의하지 않는다).
REUSED_ROLES = {
    "--glass-control-mist": "rgba(255, 255, 255, .26)",
    "--glass-control-ink": "#25333e",
    "--glass-input-placeholder-ink": "rgba(37, 48, 58, .48)",
    # 첫 화면 입력창 그림자 — 유리 대화 상태가 첫 화면 값을 그대로 쓴다(#8007).
    "--composer-home-shadow": (
        "inset 0 1px 0 rgba(255, 255, 255, .07), 0 22px 64px rgba(0, 0, 0, .22), "
        "0 0 0 1px rgba(136, 201, 255, .035)"),
}

#: var()를 품어 토큰으로 옮기지 않기로 남긴 선언.
KEPT_LITERAL_DECLS = {
    ("box-shadow", (
        "0 20px 54px rgba(28, 36, 44, .16), inset 0 1px 0 rgba(255, 255, 255, .80), "
        "0 0 0 1px var(--inset-veil-mist)")),
    ("background", (
        "linear-gradient(165deg, rgba(255, 255, 255, .94), "
        "var(--glass-composer-surface))")),
}


def test_new_roles_live_only_in_the_glass_block_with_exact_values() -> None:
    for token, value in NEW_ROLES.items():
        assert sheets.token_value("padiem-glass", token) == value, token
        for theme in THEMES:
            if theme != "padiem-glass":
                assert sheets.token_value(theme, token) is None, (theme, token)


def test_reused_roles_keep_their_values_and_gain_no_glass_copy() -> None:
    # --composer-home-shadow는 :root에 살고 glass 블록은 덮지 않는다 — 유리
    # 대화 상자가 첫 화면 그림자를 그대로 읽는다는 재사용 근거다.
    roots = [
        rule for rule in sheets.rules("padiem-tokens.css")
        if rule.selector.strip() == ":root"
    ]
    assert roots, "no :root block"
    root_values = {
        decl.prop: decl.value
        for rule in roots for decl in rule.decls
    }
    for token, value in REUSED_ROLES.items():
        if token == "--composer-home-shadow":
            assert root_values.get(token) == value, token
            assert sheets.token_value("padiem-glass", token) is None, token
        else:
            assert sheets.token_value("padiem-glass", token) == value, token


def test_the_sheet_reads_each_new_role_exactly_once() -> None:
    counts = {token: 0 for token in NEW_ROLES}
    for rule in sheets.rules(SHEET):
        for value in sheets.decl_map(rule).values():
            for token in NEW_ROLES:
                if re.search(rf"var\({re.escape(token)}\)", value):
                    counts[token] += 1
    assert set(counts.values()) == {1}, counts


def test_only_the_var_bearing_values_keep_literals() -> None:
    found = []
    for rule in sheets.rules(SHEET):
        for decl in rule.decls:
            if re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", decl.value):
                if decl.prop.startswith("--"):
                    continue
                found.append((decl.prop, " ".join(decl.value.split())))
    assert set(found) == KEPT_LITERAL_DECLS, found
    for _prop, value in found:
        assert "var(" in value


def test_sheet_totals_and_importants_are_pinned() -> None:
    rules = sheets.rules(SHEET)
    assert len(rules) == 29
    # #9646: the stop square is a block box (+3 declarations over the glyph).
    assert sum(len(rule.decls) for rule in rules) == 91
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
