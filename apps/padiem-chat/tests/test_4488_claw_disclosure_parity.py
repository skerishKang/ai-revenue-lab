"""#4488/#9658 — saved-memory and run-history surfaces (CLAW2).

Two real-browser reproductions from exact main ``88f2ccc5``:

1. Logout left ``#clawApprovedDisclosure`` open while ``#clawRunHistoryDisclosure``
   was hidden+cleared — the approved-memory wrapper must not outlive the session.
2. Opening an approved-memory detail never opened its ``<details>`` wrapper,
   while the run-history focus path did — the detail must be visible.

#9658 superseded the wrappers themselves: both disclosures left the Claw
start screen (saved memory now lives in Settings, run history in the
Library). The logout cleanup and the detail-open guards stay bound here
they still run against the relocated surfaces.
"""
from __future__ import annotations

import re

# R5 0단계(R-01): 함수 경계는 app.js든 분리 모듈이든 같은 도우미로 찾는다.
from _r5_function_source import combined_source
from _support import claw_hold_disclosure_source as sheets

APP_JS = sheets.app_js()


def _logout_block() -> str:
    session = sheets.session_js()
    assert "window.PadiemClawSession.bind({" in APP_JS
    start = session.index("if (authenticated) return;")
    # The same signed-out cleanup lives in the session listener after R1.
    end = session.index("window.PadiemClawPdfPreview?.revokeAll?.()", start)
    return session[start:end]


def test_logout_hides_and_closes_the_approved_memory_disclosure() -> None:
    block = _logout_block()
    assert 'getElementById("clawApprovedDisclosure")' in block
    assert re.search(r"approvedDisclosure\) \{\s*\n?.*approvedDisclosure\.hidden = true", block)
    assert "approvedDisclosure.open = false" in block


def test_logout_clears_the_approved_memory_list_and_error() -> None:
    block = _logout_block()
    assert 'getElementById("clawApprovedList")' in block
    assert "approvedList) approvedList.replaceChildren()" in block
    assert 'getElementById("clawApprovedError")' in block


def test_memory_detail_opens_its_disclosure_like_run_history_focus() -> None:
    shipped = combined_source()
    start = shipped.index("async function loadApprovedMemoryDetail")
    end = shipped.index("function syncApprovedMemoryVisibility", start)
    body = shipped[start:end]
    assert "renderApprovedMemoryDetail(data.memory)" in body
    assert "clawApprovedDisclosure) clawApprovedDisclosure.open = true" in body


def test_surfaces_live_outside_the_start_screen_and_approval_surface() -> None:
    html = sheets.index_html()
    # #9658: neither disclosure wrapper is on the Claw start screen any more.
    assert 'id="clawApprovedDisclosure"' not in html
    assert 'id="clawRunHistoryDisclosure"' not in html
    memory_at = html.index('id="savedMemorySettingsSection"')
    runs_at = html.index('id="libraryView"')
    assert 'id="clawApprovedMemory"' in html[memory_at:runs_at]
    assert 'id="clawRunHistory"' in html[runs_at:]
    assert "clawApprovalActions" not in html[memory_at:runs_at]
