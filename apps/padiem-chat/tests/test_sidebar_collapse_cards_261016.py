"""Focused #4890 follow-up: one-cell project/history controls and equal home cards."""
import re

import pytest

from _support.claw_static import sheet
from _support.sidebar_history_scroll import markup_facts
from css_rules import parse_rules, rules_for_sheet
from _support.sidebar_collapse import (
    app_source,
    chat_history_module_source,
    glass_css,
    index_html,
    project_module_source,
    sidebar_section_collapse_js,
)

HTML = index_html()
JS = sidebar_section_collapse_js()
APP = app_source() + chat_history_module_source() + project_module_source()  # R5 module-owned rows


def test_project_and_recent_have_independent_explicit_collapse_controls():
    # 2026-12-02부터 프로젝트는 펼침 시작. #9612 결정으로 최근 대화도 기본 펼침이며,
    # 접힘 기억이 있으면 모듈이 복원한다(기억 없음 = 펼침).
    for section, button, target, expanded in (
        ("projectsSection", "projectsToggleButton", "projectsList projectsEmpty", "true"),
        ("historySection", "historyToggleButton", "historyList historyEmpty", "true"),
    ):
        assert f'id="{section}"' in HTML
        match = re.search(r'<button[^>]+id="' + button + r'"[^>]*>', HTML)
        assert match is not None
        assert f'aria-controls="{target}"' in match.group()
        assert f'aria-expanded="{expanded}"' in match.group()
        assert f'"{button}"' in JS
        assert f'"{section}"' in JS
    assert 'id="projectCreateButton"' in HTML


def test_collapse_does_not_modify_auth_or_project_conversation_api_routes():
    assert "fetch(" not in JS
    assert "innerHTML" not in JS
    assert "classList.toggle" in JS
    assert "aria-expanded" in JS
    assert "localStorage" not in JS
    assert "history-actions[open]" in JS
    assert 'row.append(button, manage)' in APP
    assert 'row.append(button, actions)' in APP


def test_both_action_pairs_share_background_and_transparent_child_controls():
    # C4: the token and transparent-child contract now have one parsed owner.
    row_selector = "html body .app-shell .sidebar :is(.project-row, .history-row)"
    row, = (rule for rule in rules_for_sheet("sidebar.css") if rule.selectors == [row_selector])
    assert row.declarations["background"] == "var(--sidebar-section-polish-row-bg)"
    assert '--sidebar-section-polish-row-bg: rgba(255, 255, 255, .10);' in sheet("padiem-tokens.css")
    controls, = (rule for rule in rules_for_sheet("sidebar.css")
                 if row_selector in rule.selectors[0] and rule.declarations.get("border") == "0")
    assert controls.declarations["background"] == "transparent"
    assert controls.declarations["background-color"] == "transparent"
    hidden, = (rule.declarations for rule in rules_for_sheet("sidebar.css")
               if any("historySection.is-collapsed" in selector for selector in rule.selectors)
               and any("projectsSection.is-collapsed" in selector for selector in rule.selectors))
    assert hidden == {"display": "none"}


HOME_CARD_SIZING_PROPS = frozenset({"grid-auto-rows", "height", "min-height", "max-height"})
HOME_GRID = '.app-shell[data-state="home"] .starter-grid'
HOME_CARDS = [
    f'{HOME_GRID} > .starter',
    f'{HOME_GRID} > .document-starter-shell',
    f'{HOME_GRID} .document-starter-shell > .starter',
]
# #10292: 145px is the floor of every card rule; a long connection state word
# grows the row and all four cards stretch to the same height.
HOME_CARD_SIZING_CONTRACT = [
    {
        "sheet": "padiem-first-use.css", "media": None, "selectors": [HOME_GRID],
        "declarations": {"grid-auto-rows": "minmax(145px, auto)"},
    },
    {
        "sheet": "padiem-first-use.css", "media": None, "selectors": HOME_CARDS,
        "declarations": {"height": "100%", "min-height": "0", "max-height": "none"},
    },
    {
        "sheet": "voice-composer.css", "media": None,
        "selectors": [
            '.app-shell[data-state="chat"] .starter-grid > .starter',
            '.app-shell[data-state="chat"] .starter-grid > .document-starter-shell',
        ],
        "declarations": {"min-height": "145px"},
    },
    {
        "sheet": "voice-composer.css", "media": None,
        "selectors": ['.starter-grid .document-starter-shell > .starter'],
        "declarations": {"height": "100%", "min-height": "145px"},
    },
    {
        "sheet": "voice-composer.css", "media": "(max-width: 620px)",
        "selectors": [
            '.app-shell[data-state="chat"] .starter-grid > .starter',
            '.app-shell[data-state="chat"] .starter-grid > .document-starter-shell',
            '.starter-grid .document-starter-shell > .starter',
        ],
        "declarations": {"min-height": "145px"},
    },
    {
        "sheet": "shared-six-panel-frame.css", "media": None, "selectors": ['.starter-grid'],
        "declarations": {"grid-auto-rows": "minmax(145px, auto)"},
    },
    {
        "sheet": "interaction-polish.css", "media": "(max-width: 620px)",
        "selectors": ['.app-shell[data-layout-variant="conversation"] #emptyState:not([hidden]) .starter'],
        "declarations": {"min-height": "84px"},
    },
]


