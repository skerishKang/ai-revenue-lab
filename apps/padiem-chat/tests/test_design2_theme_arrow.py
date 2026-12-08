"""Preserve utility label lettering; only U+2192 uses symbol fallback."""
from _support.claw_static import sheet
from css_rules import declaration, find_rules_with_selector, parse_rules


def test_pdf_conversion_strings_are_unchanged():
    source = sheet("util-manifest.js")
    assert "PDF → Markdown" in source
    assert "PDF→MD" in source


def test_ascii_labels_inherit_original_theme_font():
    rules = parse_rules(sheet("util-app.css"))
    for selector in (".util-card-title", ".util-tool-chip"):
        matches = find_rules_with_selector(rules, selector)
        assert matches, selector
        assert all(declaration(rule, "font-family") is None for rule in matches), selector
    # #9566 PR2: the tool heading paint now comes from the common frame sheet.
    frame_rules = parse_rules(sheet("tool-frame.css"))
    title_matches = find_rules_with_selector(frame_rules, ".tool-title")
    assert title_matches
    assert all(declaration(rule, "font-family") is None for rule in title_matches)


def test_text_labels_remain_plain_dom_text_and_arrow_uses_css_fallback():
    source = sheet("util-app.js")
    assert "if (text !== undefined) node.textContent = text;" in source
    assert 'String(text).split("→")' not in source
    assert 'mark.setAttribute("style"' not in source
    rules = find_rules_with_selector(parse_rules(sheet("util-app.css")), ".util-card-cta")
    assert any((declaration(rule, "font-family") or "").startswith(
        'var(--font-label, system-ui), "Segoe UI Symbol"')
        for rule in rules)
