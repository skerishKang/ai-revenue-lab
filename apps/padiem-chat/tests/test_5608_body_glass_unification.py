"""#5608/#5028: the util and meeting bodies read as one PADIEM surface.

2026-11-01: the 의원3종 panels moved to their own app, so the util page keeps
only the PDF → Markdown surface. What still belongs here is the shared frame
membership, the single glass shell (no double inset) and the shared page-title
contract.
"""

from __future__ import annotations

from pathlib import Path

from css_rules import (
    declaration,
    find_rules_with_selector,
    is_list_items,
    parse_rules,
    rule_selector_list_contains,
    strip_comments,
)

# #8060: shipped reads live in _support; the parsed CSS checks stay.
from _support import body_glass_unification_source as sheets

FRAME = sheets.sheet("shared-six-panel-frame.css") + sheets.sheet("padiem-glass-panel-layout.css")
UTIL_CSS = sheets.sheet("util-menu.css")
MEETING_CSS = sheets.sheet("meeting-capture.css")


def _by_state(blocks: list) -> dict:
    """Split the shared primary rule's blocks into base / hover / focus-visible."""
    states = {}
    for rule in blocks:
        state = "base"
        if any(selector.endswith(":hover") for selector in rule.selectors):
            state = "hover"
        elif any(selector.endswith(":focus-visible") for selector in rule.selectors):
            state = "focus"
        assert state not in states, f"two {state} blocks in the shared rule"
        states[state] = rule
    assert set(states) == {"base", "hover", "focus"}, states
    return states


def _targets(rule) -> frozenset:
    """Every target listed in the block's :is()/``:where()`` groups."""
    return frozenset(
        item for selector in rule.selectors for item in is_list_items(selector)
    )


def test_util_view_joins_every_six_panel_frame_lane() -> None:
    frame_lists = [segment for segment in FRAME.split(":is(") if ".meeting-view" in segment]
    assert len(frame_lists) >= 5, "expected the frame paint, geometry, ultrawide, eyebrow and collapse lanes"
    for segment in frame_lists:
        assert ".util-view" in segment, "a six-panel lane is missing .util-view"


def test_the_pdf_shell_flattens_inside_the_glass_frame() -> None:
    block = UTIL_CSS[UTIL_CSS.index("#5028/#5608: inside the shared six-panel frame"):]
    assert "@media (min-width: 921px)" in block
    assert 'html[data-theme="padiem-glass"] body .app-shell[data-state="util"]' in block
    assert ".pdfmd-shell" in block
    assert "padding: 0" in block and "box-shadow: none" in block
    assert "backdrop-filter: none" in block


def test_meeting_transcript_height_is_capped_for_the_first_screen() -> None:
    # #5028: the idle transcript no longer over-expands the bright panel.
    assert "min-height: clamp(180px, 24vh, 260px)" in MEETING_CSS
    assert "min-height: clamp(200px, 30vh, 330px)" not in MEETING_CSS


def test_util_header_joins_the_shared_page_title_contract() -> None:
    html = sheets.sheet("index.html")
    header = html[html.index('class="util-header tool-head"') : html.index("</header>", html.index('class="util-header tool-head"'))]
    # #7172: the page heading is the UTIL first screen; the one tool's name
    # (PDF → Markdown) belongs to its card below, and comes back when the
    # tool itself is open.
    # #9566 PR1: header classes moved to the common frame (tool-kicker /
    # tool-title / tool-desc); ids and locale keys stay.
    assert 'class="tool-kicker" id="utilKicker"' in header and "Padiem Util" in header
    assert "PDF → Markdown" not in header
    assert 'class="tool-title"' in header
    assert 'data-locale-key="util-title"' in header and ">유틸</h2>" in header
    assert 'class="tool-desc" id="utilTagline"' in header
    assert "자주 쓰는 문서·홍보 도구 모음" in header
    STANDALONE_CSS = sheets.sheet("standalone-views.css")
    title_list = STANDALONE_CSS[STANDALONE_CSS.index(".app-shell:is([data-state=\"meeting\"],") : STANDALONE_CSS.index("font-weight: 770")]
    assert '[data-state="util"]' in title_list
    kicker_list = STANDALONE_CSS[STANDALONE_CSS.index(":is(.standalone-view-kicker,.calendar-view-kicker") - 200 : STANDALONE_CSS.index(":is(.standalone-view-kicker,.calendar-view-kicker") + 60]
    assert '[data-state="util"]' in kicker_list
    stack_list = STANDALONE_CSS[STANDALONE_CSS.index(".util-header > div") - 400 : STANDALONE_CSS.index(".util-header > div")]
    assert '[data-state="util"]' in stack_list


def test_the_primary_action_matches_the_chat_claw_send_color() -> None:
    """#7162/#7172: one shared rule carries the send-button navy everywhere.

    #7162 absorbed #5608's glass-only navy into the app-wide shared primary
    rule; #7172 added the util toolbox buttons to every block. #7186 reads the
    rule through css_rules, so selector order, line wrapping and comments are
    not part of the contract -- tests/test_css_rules_helper.py proves that
    property for every stylesheet read this way.
    """
    polish = parse_rules(sheets.sheet("padiem-chat-ui-polish.css"))
    blocks = find_rules_with_selector(polish, ".util-tool-open")
    assert len(blocks) == 3, "base, hover and focus-visible share one selector list"
    states = _by_state(blocks)
    base, hover, focus = states["base"], states["hover"], states["focus"]
    for block in blocks:
        assert rule_selector_list_contains(block, ".util-tool-open", ".pdfmd-btn-primary")
    members = {_targets(rule) for rule in blocks}
    assert len(members) == 1, "the three state blocks list the same targets"
    # #7187 R3: the numbers moved to padiem-tokens.css, so the rule now names
    # the tokens. The token file pins the literal values these asserts kept.
    assert declaration(base, "background") == "var(--primary-bg)"
    # Check the resolved foreground in all five themes, preserving exact white.
    from _support.primary_action_color import primary_foreground_by_theme
    from _support.calendar_palette import THEMES
    measured = primary_foreground_by_theme(declaration(base, "color"))
    assert measured == {theme: (255, 255, 255) for theme in THEMES}, measured
    assert declaration(base, "border-color") == "var(--primary-border)"
    assert declaration(hover, "background") == "var(--primary-hover-bg)"
    assert declaration(hover, "border-color") == "var(--primary-hover-border)"
    assert declaration(focus, "outline") == "3px solid var(--primary-focus)"
    # The glass-only copy is gone; one rule carries the decision.
    assert 'html[data-theme="padiem-glass"] .pdfmd-btn-primary' not in strip_comments(UTIL_CSS)
    # #9566 PR1: util list header typography and spacing come from the common
    # frame sheet now, so the local h2/tagline spacing rules are gone.
    assert ".util-header h2" not in UTIL_CSS
    assert ".util-header .standalone-view-tagline" not in UTIL_CSS
    assert ".tool-title" in sheets.sheet("tool-frame.css")
