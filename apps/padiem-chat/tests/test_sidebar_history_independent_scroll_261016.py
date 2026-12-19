"""Owner sidebar: fixed desktop utilities, history-only scrollbar, mobile dual scroll."""
from _support.latest_sidebar import css_media_view
from _support.sidebar_history_scroll import (
    MEDIA_DESKTOP,
    MEDIA_MOBILE,
    app_facts,
    css_facts,
    markup_facts,
)
from css_rules import rules_for_sheet


def test_sidebar_stylesheets_load_once_and_keep_their_handlers():
    markup = markup_facts()
    for styles in (markup["stylesheets"], markup["react_stylesheets"]):
        assert styles.count("sidebar.css") == 1
        assert "sidebar-history-scroll.css" not in styles
        assert "sidebar-history-scroll-edge.css" not in styles
        assert len(styles) == len(set(styles))
        assert "sidebar-unified.css" not in styles
        assert "sidebar-section-polish.css" not in styles
        assert styles.count("sidebar-section-controls.css") == 1
        assert styles.index("sidebar-section-controls.css") > styles.index("sidebar.css")
        assert styles.index("sidebar-section-controls.css") < styles.index("interaction-polish.css")
    assert {"historySection", "historyList"}.issubset(markup["ids"])
    assert "sidebar-bottom" in markup["classes"]
    assert "historyList historyEmpty" in markup["aria_controls"]
    app = app_facts()["tokens"]
    assert 'className = "history-actions-menu"' in app
    assert "row.append(button, actions)" in app
    assert "row.append(button, manage)" in app


def test_desktop_scrollport_and_nonoverlapping_account_are_explicit():
    rules = css_media_view("sidebar.css")[f"({MEDIA_DESKTOP})"]
    selectors = {selector for rule in rules for selector in rule.selectors}
    # #4905: keep the pinned layout while it fits and let the sidebar scroll
    # itself when it cannot, so history rows are not covered by the pinned stack.
    declarations = {pair for rule in rules for pair in rule.declarations.items()}
    assert ("overflow", "hidden") in declarations
    assert ("overflow-y", "auto") in declarations
    assert "html body .app-shell .sidebar #historySection:not([hidden])" in selectors
    assert ("flex", "1 1 auto") in declarations
    # The smaller desktop history floor shares height with the help/account stack.
    assert ("min-height", "120px") in declarations
    assert "html body .app-shell .sidebar #historyList" in selectors
    assert ("overflow-y", "auto") in declarations
    assert "html body .app-shell .sidebar .sidebar-bottom" in selectors
    assert ("margin-top", "auto") in declarations
    # #9612 후속: 900px 높이에서 최근 대화 첫 항목이 보이게 프로젝트·메뉴
    # 공용 상한을 낮췄다(목록은 구역 안에서 스크롤된다).
    assert ("max-height", "min(26dvh, 240px)") in declarations


def test_mobile_drawer_can_scroll_both_level_and_recent_history():
    rules = css_media_view("sidebar.css")[f"({MEDIA_MOBILE})"]
    declared = {selector: rule.declarations for rule in rules for selector in rule.selectors}
    outer = declared["html body .app-shell .sidebar"]
    inner = declared["html body .app-shell .sidebar #historyList"]
    assert outer["max-height"] == "100dvh"
    assert inner["max-height"] == "min(44dvh, 360px)"
    for scrollport in (outer, inner):
        assert scrollport["overflow-y"] == "auto"
        assert scrollport["overscroll-behavior-y"] == "contain"


def test_clean_rows_keep_secondary_actions_and_interactive_states():
    rules = rules_for_sheet("sidebar.css")
    layout = "html:not([data-glass-mode]) body .app-shell .sidebar :is(.project-row, .history-row)"
    row, = (rule.declarations for rule in rules if layout in rule.selectors)
    assert row["border"] == "0"
    assert row["background"] == "transparent"
    assert row["box-shadow"] == "none"

    hover, = (rule.declarations for rule in rules if f"{layout}:is(:hover, :focus-within)" in rule.selectors)
    assert hover["background"] == "var(--sidebar-history-scroll-row-hover-bg)"

    selected = (
        'html:not([data-glass-mode]) body .app-shell .sidebar .project-row:has(.project-item[aria-current="true"])',
        'html body .app-shell .sidebar .history-row:has(.history-item[aria-current="page"])',
    )
    for selector in selected:
        active, = (rule.declarations for rule in rules if selector in rule.selectors)
        assert active["background"] == "var(--sidebar-history-scroll-row-active-bg)"

    controls = "html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item, .project-manage, .history-actions)"
    common, = (rule.declarations for rule in rules_for_sheet("sidebar.css")
               if controls in rule.selectors and rule.declarations.get("border") == "0")
    assert common["background"] == "transparent"
    assert common["background-color"] == "transparent"
    assert common["box-shadow"] == "none"
    assert common["margin"] == "0"
    action_selector = (
        "html body .app-shell .sidebar :is(.project-row, .history-row) "
        "> :is(.project-manage, .history-actions)"
    )
    open_actions = "html body .app-shell .sidebar .history-actions[open]"
    positioned, = (rule.declarations for rule in rules_for_sheet("sidebar.css")
                   if rule.selectors == [action_selector])
    assert positioned["position"] == "relative"
    assert positioned["flex"] == "0 0 44px"
    opened, = (rule.declarations for rule in rules_for_sheet("sidebar.css")
               if rule.selectors == [open_actions])
    assert opened == {"z-index": "10"}


def test_css_only_no_session_storage_or_server_modification():
    for name in ("sidebar.css", "history.css", "sidebar-section-controls.css"):
        assert css_facts(name)["storage_tokens"] == ()
    menu, = (rule.declarations for rule in rules_for_sheet("history.css")
             if ".history-actions-menu" in rule.selectors)
    assert menu["right"] == "0"
    assert menu["top"] == "calc(100% + 4px)"
    assert menu["background"] == "var(--sidebar)"
    assert menu["z-index"] == "12"
