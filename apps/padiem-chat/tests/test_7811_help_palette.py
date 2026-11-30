"""#7811 help palette values, consumers and standalone tutorial compatibility."""

from _support.calendar_palette import THEMES, root_declarations, root_token_families, theme_declarations
from _support.claw_static import sheet
from css_rules import find_rules_with_selector, parse_rules

PALETTE = {
    "--help-link-ink": "color-mix(in srgb, var(--text) 80%, var(--primary-bg) 20%)",
    "--help-navy-soft": "rgba(53, 89, 119, .08)",
    "--help-navy-line-soft": "rgba(53, 89, 119, .22)",
    "--help-on-navy": "#fff",
    "--help-section-shadow": "0 10px 30px rgba(23, 33, 42, .04)",
    "--help-fallback-text": "#19191d",
    "--help-fallback-bg": "#f8f8fb",
    "--help-fallback-panel": "#fff",
    "--help-fallback-muted": "#6f7079",
    "--help-fallback-gold": "#efc984",
}
PAINT = {
    ".chat-help-body": {"color": "var(--text, var(--help-fallback-text))",
                        "background": "var(--bg, var(--help-fallback-bg))"},
    ".chat-help-skip": {"background": "var(--panel, var(--help-fallback-panel))"},
    ".chat-help-header": {"background": "var(--panel, var(--help-fallback-panel))"},
    ".chat-help-brand-mark": {"color": "var(--help-on-navy)"},
    ".chat-help-back": {"color": "var(--help-on-navy)"},
    ".chat-help-back:hover": {"color": "var(--help-on-navy)"},
    ".chat-help-lede": {"color": "var(--muted, var(--help-fallback-muted))"},
    ".chat-help-toc": {"background": "var(--panel, var(--help-fallback-panel))"},
    ".chat-help-section": {"background": "var(--panel, var(--help-fallback-panel))",
                           "box-shadow": "var(--help-section-shadow)"},
    ".chat-help-desc": {"color": "var(--text, var(--help-fallback-text))"},
    ".chat-help-detail": {"color": "var(--muted, var(--help-fallback-muted))"},
    ".chat-help-caution": {
        "border-left": "3px solid var(--gold, var(--help-fallback-gold))",
        "background": "var(--bg, var(--help-fallback-bg))",
        "color": "var(--text, var(--help-fallback-text))",
    },
    ".chat-help-caution code": {"background": "var(--bg, var(--help-fallback-bg))"},
    ".chat-help-detail code": {"background": "var(--bg, var(--help-fallback-bg))"},
    ".chat-help-say:hover": {"color": "var(--help-on-navy)"},
    ".chat-help-say:focus-visible": {"color": "var(--help-on-navy)"},
    ".chat-help-command": {"background": "var(--bg, var(--help-fallback-bg))"},
    ".chat-help-foot": {"color": "var(--muted, var(--help-fallback-muted))"},
}


def test_help_palette_pins_original_values_and_theme_inheritance():
    root = root_declarations()
    assert root_token_families()["--help"] == set(PALETTE)
    assert {name: root[name] for name in PALETTE} == PALETTE
    for theme in THEMES:
        assert PALETTE.keys().isdisjoint(theme_declarations(theme)), theme


def test_help_color_tokens_keep_the_exact_consumer_roles():
    rules = parse_rules(sheet("help.css"))
    for selector, properties in PAINT.items():
        matches = [rule for rule in find_rules_with_selector(rules, selector) if rule.media is None]
        assert len(matches) == 1, selector
        assert {name: matches[0].declarations.get(name) for name in properties} == properties
    assert not any(PALETTE.keys() & rule.declarations.keys() for rule in rules)
