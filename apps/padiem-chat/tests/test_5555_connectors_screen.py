"""#5555 — the Connectors screen reads as one page.

The representative's review of the live screen found a duplicated header, a
wall of top copy, and cards that mixed a capability with a connection state.
These are source contracts for the screen, so a later change cannot quietly
bring the old shape back:

- ONE_PAGE_NAME: the page name is the English ``Connectors`` in both locales,
  and the view header does not repeat it in a second language.
- SHORT_HEADER: the header keeps one short line, and the long explanation
  lives in a disclosure.
- STATUS_BEFORE_CAPABILITY: on every card the connection state is the first
  line after the name and the supported capability is the second, so a
  supported capability is never read as a connected state.
- ONE_STATUS_VOCABULARY: connected / connecting / not connected / could not
  verify / preparing, and the card never claims a state the server did not
  prove.
- GRID: two columns on a desktop, one column on a phone, and every card keeps
  the same padding, the same action row and a 44px action target.
- NO_BACKEND_CHANGE: the screen still reuses the existing endpoints, the
  existing owner-scoped readback and the existing connection actions.
"""
from __future__ import annotations

import re
from pathlib import Path

from _support.connectors_screen import (
    capability_nav_css,
    connector_management_js,
    connection_state_js,
    device_manager_js,
    home_choices_js,
    index_html,
    locale_source,
)

HTML = index_html()
LOCALE = locale_source()
CONNECTOR_JS = connector_management_js()
HOME_JS = home_choices_js()
CSS = capability_nav_css()


def _card(anchor: str) -> str:
    start = HTML.index(anchor)
    end = HTML.index("</div>", start)
    return HTML[start:end]


# ── the page name ──────────────────────────────────────────────────────────


def test_the_page_name_is_the_korean_connection_word_in_korean():
    # Connector unification: the shared header's big title is the Korean word
    # every other standalone page uses; the eyebrow carries the English name.
    assert '"connectors-title": "연결"' in LOCALE
    assert '"connectors-kicker": "Padiem Connectors"' in LOCALE
    assert '"connectors-title": "Connections"' in LOCALE
    assert '"connectors-title": "커넥터"' not in LOCALE
    view = HTML[HTML.index('id="connectorsView"'):HTML.index('id="connectorsViewBody"')]
    assert 'data-locale-key="connectors-title">연결<' in view
    assert 'class="standalone-view-kicker" data-locale-key="connectors-kicker"' in view


def test_no_korean_connector_word_is_left_in_a_display_string():
    """#5555: the page name is the English ``Connectors`` everywhere."""
    for name, text in (
        ("index.html", HTML),
        ("locale.js", LOCALE),
        ("claw-connector-management.js", CONNECTOR_JS),
    ):
        for number, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith(("//", "/*", "*", "<!--", "#")):
                continue
            assert "커넥터" not in stripped, f"{name}:{number}: {stripped[:80]}"
    view = HTML[HTML.index('id="connectorsView"'):HTML.index('id="connectorsViewBody"')]
    # Connector unification: the shared header component carries the English
    # eyebrow above the Korean title.
    rendered = re.sub(r"<!--.*?-->", "", view, flags=re.DOTALL)
    assert "connectors-kicker" in rendered
    assert "Padiem Connectors" in rendered


def test_every_service_card_has_a_mark_before_its_name():
    """#5553: the mark reuses the design system's letter chip, no new asset.

    The mark is drawn from the card's own attribute, so the reviewed card
    element structure is untouched.
    """
    for anchor, mark in (
        ('id="connectorComputerCard"', "PC"),
        ('data-connector-id="connector:google:drive@1"', "D"),
        ('id="connectorGithubCard"', "GH"),
        ('data-connector-id="connector:google:gmail@1"', "M"),
        ('data-connector-id="connector:telegram:bot@1"', "T"),
        ('data-connector-id="connector:slack:workspace@1"', "S"),
        ('data-connector-id="connector:google:calendar@1"', "C"),
    ):
        card = _card(anchor)
        assert f'data-service-mark="{mark}"' in card, anchor
        # The name still comes first in the card's own information order.
        status = min(
            (card.index(token) for token in
             ("capability-workspace", "capability-soon", "capability-read")
             if token in card),
            default=len(card),
        )
        assert card.index("<strong") < status, anchor
    # The two permanently "preparing" cards are gone: the server projection
    # never carried Discord or Kakao Business, so they could never activate.
    for anchor, mark in (
        ('data-connector="discord"', "DC"),
        ('data-connector="kakao-business"', "KB"),
    ):
        assert anchor not in HTML
        assert f'data-service-mark="{mark}"' not in HTML
    # The chip is a letter in the card's own tokens: no image asset and no
    # provider logo is introduced.
    assert "[data-service-mark]::before" in CSS
    assert "attr(data-service-mark)" in CSS
    assert "url(" not in CSS.split("attr(data-service-mark)")[0][-200:]


def test_the_dialog_title_uses_the_same_name():
    dialog = HTML[HTML.index('id="connectorsDialog"'):HTML.index('id="connectorsLiveStatus"')]
    assert 'data-locale-key="connectors-title">연결<' in dialog
    assert "커넥터" not in dialog


# ── the header copy ────────────────────────────────────────────────────────


