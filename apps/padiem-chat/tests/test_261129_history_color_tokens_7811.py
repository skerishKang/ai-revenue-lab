"""#7811: history sheet pinned fixed colors, owners, tokens and Safari backdrop fallback."""
from collections import Counter
import re
from _support.claw_static import sheet
from _support.calendar_palette import root_declarations, root_token_families, theme_declarations
from css_rules import parse_rules

EXPECTED_TOKENS = {'--history-account-name-ink': '#5f6368',
 '--history-actions-popup-shadow': '0 10px 26px rgba(13, 21, 28, .18)',
 '--history-auth-divider-edge': '1px solid rgba(127, 127, 127, 0.2)',
 '--history-auth-error-ink': '#b42318',
 '--history-auth-panel-shadow': '0 24px 80px rgba(0, 0, 0, 0.28)',
 '--history-auth-secondary-edge': '1px solid rgba(127, 127, 127, 0.28)',
 '--history-auth-status-success-ink': '#067647',
 '--history-delete-hover-ink': '#f0c0c0',
 '--history-delete-hover-surface': 'rgba(255, 255, 255, 0.08)',
 '--history-neutral-field-edge': '1px solid rgba(127, 127, 127, 0.3)',
 '--history-rename-invalid-edge': '#b3261e',
 '--history-sidebar-muted-ink': '#8a8f98',
 '--history-skeleton-shimmer': 'linear-gradient(90deg, rgba(255, 255, 255, .10) 25%, rgba(255, 255, 255, .22) '
                               '45%, rgba(255, 255, 255, .10) 65%)'}

EXPECTED_CONSUMERS = [('.account-name', 'color', 'var(--history-account-name-ink)'),
 ('.history-empty', 'color', 'var(--history-sidebar-muted-ink)'),
 ('.history-delete', 'color', 'var(--history-sidebar-muted-ink)'),
 ('.history-delete:hover', 'background', 'var(--history-delete-hover-surface)'),
 ('.history-delete:focus-visible', 'background', 'var(--history-delete-hover-surface)'),
 ('.history-delete:hover', 'color', 'var(--history-delete-hover-ink)'),
 ('.history-delete:focus-visible', 'color', 'var(--history-delete-hover-ink)'),
 ('.conversation-search-input', 'border', 'var(--history-neutral-field-edge)'),
 ('.auth-panel', 'box-shadow', 'var(--history-auth-panel-shadow)'),
 ('.auth-google', 'border', 'var(--history-auth-secondary-edge)'),
 ('.auth-reset', 'border-top', 'var(--history-auth-divider-edge)'),
 ('.auth-status', 'color', 'var(--history-auth-status-success-ink)'),
 ('.auth-handoff', 'border', 'var(--history-auth-secondary-edge)'),
 ('.auth-form input', 'border', 'var(--history-neutral-field-edge)'),
 ('.auth-error', 'color', 'var(--history-auth-error-ink)'),
 ('.auth-register', 'border-top', 'var(--history-auth-divider-edge)'),
 ('html body .app-shell .sidebar .history-row.history-skeleton', 'background', 'var(--history-skeleton-shimmer) !important'),
 ('.history-row.history-load-failed', 'color', 'var(--history-sidebar-muted-ink)'),
 ('.history-rename-input[aria-invalid="true"]', 'border-color', 'var(--history-rename-invalid-edge)'),
 ('.history-actions-menu', 'box-shadow', 'var(--history-actions-popup-shadow)')]

def test_history_family_sha256_roster_and_original_colors():
    assert root_token_families()["--history"] == set(EXPECTED_TOKENS)
    roots = root_declarations()
    for name, color in EXPECTED_TOKENS.items():
        assert roots.get(name)==color,(name,color)
    for theme in ("light","dark","padiem-glass","cinematic","padiem-home"):
        assert not (set(theme_declarations(theme)) & set(EXPECTED_TOKENS)),theme

def test_exact_history_selector_property_roles_and_important():
    rules=parse_rules(sheet("history.css"))
    uses=[(sel,prop,value) for r in rules for sel in r.selectors
          for prop,value in r.declarations.items() if "var(--history-" in value]
    assert Counter(uses)==Counter(EXPECTED_CONSUMERS)
    assert len(uses)==len(EXPECTED_CONSUMERS)
    flagged=[(sel,prop,value) for r in rules for sel in r.selectors
             for prop,value in r.declarations.items() if "!important" in value]
    # The skeleton has background/border/shadow priorities from before this patch.
    assert flagged==[
      ("html body .app-shell .sidebar .history-row.history-skeleton","background",
         "var(--history-skeleton-shimmer) !important"),
      ("html body .app-shell .sidebar .history-row.history-skeleton","border","0 !important"),
      ("html body .app-shell .sidebar .history-row.history-skeleton","box-shadow","none !important"),
    ]

def test_the_only_unmoved_literal_is_the_required_legacy_backdrop_fallback():
    rules=parse_rules(sheet("history.css"))
    raw=re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(",re.I)
    leftovers=[(sel,prop,value) for r in rules for sel in r.selectors
        for prop,value in r.declarations.items()
        if not prop.startswith("--") and not any("data-theme" in sel for sel in r.selectors)
        and raw.search(value)]
    assert leftovers==[
        (".auth-dialog::backdrop","background",
         "var(--dialog-dim, rgba(18, 24, 31, 0.38))")
    ]
    roots=root_declarations()
    assert roots["--dialog-dim"]=="rgba(18, 24, 31, 0.38)"
    assert len(rules)==87
