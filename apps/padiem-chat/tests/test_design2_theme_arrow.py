"""Theme-independent U+2192 glyph fallback on all utility navigation labels."""
from _support.claw_static import sheet
from css_rules import declaration, find_rules_with_selector, parse_rules


def test_pdf_conversion_arrow_is_preserved_in_navigation_content():
    source = sheet("util-manifest.js")
    assert 'PDF → Markdown' in source
    assert 'PDF→MD' in source


def test_arrow_glyph_fallback_covers_cards_chips_and_heading():
    css = parse_rules(sheet("util-app.css"))
    labels = (".util-card-title", ".util-card-cta", ".util-tool-heading", ".util-tool-chip")
    for label in labels:
        options = [declaration(rule, "font-family")
                   for rule in find_rules_with_selector(css, label)
                   if declaration(rule, "font-family")]
        assert options, label
        assert any('"Segoe UI Symbol"' in value and
                   '"Noto Sans Symbols 2"' in value and
                   '"DejaVu Sans"' in value for value in options), label