def test_the_header_keeps_one_short_line_without_a_details_block():
    # Owner decision 2026-10-23 (#5555 comment): the "자세히 보기" disclosure is
    # removed. The one-line tagline is the whole header copy; the long
    # explanation text lives nowhere on this screen.
    view = HTML[HTML.index('id="connectorsView"'):HTML.index('id="connectorsViewBody"')]
    assert 'data-locale-key="connectors-note">연결된 서비스와 기기를 관리합니다.<' in view
    assert "<details" not in view
    assert "connectors-note-details" not in view
    assert "connectors-note-toggle" not in view
    assert "자세히 보기" not in view
    assert "읽기 지원 여부와" not in view
    assert '"connectors-note": "연결된 서비스와 기기를 관리합니다."' in LOCALE
    assert '"connectors-note-details"' not in LOCALE
    assert '"connectors-note-toggle"' not in LOCALE


# ── the card information order ──────────────────────────────────────────────


def test_every_service_card_shows_the_state_before_the_capability():
    for anchor in (
        'data-connector-id="connector:google:drive@1"',
        'data-connector-id="connector:google:gmail@1"',
        'data-connector-id="connector:telegram:bot@1"',
        'data-connector-id="connector:slack:workspace@1"',
        'data-connector-id="connector:google:calendar@1"',
    ):
        card = _card(anchor)
        state = card.index("data-connector-workspace")
        capability = card.index("data-connector-support")
        assert state < capability, anchor
        # The name still comes first.
        assert card.index("<strong") < state, anchor


def test_the_computer_card_separates_its_state_from_its_setup_note():
    card = _card('id="connectorComputerCard"')
    assert card.index('id="clawComputerLiveStatus"') < card.index(
        'data-locale-key="claw-home-computer-setup"'
    )
    # The setup note is a capability line, not a state line.
    assert 'class="capability-read" data-locale-key="claw-home-computer-setup"' in card


# ── one status vocabulary ──────────────────────────────────────────────────


def test_the_github_card_uses_the_shared_status_vocabulary():
    assert 'tr("연결됨","Connected")' in CONNECTOR_JS
    assert 'tr("미연결","Not connected")' in CONNECTOR_JS
    assert 'tr("확인 불가","Could not verify")' in CONNECTOR_JS
    # The old wording mixed the state with the switch position.
    assert "연결됨 · ON" not in CONNECTOR_JS
    assert "연결 상태 확인 불가" not in CONNECTOR_JS


def test_a_failed_status_read_is_never_reported_as_not_connected():
    # #5553: the card reads the ONE shared state, and the shared
    # classification keeps "could not verify" separate from "not connected".
    shared = connection_state_js()
    assert "컴퓨터 연결 상태를 확인하지 못했습니다." in HOME_JS
    assert "The computer connection status could not be confirmed." in HOME_JS
    assert 'return STATE.UNAVAILABLE' in shared
    # The "no approved computers" wording stays a different state.
    assert "아직 승인된 컴퓨터가 없습니다." not in HOME_JS


def test_the_computer_state_comes_from_the_existing_device_directory_reader():
    # #5553: the device directory module stays the ONLY reader of the
    # canonical endpoint, and the card reads what it publishes.
    assert '"/api/claw/local-access/devices"' in device_manager_js()
    assert "/api/claw/local-access/devices" not in HOME_JS
    assert "PadiemComputerConnectionState" in HOME_JS
    assert "padiem:computer-connection" in HOME_JS


# ── the grid and the action row ────────────────────────────────────────────


def test_the_grid_is_two_columns_on_a_desktop_and_one_on_a_phone():
    assert re.search(r"\.capability-grid\s*\{[^}]*grid-template-columns:\s*repeat\(2,", CSS)
    assert re.search(r"@media \(max-width: 720px\)\s*\{[^}]*\.capability-grid\s*\{[^}]*grid-template-columns:\s*minmax\(0, 1fr\)", CSS, re.DOTALL)


def test_every_card_keeps_the_same_padding_and_a_44px_action_target():
    assert re.search(r"\.capability-card\s*\{[^}]*padding:\s*16px", CSS)
    assert re.search(r"\.capability-card \.connector-retry\s*\{[^}]*min-height:\s*44px", CSS)


def test_connectors_top_spacing_comes_from_the_shared_frame_token():
    # #9563 (4): the band above the kicker must not return as a
    # connectors-only top offset. The view takes the shared six-panel
    # page padding, and no stylesheet gives .connectors-view its own
    # top padding or margin.
    static = Path(__file__).resolve().parents[1] / "static"
    glass = (static / "padiem-glass-panel-layout.css").read_text(encoding="utf-8")
    standalone = (static / "standalone-views.css").read_text(encoding="utf-8")
    assert "--padiem-six-panel-page-padding:" in glass
    assert re.search(
        r":is\([^)]*\.connectors-view[^)]*\)\s*\{[^}]*padding:\s*var\(--padiem-six-panel-page-padding\)",
        glass, re.DOTALL)
    assert not re.search(r"\.connectors-view\s*\{[^}]*padding-top\s*:", standalone)
    assert not re.search(r"\.connectors-view[^{]*\{[^}]*margin-top\s*:", standalone)


def test_the_glass_tokens_and_the_existing_status_colours_are_reused():
    # No new palette: the existing tokens and the existing state selectors stay.
    # (#7187 R3 3차 removed the fallback — the token is always defined now.)
    assert "var(--accent-strong)" in CSS
    assert "var(--accent-strong," not in CSS
    assert '.capability-card[data-connector-status="connected"] .capability-workspace' in CSS
    assert "padiem-glass" in CSS


# ── the backend is untouched ────────────────────────────────────────────────


def test_no_connector_endpoint_or_permission_contract_changed():
    # The screen still uses the existing connection endpoints only.
    assert '"/api/connectors/github/status"' in CONNECTOR_JS
    assert '"/api/connectors/github/disconnect"' in CONNECTOR_JS
    assert '"/api/connectors/google/drive/disconnect"' in CONNECTOR_JS
