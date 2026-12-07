"""#7187 7차 — 옅은 안개(면·글자·선·하이라이트) 토큰.

남은 색 리터럴 전수표에서 값 ``rgba(255, 255, 255, .34)`` 묶음(12선언·5시트)을
쓰임새별 네 토큰으로 옮긴다.

* ``--surface-veil-mist`` — 배경 6선언(#8001에서 glass 닫기 단추 1선언이
  --card-bg 한 판 토큰으로 바뀌며 계약에서 빠졌다).
* ``--text-veil-mist`` — 글자 2선언(별도 계약: test_261118_white_veil_text_tokens_7187).
* ``--line-veil-mist`` — 테두리 3선언.
* ``--inset-veil-mist`` — ``0 0 0 1px`` 하이라이트 1선언.

값은 치환 전 리터럴 그대로고 테마 블록에서는 덮지 않는다. 6차 댓글에 적은
덮어쓰기 후보 7선언은 이번에도 값만 옮기고 화면은 그대로다. 사이드바 시트와
``padiem-glass.css``는 건드리지 않는다.
"""
from __future__ import annotations

# #8060: shipped reads live in _support; assertions stay here.
from _support.token_veil_source import admin_models_css, index_html, read, read_static, tokens_css

import re
from collections import Counter
from pathlib import Path

from css_rules import parse_rules

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
TOKENS = STATIC / "padiem-tokens.css"

ROOT_TOKENS = {
    "--surface-veil-mist": "rgba(255, 255, 255, .34)",
    "--text-veil-mist": "rgba(255, 255, 255, .34)",
    "--line-veil-mist": "rgba(255, 255, 255, .34)",
    "--inset-veil-mist": "rgba(255, 255, 255, .34)",
}

CHANGED = {
    "claw-focus-layout.css": {
        ("background", "var(--surface-veil-mist)"): 6,
    },
    "padiem-cinematic-workspace.css": {
        # #8340: 이 시트의 mist 캡을 제거했다(다른 시트 규칙이 이긴다).
        # The attachment caption already uses the workspace contrast rule.
        ("color", "var(--text-veil-mist)"): 1,
        # 7811 C5: primary 단추 hover 테두리는 기본 규칙의 우선 표시에 늘 져서
        # 칠해진 적이 없어 지웠다.
    },
    "padiem-glass-brand-polish.css": {
        # #8008 16차: 값만 단정한다. 중요도 캡은 계산값을 바꾸지 않는 구현 detail.
        ("box-shadow", "0 20px 54px rgba(28, 36, 44, .16), inset 0 1px 0 rgba(255, 255, 255, .80), 0 0 0 1px var(--inset-veil-mist)"): 1,
    },
    # #7811 C6: 설정 시트의 mist 테두리 선언은 ID 특이성 규칙에 늘 져서
    # 칠해진 적이 없다. 덮개 규칙을 지웠고 토큰 값은 아래 계약에서 그대로 핀다.
}

LITERALS = ("rgba(255, 255, 255, .34)", "rgba(255,255,255,.34)")


def test_root_tokens_hold_the_pre_change_literal() -> None:
    rules = parse_rules(tokens_css())
    root = next(r for r in rules if r.media is None and ":root" in r.selectors)
    for name, literal in ROOT_TOKENS.items():
        assert root.declarations.get(name) == literal, name


def test_no_theme_block_overrides_the_tokens() -> None:
    for rule in parse_rules(tokens_css()):
        themed = rule.media is not None or any("data-theme" in s for s in rule.selectors)
        if themed:
            for name in ROOT_TOKENS:
                assert name not in rule.declarations, (rule.selectors, name)


def test_the_twelve_declarations_consume_the_right_role() -> None:
    total = 0
    for sheet, expected in CHANGED.items():
        actual: Counter = Counter()
        for rule in parse_rules(read_static(sheet)):
            for prop, value in rule.declarations.items():
                normalized = re.sub(r"\s+", " ", value).strip()
                if any(name in normalized for name in ROOT_TOKENS):
                    actual[(prop, normalized)] += 1
        assert actual == Counter(expected), sheet
        total += sum(actual.values())
    assert total == 8


def test_attachment_caption_keeps_the_workspace_contrast_color() -> None:
    rules = parse_rules(read_static("padiem-cinematic-workspace.css"))
    colors = [
        (rule.media, rule.declarations["color"])
        for rule in rules
        if ".attachment-copy small" in rule.selectors and "color" in rule.declarations
    ]
    assert colors == [(None, "var(--ws-small-text-ink, var(--ws-control-muted-text)) !important")]

    root = next(rule for rule in parse_rules(tokens_css()) if rule.media is None and ":root" in rule.selectors)
    assert root.declarations["--ws-control-muted-text"] == "rgba(255, 255, 255, .52)"


def test_swapping_the_tokens_back_returns_the_original_literal() -> None:
    for sheet, expected in CHANGED.items():
        for (prop, value) in expected:
            restored = value
            for name, literal in ROOT_TOKENS.items():
                restored = restored.replace(f"var({name})", literal)
            assert any(literal in restored for literal in LITERALS), (sheet, prop, value)


def test_no_mist_literal_remains_in_the_changed_sheets() -> None:
    for sheet in CHANGED:
        text = read_static(sheet)
        for literal in LITERALS:
            assert literal not in text, (sheet, literal)


def test_each_token_stays_in_its_own_property_family() -> None:
    for sheet in CHANGED:
        for rule in parse_rules(read_static(sheet)):
            for prop, value in rule.declarations.items():
                if "--surface-veil-mist" in value:
                    assert prop.startswith("background"), (sheet, prop)
                if "--text-veil-mist" in value:
                    assert prop == "color", (sheet, prop)
                if "--line-veil-mist" in value:
                    assert prop.startswith("border"), (sheet, prop)
                if "--inset-veil-mist" in value:
                    assert prop.startswith("box-shadow"), (sheet, prop)


def test_consumers_load_tokens_first() -> None:
    index = index_html()
    for sheet in CHANGED:
        link = "./" + sheet
        assert link in index, sheet
        assert index.index("padiem-tokens.css") < index.index(link), sheet


def test_sidebar_sheets_and_glass_sheet_stay_out() -> None:
    for sheet in ("padiem-glass.css", "sidebar-unified.css", "sidebar.css"):
        text = read_static(sheet)
        for name in ROOT_TOKENS:
            assert name not in text, (sheet, name)


def test_mist_role_survives_the_removed_dead_selector() -> None:
    # #7811 C6: the settings-sheet mist border could never win against the
    # ID-specificity .settings-choice rule. Its role keeps the exact original
    # value, no theme block redefines it, and the painted glass chip reads the
    # unified --accent-strong (#26587e, #9566).
    settings = read_static("padiem-settings.css")
    assert "var(--line-veil-mist)" not in settings
    assert 'html[data-theme="padiem-glass"] .theme-option[aria-pressed="true"]' not in settings
    rules = parse_rules(tokens_css())
    root = next(r for r in rules if r.media is None and ":root" in r.selectors)
    assert root.declarations.get("--line-veil-mist") == "rgba(255, 255, 255, .34)"
    for rule in rules:
        if rule.media is not None or any("data-theme" in s for s in rule.selectors):
            assert "--line-veil-mist" not in rule.declarations, rule.selectors
    glass = next(r for r in rules if 'html[data-theme="padiem-glass"]' in r.selectors)
    assert glass.declarations.get("--accent-strong") == "#26587e"
