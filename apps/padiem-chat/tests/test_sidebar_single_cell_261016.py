"""Sidebar one-cell UI + preserved server-backed search contract (#4488).

The static browser wiring stays unchanged; no new search endpoint or auth
authority is added. These focused checks qualify the existing B62 UI-mixed
lane and avoid running unrelated model/Claw backend regression.
"""
import re

# #8060: shipped reads live in _support; the markup and CSS checks stay here.
from _support import sidebar_single_cell_source as sheets
from css_rules import rules_for_sheet

HTML = sheets.html()
CSS = sheets.css()
APP = sheets.app()  # R5: history and project rows live in their modules
SEARCH = sheets.search()


def test_one_visual_row_has_two_distinct_keyboard_actions():
    # #9612 후속 머리 복원: 새 채팅과 검색 단추는 통합 칸을 쓴다.
    start = HTML.index('class="sidebar-actions-row sidebar-unified-row"')
    end = HTML.index("</div>", start)
    region = HTML[start:end]
    # The notification bell left the sidebar with the inbox (PR2): the row
    # carries two actions again.
    assert region.count("<button") == 2
    # Every action stays keyboard-activatable: real buttons, never a div or link.
    assert region.count('type="button"') == 2
    assert region.index('id="newChatButton"') < region.index('id="sidebarSearchButton"')
    assert 'class="visually-hidden" data-locale-key="search"' in region
    # The group announcement names both actions it now contains.
    assert 'aria-label="새 채팅, 대화 검색"' in region
    rules = rules_for_sheet("sidebar.css")
    # #9612 후속: 통합 칸 규칙으로 되돌린다(테두리 칸 하나, 새 채팅이 넓어진다).
    outer_selector = ".sidebar .sidebar-actions-row.sidebar-unified-row"
    outer, = (rule.declarations for rule in rules if rule.selectors == [outer_selector])
    assert outer == {
        "display": "flex", "align-items": "stretch", "gap": "0", "min-height": "44px",
        "min-width": "0", "border": "1px solid var(--line)", "border-radius": "11px",
        "background": "var(--editorial-chip-edge)", "overflow": "hidden",
    }
    new_chat, = (rule.declarations for rule in rules
                 if rule.selectors == [f"{outer_selector} > .new-chat"])
    assert new_chat == {
        "flex": "1 1 0", "min-width": "0", "min-height": "44px", "margin": "0",
        "padding": "0 11px", "border": "0", "border-radius": "0",
        "background": "transparent", "box-shadow": "none", "color": "inherit",
        "display": "flex", "justify-content": "flex-start", "gap": "10px",
        "text-align": "left",
    }
    search_selector = f"{outer_selector} > .sidebar-search-item"
    search, = (rule.declarations for rule in rules if rule.selectors == [search_selector])
    assert search == {
        "flex": "0 0 44px", "width": "44px", "min-width": "44px", "max-width": "44px",
        "min-height": "44px", "margin": "0", "padding": "0 11px", "border": "0",
        "border-radius": "0", "background": "transparent", "box-shadow": "none",
        "color": "inherit", "display": "grid", "place-items": "center",
    }
    disabled, = (rule.declarations for rule in rules
                 if rule.selectors == [".sidebar .sidebar-actions-row > .sidebar-search-item:disabled"])
    assert disabled == {"opacity": ".78"}
    visually_hidden, = (rule.declarations for rule in rules
                        if rule.selectors == [".sidebar .visually-hidden"])
    assert visually_hidden == {
        "position": "absolute", "height": "1px", "width": "1px", "margin": "-1px",
        "padding": "0", "border": "0", "overflow": "hidden",
        "clip-path": "inset(50%)", "white-space": "nowrap",
    }


def test_search_reuses_the_signed_in_canonical_conversation_endpoint():
    assert 'const SEARCH_ENDPOINT = "/api/conversations/search"' in SEARCH
    assert 'getElementById("sidebarSearchButton")' in SEARCH
    assert 'sidebarSearchButton.addEventListener("click"' in SEARCH
    assert 'auth.historyReady === true' in SEARCH
    assert "openHit(conversation.id)" in SEARCH


def test_project_and_recent_history_keep_accessible_secondary_actions():
    for needle in (
        'row.className = "project-row"',
        'button.className = "recent-item project-item"',
        'manage.className = "project-manage"',
        "row.append(button, manage)",
        # #7175: the row keeps the history-row cell and adds a pinned modifier;
        # the secondary action cell (button + actions) is unchanged.
        'row.className = pinned ? "history-row history-row-pinned" : "history-row";',
        'button.className = "recent-item history-item"',
        'actions.className = "history-actions"',
        'more.className = "history-more"',
        "row.append(button, actions)",
    ):
        assert needle in APP
    row_selector = "html body .app-shell .sidebar :is(.project-row, .history-row)"
    row, = (rule.declarations for rule in rules_for_sheet("sidebar.css")
            if rule.selectors == [row_selector])
    assert row["display"] == "flex"
    assert row["min-height"] == "46px"
    action_selector = f"{row_selector} > :is(.project-manage, .history-actions)"
    action, = (rule.declarations for rule in rules_for_sheet("sidebar.css")
               if rule.selectors == [action_selector])
    assert action["background"] == "transparent"
    assert "!important" not in action["background"]
    assert action["flex"] == "0 0 44px"
    assert action["width"] == "44px"
    assert action["height"] == "44px"
    assert action["min-width"] == "44px"
    assert action["min-height"] == "44px"


def test_css_loaded_last_and_both_section_headings_start_on_same_axis():
    assert 'src="./conversation-search.js"' in HTML
    assert 'href="./sidebar-unified.css"' not in HTML
    assert HTML.count('href="./sidebar.css"') == 1
    assert HTML.index('href="./sidebar-section-controls.css"') > HTML.index(
        'href="./sidebar.css"'
    )
    rules = rules_for_sheet("sidebar-section-controls.css")
    heading, = (rule.declarations for rule in rules if rule.selectors == [
        "html body .app-shell .sidebar :is(#projectsSection, #historySection) > .section-heading-row"
    ])
    assert heading == {
        "display": "flex", "align-items": "center", "justify-content": "flex-start",
        "gap": "6px", "margin": "12px 10px 8px", "padding": "0",
    }
    # #9564: the h2 became the button label span; the cell axis contract is unchanged.
    h2, = (rule.declarations for rule in rules if rule.selectors == [
        "html body .app-shell .sidebar :is(#projectsSection, #historySection) > .section-heading-row > h2",
        "html body .app-shell .sidebar :is(#projectsSection, #historySection) > .section-heading-row .sidebar-section-toggle-label",
    ])
    # #9612: 제목 색은 --muted가 아니라 대비 4.5:1 전용 토큰을 쓴다.
    assert h2 == {"margin": "0", "color": "var(--sidebar-section-title-ink)", "font-size": "12px", "font-weight": "700"}
    sidebar_rules = rules_for_sheet("sidebar.css")
    sidebar_selectors = " ".join(s for rule in sidebar_rules for s in rule.selectors)
    assert "calendarNavButton" not in sidebar_selectors
    assert "connectorsNavButton" not in sidebar_selectors
    expanded_nav, = (rule.declarations for rule in sidebar_rules
                     if rule.selectors == [
                         "html body .app-shell .sidebar:has(#utilSubmenu:not([hidden])) #workspaceNav"
                     ])
    assert expanded_nav == {"flex": "0 0 auto", "min-height": "0", "max-height": "none", "overflow": "visible"}
