"""#7811 C6 exact admin hub colors and usage contract.

The historic 28 literal declarations now consume component-owned admin tokens.
Pin both the original token values and exact selector/property consumers.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from pathlib import Path

from _support.calendar_palette import root_token_families, root_declarations, theme_declarations
from _support.claw_static import sheet
from css_rules import parse_rules

EXPECTED_TOKENS = {'--admin-capability-label-text': '#51647d',
 '--admin-capability-no-text': '#a3b0c1',
 '--admin-capability-row-bg': '#fafcfe',
 '--admin-capability-row-edge': '1px solid #edf0f5',
 '--admin-gate-button-bg': '#fff',
 '--admin-gate-button-text': '#3f5f8c',
 '--admin-gate-description-text': '#7d8ea4',
 '--admin-gate-primary-bg': '#3976d7',
 '--admin-gate-primary-hover-bg': '#2c63c7',
 '--admin-gate-primary-text': '#fff',
 '--admin-hub-arrow-text': '#4a77c7',
 '--admin-hub-card-hover-edge': '#b9cdf3',
 '--admin-hub-card-hover-shadow': '0 7px 24px #2d539515',
 '--admin-hub-card-shadow': '0 3px 18px #243f6710',
 '--admin-hub-description-text': '#7c8ea5',
 '--admin-hub-tag-bg': '#edf3ff',
 '--admin-hub-tag-text': '#5177b9',
 '--admin-notice-error-bg': '#fff2f2',
 '--admin-notice-error-edge': '#f0bec3',
 '--admin-notice-error-text': '#ae454d',
 '--admin-policy-link-text': '#3d70c9',
 '--admin-policy-list-text': '#677992',
 '--admin-product-link-bg': '#fafcfe',
 '--admin-product-link-description-text': '#8394a9',
 '--admin-product-link-edge': '1px solid #e9edf4',
 '--admin-product-link-hover-bg': '#f6faff',
 '--admin-product-link-hover-edge': '#c3d5f4'}

EXPECTED_CONSUMERS = [('.hub-card', 'box-shadow', 'var(--admin-hub-card-shadow)'),
 ('.hub-card:hover', 'border-color', 'var(--admin-hub-card-hover-edge)'),
 ('.hub-card:focus-visible', 'border-color', 'var(--admin-hub-card-hover-edge)'),
 ('.hub-card:hover', 'box-shadow', 'var(--admin-hub-card-hover-shadow)'),
 ('.hub-card:focus-visible', 'box-shadow', 'var(--admin-hub-card-hover-shadow)'),
 ('.hub-card-tag', 'background', 'var(--admin-hub-tag-bg)'),
 ('.hub-card-tag', 'color', 'var(--admin-hub-tag-text)'),
 ('.hub-card small', 'color', 'var(--admin-hub-description-text)'),
 ('.hub-arrow', 'color', 'var(--admin-hub-arrow-text)'),
 ('.gate-panel p', 'color', 'var(--admin-gate-description-text)'),
 ('.btn.gate-button', 'background', 'var(--admin-gate-button-bg)'),
 ('.btn.gate-button', 'color', 'var(--admin-gate-button-text)'),
 ('.btn.primary.gate-button', 'background', 'var(--admin-gate-primary-bg)'),
 ('.btn.primary.gate-button', 'color', 'var(--admin-gate-primary-text)'),
 ('.btn.primary.gate-button', 'border-color', 'var(--admin-gate-primary-bg)'),
 ('.btn.primary.gate-button:hover', 'background', 'var(--admin-gate-primary-hover-bg)'),
 ('.capability-row', 'border', 'var(--admin-capability-row-edge)'),
 ('.capability-row', 'background', 'var(--admin-capability-row-bg)'),
 ('.capability-label', 'color', 'var(--admin-capability-label-text)'),
 ('.capability-value.no', 'color', 'var(--admin-capability-no-text)'),
 ('.policy-list', 'color', 'var(--admin-policy-list-text)'),
 ('.policy-list a', 'color', 'var(--admin-policy-link-text)'),
 ('.notice.error', 'border-color', 'var(--admin-notice-error-edge)'),
 ('.notice.error', 'background', 'var(--admin-notice-error-bg)'),
 ('.notice.error', 'color', 'var(--admin-notice-error-text)'),
 ('.product-link', 'border', 'var(--admin-product-link-edge)'),
 ('.product-link', 'background', 'var(--admin-product-link-bg)'),
 ('.product-link:hover', 'border-color', 'var(--admin-product-link-hover-edge)'),
 ('.product-link:focus-visible', 'border-color', 'var(--admin-product-link-hover-edge)'),
 ('.product-link:hover', 'background', 'var(--admin-product-link-hover-bg)'),
 ('.product-link:focus-visible', 'background', 'var(--admin-product-link-hover-bg)'),
 ('.product-link small', 'color', 'var(--admin-product-link-description-text)')]


def test_the_admin_family_roster_and_pinned_historical_values():
    groups = root_token_families()
    assert groups["--admin"] == set(EXPECTED_TOKENS)
    root = root_declarations()
    for name, expected in EXPECTED_TOKENS.items():
        assert root.get(name) == expected, name
    for theme in ("light", "dark", "padiem-glass", "cinematic", "padiem-home"):
        assert not (set(theme_declarations(theme)) & set(EXPECTED_TOKENS)), theme


def test_every_admin_color_declaration_keeps_its_exact_original_owner():
    rules = parse_rules(sheet("admin.css"))
    actual = [
        (sel, prop, val)
        for rule in rules
        for sel in rule.selectors
        for prop, val in rule.declarations.items()
        if "var(--admin-" in val
    ]
    # CSS groups are not split in this pass, and each target is one declaration.
    assert Counter(actual) == Counter(EXPECTED_CONSUMERS)
    assert len(actual) == 32


def test_admin_sheet_adds_no_new_raw_color_or_priority():
    css = sheet("admin.css")
    assert "!important" not in css
    color_rx = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", re.I)
    # The legacy themed ops-panel custom properties belong to its own scope;
    # all normal unthemed declarations of admin.css have moved to tokens.
    for rule in parse_rules(css):
        if any("data-theme" in s for s in rule.selectors):
            continue
        for prop, value in rule.declarations.items():
            if prop.startswith("--"):
                continue
            assert not color_rx.search(value), (rule.selectors, prop, value)


def test_admin_page_consumes_the_token_sheet_before_the_admin_sheet():
    html = (Path(__file__).resolve().parents[1] / "static" / "admin.html").read_text(encoding="utf-8")
    assert html.index('href="./padiem-tokens.css"') < html.index('href="./admin.css"')