def _home_card_sizing_facts(read=sheet):
    """Every sizing declaration that can affect home cards after first-use loads."""
    markup = markup_facts()
    ordered = list(dict.fromkeys(markup["stylesheets"] + markup["react_stylesheets"]))
    facts = []
    for name in ordered[ordered.index("padiem-first-use.css"):]:
        for rule in parse_rules(read(name)):
            sizing = {prop: value for prop, value in rule.declarations.items()
                      if prop in HOME_CARD_SIZING_PROPS}
            if not sizing:
                continue
            is_card = any(
                ".document-formats-toggle" not in selector
                and (".starter-grid" in selector
                     or ".document-starter-shell" in selector
                     or selector.endswith(".starter"))
                for selector in rule.selectors
            )
            if is_card:
                facts.append({
                    "sheet": name, "media": rule.media, "selectors": rule.selectors,
                    "declarations": sizing,
                })
    return facts


def test_four_home_cards_equal_while_upload_button_remains_nested():
    # Includes @media and every later sheet. There is exactly one home-specific
    # grid-auto-rows override; the pre-existing compatible rules are pinned too.
    assert _home_card_sizing_facts() == HOME_CARD_SIZING_CONTRACT
    assert 'href="./padiem-first-use.css"' in HTML
    assert 'href="./sidebar-section-polish.css"' not in HTML
    # #9612: 접기 모듈 파일이 sidebar-sections.js로 통합됐다(적재 순서 계약은 그대로).
    assert HTML.index('src="./sidebar-sections.js"') > HTML.index('src="./app.js"')


def test_home_card_height_guard_rejects_a_narrow_media_override():
    mutated = sheet("interaction-polish.css") + """
@media (max-width: 768px) {
  .app-shell[data-state="home"] .starter-grid { grid-auto-rows: 116px; }
}
"""
    with pytest.raises(AssertionError, match="116px"):
        assert _home_card_sizing_facts(
            lambda name: mutated if name == "interaction-polish.css" else sheet(name)
        ) == HOME_CARD_SIZING_CONTRACT

def test_owner_seamless_sidebar_cells_and_centered_secondary_controls():
    """One visible row surface; gear/menu controls share its paint & center axis."""
    cells = rules_for_sheet("sidebar.css")
    manage_selector = "html body .app-shell .sidebar .project-row > .project-manage"
    manage, = (rule.declarations for rule in cells if rule.selectors == [manage_selector])
    assert manage["display"] == "flex"
    assert manage["align-items"] == "center"
    assert manage["justify-content"] == "center"

    more_selector = "html body .app-shell .sidebar .history-actions > .history-more"
    more, = (rule.declarations for rule in cells if rule.selectors == [more_selector])
    assert more["display"] == "flex"
    assert more["align-items"] == "center"
    assert more["justify-content"] == "center"

    action_selector = (
        "html body .app-shell .sidebar :is(.project-row, .history-row) "
        "> :is(.project-manage, .history-actions)"
    )
    action, = (rule.declarations for rule in cells if rule.selectors == [action_selector])
    assert action["flex"] == "0 0 44px"
    assert action["min-width"] == "44px"
    assert action["min-height"] == "44px"

    # Bundle 9 keeps exact per-selector SVG contracts in sidebar.
    manage_svg = f"{manage_selector} svg"
    more_svg = "html body .app-shell .sidebar .history-row .history-more svg"
    common_svg, = (rule.declarations for rule in cells
                   if rule.selectors == [manage_svg, more_svg])
    assert common_svg == {
        "display": "block", "flex": "0 0 19px", "width": "19px", "height": "19px",
        "margin": "0", "transform": "none", "vertical-align": "middle",
    }
    create_selector = "html body .app-shell .sidebar #projectsSection #projectCreateButton"
    create, = (rule.declarations for rule in rules_for_sheet("sidebar-section-controls.css")
               if rule.selectors == [create_selector])
    assert create["display"] == "grid"
    assert create["flex"] == "0 0 28px"
    assert create["width"] == "28px"
    assert create["min-width"] == "28px"
    assert create["border"] == "0"
    assert create["color"] == "inherit"
    assert create["background"] == "transparent"


