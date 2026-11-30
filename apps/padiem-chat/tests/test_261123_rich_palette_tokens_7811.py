"""Style contract for #7811 C2's rich fixed-palette tokens.

Rich content retains fixed palette tokens for code, tables, and other surfaces.
#9183 intentionally changes only the three source text tokens to five-theme
opaque colors for readability on bright and glass backgrounds. These tests
pin the root fallback values, exact allowed theme overrides, and token reads.
Raw reads live in ``_support/calendar_palette.py``'s sibling helper.
"""

from _support.calendar_palette import tokens, rich_rules

RICH_TOKENS = {
    "--rich-text": "rgba(247, 249, 252, .91)",
    "--rich-heading-text": "#fff",
    "--rich-quote-border": "rgba(239, 201, 132, .38)",
    "--rich-code-border": "rgba(255, 255, 255, .12)",
    "--rich-code-bg": "rgba(8, 9, 11, .76)",
    "--rich-edge": "rgba(255, 255, 255, .10)",
    "--rich-code-pre-bg": "rgba(3, 4, 6, .86)",
    "--rich-code-text": "#e8edf3",
    "--rich-table-bg": "rgba(8, 9, 11, .66)",
    "--rich-table-text": "rgba(247, 249, 252, .88)",
    "--rich-table-edge": "rgba(255, 255, 255, .08)",
    "--rich-table-head-text": "rgba(255, 255, 255, .9)",
    "--rich-research-text": "rgba(255, 255, 255, .5)",
    "--rich-link-hover-bg": "rgba(255, 255, 255, .065)",
    "--rich-source-number": "#252a35",
    "--rich-source-strong": "#19191d",
    "--rich-source-small": "#394150",
    "--rich-card-hover-border": "rgba(255, 255, 255, .20)",
    "--rich-composer-fade": "linear-gradient(to bottom, transparent, rgba(6, 7, 9, .88) 39%, #06080d 76%)",
    "--rich-composer-border": "rgba(255, 255, 255, .17)",
    "--rich-composer-bg-wash": "rgba(255, 255, 255, .08)",
    "--rich-composer-bg-end": "rgba(8, 9, 11, .90)",
    "--rich-composer-shadow": "inset 0 1px 0 rgba(255, 255, 255, .07), 0 30px 90px rgba(0, 0, 0, .48)",
    "--rich-composer-note": "rgba(255, 255, 255, .30)",
}

THEMES = ("dark", "light", "cinematic", "padiem-home", "padiem-glass")


def test_rich_tokens_defined_once_with_the_literal_values():
    found, overridden = tokens()
    for name, expected in RICH_TOKENS.items():
        assert found.get(name) == expected, f"{name} = {found.get(name)}"
    # #7811 C3: 대화 상태 입력창 토큰 4개는 이제 테마 블록이 값을 준다(light·
    # padiem-home, 페이드는 dark도). 그 값은
    # test_261124_themes_composer_c3_7811.py가 고정하고, 나머지는 계속 테마 불변이다.
    themed_by_c3 = {
        "--rich-composer-fade", "--rich-composer-border",
        "--rich-composer-shadow", "--rich-composer-note",
        # #9183 owner-reviewed design: source ink now intentionally varies by theme.
        "--rich-source-number", "--rich-source-strong", "--rich-source-small",
    }
    assert {name for name in RICH_TOKENS if name in overridden} == themed_by_c3


def test_rich_sheet_reads_through_tokens_not_literals():
    rules = rich_rules()
    for name in RICH_TOKENS:
        assert any(f"var({name})" in value for rule in rules for value in rule.declarations.values()), name
    from _support.calendar_palette import unthemed_rich_literals

    assert unthemed_rich_literals() == []


def test_no_theme_redeclares_a_rich_token():
    found, _ = tokens()
    assert found
    for name in RICH_TOKENS:
        assert name in found
