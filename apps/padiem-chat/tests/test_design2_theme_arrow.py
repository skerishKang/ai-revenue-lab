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
        assert any(value.startswith('var(--font-label, system-ui), ') and
                   value.index('"Segoe UI Symbol"') < value.index('"Noto Sans Symbols 2"') and
                   value.index('"Noto Sans Symbols 2"') < value.index('"DejaVu Sans"')
                   for value in options), label
