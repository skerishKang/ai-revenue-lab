"""Focused #4890 follow-up: one-cell project/history controls and equal home cards."""
import re

from _support.claw_static import sheet
from css_rules import rules_for_sheet
from _support.sidebar_collapse import (
    app_source,
    chat_history_module_source,
    glass_css,
    index_html,
    project_module_source,
    sidebar_section_collapse_js,
    sidebar_section_polish_css,
)

HTML = index_html()
JS = sidebar_section_collapse_js()
CSS = sidebar_section_polish_css()
APP = app_source() + chat_history_module_source() + project_module_source()  # R5 module-owned rows


def test_project_and_recent_have_independent_explicit_collapse_controls():
    # 2026-12-02: projects start open; the recent list starts folded and is read when opened.
    for section, button, target, expanded in (
        ("projectsSection", "projectsToggleButton", "projectsList projectsEmpty", "true"),
        ("historySection", "historyToggleButton", "historyList historyEmpty", "false"),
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
    row, = (rule for rule in rules_for_sheet("sidebar-unified.css") if rule.selectors == [row_selector])
    assert row.declarations["background"] == "var(--sidebar-section-polish-row-bg)"
    assert '--sidebar-section-polish-row-bg: rgba(255, 255, 255, .10);' in sheet("padiem-tokens.css")
    controls, = (rule for rule in rules_for_sheet("sidebar-unified.css")
                 if row_selector in rule.selectors[0] and rule.declarations.get("border") == "0 !important")
    assert controls.declarations["background"] == "transparent"
    assert controls.declarations["background-color"] == "transparent"
    assert 'historySection.is-collapsed' in CSS
    assert 'projectsSection.is-collapsed' in CSS


def test_four_home_cards_equal_while_upload_button_remains_nested():
    assert CSS.count('grid-auto-rows: 145px;') == 1
    assert 'grid-auto-rows: 116px;' not in CSS
    assert 'grid-auto-rows: 88px;' not in CSS
    assert 'No narrower viewport override' in CSS
    assert '.document-starter-shell > .starter' in CSS
    assert 'data-state="home"' in CSS
    assert 'href="./sidebar-section-polish.css"' in HTML
    assert HTML.index('href="./sidebar-section-polish.css"') > HTML.index('href="./sidebar-unified.css"')
    assert HTML.index('src="./sidebar-section-collapse.js"') > HTML.index('src="./app.js"')

def test_owner_seamless_sidebar_cells_and_centered_secondary_controls():
    """One visible row surface; gear/menu controls share its paint & center axis."""
    unified = rules_for_sheet("sidebar-unified.css")
    manage_selector = "html body .app-shell .sidebar .project-row > .project-manage"
    manage, = (rule.declarations for rule in unified if rule.selectors == [manage_selector])
    assert manage["display"] == "flex !important"
    assert manage["align-items"] == "center"
    assert manage["justify-content"] == "center"

    more_selector = "html body .app-shell .sidebar .history-actions > .history-more"
    more, = (rule.declarations for rule in unified if rule.selectors == [more_selector])
    assert more["display"] == "flex"
    assert more["align-items"] == "center"
    assert more["justify-content"] == "center"

    action_selector = (
        "html body .app-shell .sidebar :is(.project-row, .history-row) "
        "> :is(.project-manage, .history-actions)"
    )
    action, = (rule.declarations for rule in unified if rule.selectors == [action_selector])
    assert action["flex"] == "0 0 44px"
    assert action["min-width"] == "44px"
    assert action["min-height"] == "44px"

    # Bundle 6 keeps the SVG and create-button source contracts in this sheet.
    assert ".project-row > .project-manage svg" in CSS
    assert ".history-row .history-more svg" in CSS
    assert "transform: none;" in CSS
    assert "#projectsSection #projectCreateButton" in CSS
    assert "width: 28px;" in CSS
    assert "min-width: 28px;" in CSS


def test_owner_expanded_minus_collapsed_chevron_icons_are_css_only():
    """ARIA and independent collapse handlers stay from the existing module."""
    assert "Expanded = minus" in CSS
    assert ".sidebar-section-toggle > span" in CSS
    assert "width: 12px;" in CSS
    assert "height: 2px;" in CSS
    assert ".recent-section.is-collapsed .sidebar-section-toggle > span" in CSS
    assert "border-top: 2px solid currentColor;" in CSS
    assert "border-right: 2px solid currentColor;" in CSS
    assert "aria-expanded" in JS
    assert "localStorage" not in JS

def test_project_and_history_title_do_not_blur_half_of_single_cell():
    """Owner screenshot regression: both halves must share one paint surface."""
    theme = glass_css()
    assert "backdrop-filter: blur(" in theme
    # A transparent title button still creates a separate backdrop-blur region.
    # Disable the effect on the two titles, not on the entire sidebar.
    assert ":is(.project-row > .project-item, .history-row > .history-item)" in CSS
    # #8340: no other glass rule sets these on the title buttons, so !important is gone.
    assert "-webkit-backdrop-filter: none;" in CSS
    assert "backdrop-filter: none;" in CSS
    assert "backdrop-filter: none" not in JS
