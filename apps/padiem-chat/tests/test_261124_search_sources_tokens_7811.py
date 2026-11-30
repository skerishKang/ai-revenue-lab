"""Style contract for #7811 C2's search-sources fixed navy palette.

Research summary and answer-source cards retain their fixed palette tokens,
except #9183's two source-ink tokens that are deliberately themed for text
contrast. All other source tokens and the reused ``--rich-response-inner-edge``
hairline remain theme-invariant. The test pins those distinctions rather
than allowing arbitrary theme overrides or literal colors in the sheet.

Raw sheet reads live in ``_support/calendar_palette.py``.
"""

from _support.calendar_palette import (
    search_sources_rules,
    tokens,
    unthemed_search_sources_literals,
)

SOURCES_TOKENS = {
    "--search-sources-active-edge": "rgba(31, 41, 55, 0.42)",
    "--search-sources-active-wash": "rgba(31, 41, 55, 0.07)",
    "--search-sources-summary-bg": "rgba(31, 41, 55, 0.035)",
    "--search-sources-summary-ink": "rgba(31, 41, 55, 0.66)",
    "--search-sources-answer-edge": "rgba(31, 41, 55, 0.11)",
    "--search-sources-link-wash": "rgba(31, 41, 55, 0.025)",
    "--search-sources-link-hover-wash": "rgba(31, 41, 55, 0.055)",
    "--search-sources-number-ink": "#253449",
    "--search-sources-copy-ink": "#394150",
}

REUSED_TOKENS = {
    "--rich-response-inner-edge": "rgba(31, 41, 55, 0.1)",
}


def test_all_tokens_hold_the_pre_change_literals_and_are_theme_invariant():
    found, overridden = tokens()
    for name, expected in {**SOURCES_TOKENS, **REUSED_TOKENS}.items():
        assert found.get(name) == expected, f"{name} = {found.get(name)}"
    # #9183 design change: only source ink is themed; all other palette invariants remain.
    assert {name for name in SOURCES_TOKENS | REUSED_TOKENS if name in overridden} == {
        "--search-sources-number-ink", "--search-sources-copy-ink",
    }


def test_search_sources_sheet_reads_through_every_token_not_literals():
    rules = search_sources_rules()
    values = [value for rule in rules for value in rule.declarations.values()]
    for name in SOURCES_TOKENS | REUSED_TOKENS:
        assert any(f"var({name})" in value for value in values), name
    assert unthemed_search_sources_literals() == []


def test_new_tokens_are_defined_only_in_the_token_file():
    text = "".join(
        f"{rule.selectors}{rule.declarations}" for rule in search_sources_rules()
    )
    for name in SOURCES_TOKENS:
        assert f"{name}:" not in text, name
