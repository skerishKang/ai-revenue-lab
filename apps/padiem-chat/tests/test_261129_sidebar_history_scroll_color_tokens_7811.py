"""#7811 history scroll roles in the sidebar and its row paint."""
from collections import Counter
import re

from _support.calendar_palette import root_declarations, root_token_families, theme_declarations
from _support.claw_static import sheet
from css_rules import parse_rules

EXPECTED_TOKENS = {
    "--sidebar-history-scroll-scrollbar": "rgba(237,243,248,.35) transparent",
    "--sidebar-history-scroll-row-hover-bg": "rgba(255,255,255,.065)",
    "--sidebar-history-scroll-row-active-bg": "rgba(255,255,255,.12)",
    "--sidebar-history-scroll-section-edge": "1px solid rgba(230, 240, 250, .20)",
}

EXPECTED_CONSUMERS = [
    ("sidebar.css", "html body .app-shell .sidebar #historyList", "scrollbar-color", "var(--sidebar-history-scroll-scrollbar)"),
    ("sidebar-unified.css", "html:not([data-glass-mode]) body .app-shell .sidebar :is(.project-row, .history-row):is(:hover, :focus-within)", "background", "var(--sidebar-history-scroll-row-hover-bg)"),
    ("sidebar-unified.css", 'html:not([data-glass-mode]) body .app-shell .sidebar .project-row:has(.project-item[aria-current="true"])', "background", "var(--sidebar-history-scroll-row-active-bg)"),
    ("sidebar-unified.css", 'html body .app-shell .sidebar .history-row:has(.history-item[aria-current="page"])', "background", "var(--sidebar-history-scroll-row-active-bg)"),
    # #9556: 구분선은 구역 border-top에서 제목 행 ::before로 옮겨졌다.
    # 같은 토큰 소비자이며, 구역이 스크롤 막대 두께만큼 넓어져도 선 폭이
    # 함께 길어지지 않게 하기 위해서다.
    ("sidebar-history-scroll-edge.css", "html body .app-shell .sidebar #historySection:not([hidden]) > .section-heading-row::before", "border-top", "var(--sidebar-history-scroll-section-edge)"),
]


def test_family_roster_hash_and_original_values():
    groups = root_token_families()
    members = {name for name in groups["--sidebar"] if name.startswith("--sidebar-history-scroll-")}
    assert members == set(EXPECTED_TOKENS)
    roots = root_declarations()
    for name, value in EXPECTED_TOKENS.items():
        assert roots.get(name) == value, (name, value)
    for theme in ("light", "dark", "padiem-glass", "cinematic", "padiem-home"):
        assert not set(theme_declarations(theme)).intersection(EXPECTED_TOKENS), theme


def test_exact_original_selector_property_and_role_ownership():
    token_values = {f"var({name})" for name in EXPECTED_TOKENS}
    actual = [
        (name, selector, prop, value)
        for name in ("sidebar.css", "sidebar-unified.css", "sidebar-history-scroll-edge.css")
        for rule in parse_rules(sheet(name))
        for selector in rule.selectors
        for prop, value in rule.declarations.items()
        if value in token_values
    ]
    assert Counter(actual) == Counter(EXPECTED_CONSUMERS)
    assert len(actual) == len(EXPECTED_CONSUMERS)


def test_no_remaining_unthemed_colors():
    rules = [
        rule
        for name in ("sidebar.css", "sidebar-unified.css", "sidebar-history-scroll-edge.css")
        for rule in parse_rules(sheet(name))
    ]
    raw = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", re.I)
    for rule in rules:
        for prop, value in rule.declarations.items():
            if not prop.startswith("--") and not any("data-theme" in selector for selector in rule.selectors):
                assert not raw.search(value), (rule.selectors, prop, value)
