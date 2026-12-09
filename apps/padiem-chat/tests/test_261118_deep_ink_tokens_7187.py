"""#7187 6차 — 짙은 남 잉크 글자/선택 칸 토큰.

남은 색 리터럴 전수표에서 값 ``#1a2230`` 묶음(13선언·3시트)을 쓰임새별 두
토큰으로 옮긴다.

* ``--text-deep-ink`` — 글자 11선언(padiem-home 톱니·tooltip).
* ``--swatch-deep-ink`` — 선택된 테마 칸 배경·테두리 2선언.

값은 치환 전 리터럴 그대로고 테마 블록에서는 덮지 않는다(모든 사용처가
같은 값). 이 값은 padiem-home의 ``--text``와 같지만 역할이 다르므로 별도
토큰으로 둔다(``--user-bubble-bg`` 선례). 사이드바 시트와 ``padiem-glass.css``는
건드리지 않는다.
"""
from __future__ import annotations

# #8060: shipped reads live in _support; assertions stay here.
from _support.theme_sheets import rule_declarations, token_value
from _support.token_foundation_source import index_html, read_static, tokens_css

import re
from collections import Counter
from pathlib import Path

from css_rules import parse_rules

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
TOKENS = STATIC / "padiem-tokens.css"

ROOT_TOKENS = {
    "--text-deep-ink": "#1a2230",
    "--swatch-deep-ink": "#1a2230",
}

CHANGED = {
    "padiem-themes.css": {
        # #7811 C3: padiem-home 입력칸 글자색 두 줄이 이 시트를 떠났다. 대화 상태의
        # !important 줄은 기본 규칙과 값이 같은 중복이라 걷어 냈고(2 → 1), 기본
        # 규칙(.composer textarea)은 바탕 규칙이 읽는 --surfaces-composer-text의
        # padiem-home 값(var(--text-deep-ink))으로 옮겼다(8 → 7). 이어서 시작 카드
        # 제목(.starter strong) 한 줄이 떠났다(7 → 6): 바탕 규칙이 읽는
        # --panel-text-max 의 padiem-home 값(var(--text) = #1a2230)과 같은 값을
        # 되풀이하던 줄이다. #7811 후속: 남은 카드 잉크 1곳의 불필요한
        # !important만 제거해 정상 선언 7곳으로 합쳤다(전체 사용처는 여전히 7곳).
        # Message C3 shares the avatar declaration and moves result-card ink to its role.
        ("color", "var(--text-deep-ink)"): 5,
    },
    # #7811 C6: padiem-home 선택 칸의 두 선언은 ID 특이성 규칙에 늘 져서
    # 칠해진 적이 없다. 덮개 규칙을 지웠고 토큰 값은 아래 계약에서 그대로 핀다.
}

LITERAL = "#1a2230"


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


def test_the_declarations_consume_the_right_role() -> None:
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
    # 13선언으로 옮겼고(#7187 6차), #7811 C3에서 3선언, C6에서 2선언이 떠났다.
    assert total == 5


def test_home_avatar_and_result_cards_keep_the_original_deep_ink() -> None:
    shared_avatar = (
        # #9612: 로고 마크가 테마별 덮개로 돌아왔다(마크+아바타 한 규칙).
        # 색 잉크(--text-deep-ink)는 아바타가 그대로 읽는다.
        'html[data-theme="padiem-home"] .brand-mark,\nhtml[data-theme="padiem-home"] .assistant-avatar'
    )
    assert rule_declarations("padiem-themes.css", shared_avatar)["color"] == "var(--text-deep-ink)"

    cards = rule_declarations("padiem-surfaces.css", ".source-card,\n.rich-block,\n.output-card")
    assert cards["color"] == "var(--surfaces-result-card-ink, var(--surfaces-card-text))"
    assert token_value("padiem-home", "--surfaces-result-card-ink") == "var(--text-deep-ink)"
    assert token_value("light", "--surfaces-result-card-ink") == "var(--text)"
    for theme in ("dark", "padiem-glass", "cinematic"):
        assert token_value(theme, "--surfaces-result-card-ink") is None


def test_swapping_the_tokens_back_returns_the_original_literal() -> None:
    for sheet, expected in CHANGED.items():
        for (prop, value) in expected:
            restored = value
            for name, literal in ROOT_TOKENS.items():
                restored = restored.replace(f"var({name})", literal)
            assert LITERAL in restored, (sheet, prop, value)


def test_no_deep_ink_literal_remains_in_the_changed_sheets() -> None:
    for sheet in CHANGED:
        text = read_static(sheet)
        assert LITERAL not in text, sheet


def test_each_token_stays_in_its_own_property_family() -> None:
    for sheet in CHANGED:
        for rule in parse_rules(read_static(sheet)):
            for prop, value in rule.declarations.items():
                if "--text-deep-ink" in value:
                    assert prop == "color", (sheet, prop)
                if "--swatch-deep-ink" in value:
                    assert prop in ("background", "border-color"), (sheet, prop)


def test_consumers_load_tokens_first() -> None:
    index = index_html()
    for sheet in CHANGED:
        link = "./" + sheet
        assert link in index, sheet
        assert index.index("padiem-tokens.css") < index.index(link), sheet


def test_sidebar_sheets_and_glass_sheet_stay_out() -> None:
    for sheet in ("padiem-glass.css", "sidebar.css"):
        text = read_static(sheet)
        for name in ROOT_TOKENS:
            assert name not in text, (sheet, name)


def test_deep_ink_roles_survive_the_removed_dead_selector() -> None:
    # #7811 C6: the two settings-sheet consumers were dead declarations.
    # The role keeps its exact pre-change value, the painted home chip now
    # resolves through --accent-strong in its own block, and the role is not
    # redefined by any other theme block.
    settings = read_static("padiem-settings.css")
    assert "var(--swatch-deep-ink)" not in settings
    assert 'html[data-theme="padiem-home"] .theme-option[aria-pressed="true"]' not in settings
    rules = parse_rules(tokens_css())
    root = next(r for r in rules if r.media is None and ":root" in r.selectors)
    assert root.declarations.get("--swatch-deep-ink") == "#1a2230"
    for rule in rules:
        if rule.media is not None or any("data-theme" in s for s in rule.selectors):
            assert "--swatch-deep-ink" not in rule.declarations, rule.selectors
    home = next(r for r in rules if 'html[data-theme="padiem-home"]' in r.selectors)
    # #9566: padiem-home도 다섯 테마 공용 값(--accent-strong #26587e)을 명시한다
    # (foundation :root의 자체 기본값과 같은 이름을 분리하기 위한 고정).
    assert home.declarations.get("--accent-strong") == "#26587e"
    assert root.declarations.get("--accent-strong") == "#26587e"
