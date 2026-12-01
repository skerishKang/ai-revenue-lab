"""#7811 model management extension colors: original selectors, values, priority and roles."""
from collections import Counter
import re
from _support.claw_static import sheet
from _support.calendar_palette import root_declarations, root_token_families, theme_declarations
from css_rules import parse_rules

EXPECTED_TOKENS = {'--admin-model-ext-field-bg': '#fff',
 '--admin-model-ext-field-edge': '1px solid #dee5ef',
 '--admin-model-ext-field-focus-edge': '#8cabec',
 '--admin-model-ext-field-focus-shadow': '0 0 0 3px #eaf0ff',
 '--admin-model-ext-field-text': '#243b59',
 '--admin-model-ext-form-label-text': '#73849b',
 '--admin-model-ext-scroll-edge': '1px solid #e8edf4',
 '--admin-model-ext-status-bad-text': '#bb4f55',
 '--admin-model-ext-status-good-text': '#1d936e',
 '--admin-model-ext-status-text': '#7d8ea3',
 '--admin-model-ext-status-warn-text': '#b8731b',
 '--admin-model-ext-subhead-text': '#465c76',
 '--admin-model-ext-tab-focus-ring': '2px solid #3976d7',
 '--admin-model-ext-tab-hover-bg': '#e2eaf6',
 '--admin-model-ext-tab-hover-text': '#2f4b6d',
 '--admin-model-ext-tab-selected-shadow': '0 2px 8px #243f6714',
 '--admin-model-ext-tab-selected-text': '#1d2d45',
 '--admin-model-ext-tab-text': '#5c7188',
 '--admin-model-ext-tabs-bg': '#eef3fa',
 '--admin-model-ext-tabs-edge': '1px solid #e2e9f3',
 '--admin-model-ext-value-text': '#8e9bad'}

EXPECTED_CONSUMERS = [('.ext-tabs', 'background', 'var(--admin-model-ext-tabs-bg)'),
 ('.ext-tabs', 'border', 'var(--admin-model-ext-tabs-edge)'),
 ('.ext-tab', 'color', 'var(--admin-model-ext-tab-text)'),
 ('.ext-tab:hover', 'background', 'var(--admin-model-ext-tab-hover-bg)'),
 ('.ext-tab:hover', 'color', 'var(--admin-model-ext-tab-hover-text)'),
 ('.ext-tab[aria-selected="true"]', 'color', 'var(--admin-model-ext-tab-selected-text)'),
 ('.ext-tab[aria-selected="true"]', 'box-shadow', 'var(--admin-model-ext-tab-selected-shadow)'),
 ('.ext-tab:focus-visible', 'outline', 'var(--admin-model-ext-tab-focus-ring)'),
 ('.ext-subhead', 'color', 'var(--admin-model-ext-subhead-text)'),
 ('.ext-form label', 'color', 'var(--admin-model-ext-form-label-text)'),
 ('.ext-form input', 'border', 'var(--admin-model-ext-field-edge)'),
 ('.ext-form select', 'border', 'var(--admin-model-ext-field-edge)'),
 ('.ext-form input', 'background', 'var(--admin-model-ext-field-bg)'),
 ('.ext-form select', 'background', 'var(--admin-model-ext-field-bg)'),
 ('.ext-form input', 'color', 'var(--admin-model-ext-field-text)'),
 ('.ext-form select', 'color', 'var(--admin-model-ext-field-text)'),
 ('.ext-form input:focus', 'border-color', 'var(--admin-model-ext-field-focus-edge)'),
 ('.ext-form select:focus', 'border-color', 'var(--admin-model-ext-field-focus-edge)'),
 ('.ext-form input:focus', 'box-shadow', 'var(--admin-model-ext-field-focus-shadow)'),
 ('.ext-form select:focus', 'box-shadow', 'var(--admin-model-ext-field-focus-shadow)'),
 ('.ext-scroll', 'border', 'var(--admin-model-ext-scroll-edge)'),
 ('.ext-status', 'color', 'var(--admin-model-ext-status-text)'),
 ('.ext-status.is-good', 'color', 'var(--admin-model-ext-status-good-text)'),
 ('.ext-status.is-warn', 'color', 'var(--admin-model-ext-status-warn-text)'),
 ('.ext-status.is-bad', 'color', 'var(--admin-model-ext-status-bad-text)'),
 ('.ext-value', 'color', 'var(--admin-model-ext-value-text)')]

def test_admin_model_ext_family_hash_roster_and_original_values():
    groups=root_token_families()
    assert groups["--admin-model-ext"]==set(EXPECTED_TOKENS)
    root=root_declarations()
    for name,value in EXPECTED_TOKENS.items():
        assert root.get(name)==value,(name,value)
    for theme in ("light","dark","padiem-glass","cinematic","padiem-home"):
        assert not set(theme_declarations(theme)).intersection(EXPECTED_TOKENS),theme

def test_every_color_declaration_keeps_original_selector_property_and_role():
    rules=parse_rules(sheet("admin-model-ext.css"))
    actual=[(selector,prop,value) for rule in rules
        for selector in rule.selectors for prop,value in rule.declarations.items()
        if "var(--admin-model-ext-" in value]
    assert Counter(actual)==Counter(EXPECTED_CONSUMERS)
    assert len(actual)==len(EXPECTED_CONSUMERS)

def test_selected_surface_keeps_existing_admin_model_root_token_without_dead_fallback():
    root_rules=parse_rules(sheet("admin-models.css"))
    root=next(r for r in root_rules if ":root" in r.selectors)
    assert root.declarations["--surface"]=="#fff"
    tab=next(r for r in parse_rules(sheet("admin-model-ext.css"))
        if '.ext-tab[aria-selected="true"]' in r.selectors)
    assert tab.declarations["background"]=="var(--surface)"

def test_no_new_priority_or_literal_colors_and_same_rule_count():
    rules=parse_rules(sheet("admin-model-ext.css"))
    assert len(rules)==29
    important=[(sel,prop,value) for r in rules for sel in r.selectors
               for prop,value in r.declarations.items() if "!important" in value]
    assert important==[]
    check=next(r for r in rules if ".ext-form label.ext-check" in r.selectors)
    assert check.declarations["display"]=="flex"
    raw=re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(",re.I)
    for rule in rules:
        for prop,value in rule.declarations.items():
            if not prop.startswith("--") and not any("data-theme" in s for s in rule.selectors):
                assert not raw.search(value),(rule.selectors,prop,value)