def test_owner_expanded_minus_collapsed_chevron_icons_are_css_only():
    """#9564: one shared disclosure chevron; expanded rotates it down."""
    rules = rules_for_sheet("sidebar-section-controls.css")
    base, = (rule.declarations for rule in rules
             if rule.selectors == [".sidebar .sidebar-disclosure-icon"])
    assert base["display"] == "inline-block"
    assert base["width"] == "9px"
    assert base["height"] == "9px"
    assert base["border-top"] == "2px solid currentColor"
    assert base["border-right"] == "2px solid currentColor"
    assert base["background"] == "transparent"
    assert base["transform"] == "rotate(45deg)"
    assert base["transition"] == "transform .12s ease"
    open_rule, = (rule.declarations for rule in rules
                  if any('.sidebar-section-toggle[aria-expanded="true"]' in selector
                         for selector in rule.selectors))
    assert open_rule["transform"] == "rotate(135deg)"
    assert "aria-expanded" in JS
    assert "localStorage" not in JS

def test_section_heading_and_toggle_focus_keep_their_exact_values():
    rules = rules_for_sheet("sidebar-section-controls.css")
    heading, = (rule.declarations for rule in rules if rule.selectors == [
        "html body .app-shell .sidebar :is(#projectsSection, #historySection) > .section-heading-row"
    ])
    assert heading == {
        "display": "flex", "align-items": "center", "justify-content": "flex-start",
        "gap": "6px", "margin": "12px 10px 8px", "padding": "0",
    }
    # #9564: the h2 became the button label span; margin reset + label ink stay.
    h2, = (rule.declarations for rule in rules if rule.selectors == [
        "html body .app-shell .sidebar :is(#projectsSection, #historySection) > .section-heading-row > h2",
        "html body .app-shell .sidebar :is(#projectsSection, #historySection) > .section-heading-row .sidebar-section-toggle-label",
    ])
    # #9612: 제목 색은 대비 4.5:1 전용 토큰(--sidebar-section-title-ink).
    assert h2 == {"margin": "0", "color": "var(--sidebar-section-title-ink)", "font-size": "12px", "font-weight": "700"}
    # #9564: hover+focus share one rule now (outline lives on the same block);
    # the focus ring values are unchanged.
    focus, = (rule.declarations for rule in rules if rule.selectors == [
        ".sidebar .sidebar-section-toggle:hover",
        ".sidebar .sidebar-section-toggle:focus-visible",
    ])
    assert focus == {
        "background": "var(--sidebar-section-polish-toggle-hover-bg)",
        "outline": "2px solid var(--accent)", "outline-offset": "1px",
    }
    # #9564: the whole row is one disclosure button with a 44px press target.
    # Its layout values live in the sidebar.css base rule after C4 9/13.
    toggle, = (rule.declarations for rule in rules_for_sheet("sidebar.css")
               if rule.selectors == [".sidebar .sidebar-section-toggle"])
    assert toggle == {
        "display": "flex", "align-items": "center", "gap": "6px",
        "flex": "1 1 auto", "min-width": "0", "min-height": "44px",
        "margin": "0", "padding": "0", "border": "0",
        "border-radius": "var(--radius-xs)", "background": "transparent",
        "color": "inherit", "font": "inherit", "text-align": "left",
        "cursor": "pointer",
    }


def test_project_and_history_title_do_not_blur_half_of_single_cell():
    """Owner screenshot regression: both halves must share one paint surface."""
    theme = glass_css()
    assert "backdrop-filter: blur(" in theme
    # A transparent title button still creates a separate backdrop-blur region.
    # Disable the effect on the two titles, not on the entire sidebar.
    glass_selector = (
        'html[data-theme="padiem-glass"] body .app-shell .sidebar '
        ':is(.project-row > .project-item, .history-row > .history-item)'
    )
    glass_filter, = (rule.declarations for rule in rules_for_sheet("padiem-glass.css")
                     if glass_selector in rule.selectors)
    # #8340: no other glass rule sets these on the title buttons, so !important is gone.
    assert glass_filter["-webkit-backdrop-filter"] == "none"
    assert glass_filter["backdrop-filter"] == "none"
    assert "backdrop-filter: none" not in JS
