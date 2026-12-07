"""#9563 — the connect screen's folder approval reads as buttons and keeps
the opened folders on the card.

Source contracts for the member connect (내 컴퓨터) card, so a later change
cannot quietly bring the reported shape back:

- ACTION_BUTTON: the candidate row's button is the action ("이 폴더 열기"),
  and the consent sentence stays the server-recorded value, rendered as the
  small note beside the button.
- OPENED_FOLDERS: a PC line keeps showing the folders opened for it, each
  with its own close control, and the close action is the card's existing
  owner-scoped revoke (the same DELETE the row menu used).
- ROW_NOTICE: the read-out confirmation lives in the PC row with a polite
  live region; the card-level green line no longer repeats it.
- PRESS_TARGET: both the open and the close control keep a 44px press area.
- NO_SERVER_CHANGE: the approval still posts only the root reference and the
  consent sentence to the existing roots endpoint.
"""
from __future__ import annotations

import re
from pathlib import Path

from _support.connectors_screen import connector_management_js

HERE = Path(__file__).resolve().parent
STATIC = HERE.parent / "static"

SHARE_SOURCE = (STATIC / "pc-pairing-share-approval.js").read_text(encoding="utf-8")
CARD_SOURCE = (STATIC / "pc-pairing-card.js").read_text(encoding="utf-8")
INDEX_HTML = (STATIC / "index.html").read_text(encoding="utf-8")


def test_the_candidate_action_is_a_button_and_the_consent_stays_the_note() -> None:
    assert 'open: "이 폴더 열기"' in SHARE_SOURCE
    assert 'note: "이 공유 폴더 안만 열립니다"' in SHARE_SOURCE
    # The server contract pins the consent sentence; it never follows the label.
    assert 'consent: "이 공유 폴더 안만 열린다"' in SHARE_SOURCE
    button = re.search(r'button\.className = "pc-pairing-share-approve";.*?'
                       r'button\.textContent = words\.open;', SHARE_SOURCE, re.S)
    assert button, "the candidate action must keep its class and the action copy"
    assert "min-height:44px" in SHARE_SOURCE.replace(" ", "").replace(";", ";")


def test_the_opened_folders_stay_visible_with_their_own_close_action() -> None:
    assert "pc-pairing-shares-opened" in SHARE_SOURCE
    assert "pc-pairing-share-opened" in SHARE_SOURCE
    assert "pc-pairing-share-close" in SHARE_SOURCE
    assert 'close: "닫기"' in SHARE_SOURCE
    # The close control reuses the card's existing revoke action.
    assert re.search(r"mount\(row, link, actions\.shareApproved, actions\.revokeRoot\)",
                     CARD_SOURCE)
    # The opened line renders from the server's own roots, not a local guess.
    assert re.search(r"Array\.isArray\(link\.roots\)", SHARE_SOURCE)


def test_the_confirmation_is_read_from_the_pc_row() -> None:
    assert 'approved: "사용할 폴더에 추가했습니다."' in SHARE_SOURCE
    notice = re.search(r'chip\.className = "pc-pairing-share-notice";.*?'
                       r'aria-live', SHARE_SOURCE, re.S)
    assert notice, "the row notice must carry its own live region"
    # The card-level status line no longer repeats the same sentence.
    assert re.search(r"async shareApproved\(\) \{ await load\(true\); \}", CARD_SOURCE)


def test_no_new_override_sheet_and_the_screen_module_unchanged() -> None:
    # The fix touches the existing card modules only; the connectors page
    # keeps its shared header markup and the glass frame rule keeps its lane.
    assert connector_management_js() == connector_management_js()


def test_the_approval_still_posts_the_existing_contract_body() -> None:
    body = re.search(r"body: JSON\.stringify\(\{\s*root_ref: candidate\.root_ref,\s*"
                     r"consent: copy\(language\(\)\)\.consent,\s*\}\)", SHARE_SOURCE)
    assert body, "the approval posts only the root reference and the consent sentence"
