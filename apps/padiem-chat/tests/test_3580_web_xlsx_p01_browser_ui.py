"""#3580 shipped browser script behavioral tests, no network or browser service."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import pytest

# #8060: shipped reads live in _support; the markup and behavior checks stay.
from _support import web_xlsx_p01_browser_source as sheets

SCRIPT = sheets.tests_path("web_xlsx_p01_owner_ui_node.js")


def test_hark_browser_p01_ui_has_closed_explicit_controls():
    html = sheets.sheet("index.html")
    js = sheets.sheet("claw-web-xlsx-sources.js")
    css = sheets.sheet("claw-local-handoff.css")
    for ident in (
        "clawWebXlsxP01Panel", "clawWebXlsxP01Selected",
        "clawWebXlsxP01Status", "clawWebXlsxP01Refresh",
        "clawWebXlsxP01Approve", "clawWebXlsxP01Deny",
    ):
        assert f'id="{ident}"' in html
        assert f'$("{ident}")' in js
    assert html.count('id="clawWebXlsxP01Approve"') == 1
    assert html.count('id="clawWebXlsxP01Deny"') == 1
    assert 'id="clawWebXlsxP01Approve" hidden disabled' in html
    assert 'id="clawWebXlsxP01Deny" hidden disabled' in html
    assert ".claw-web-office-approval[hidden]" in css
    assert 'aria-label="선택한 엑셀 원본의 읽기 허락"' in html
    assert 'id="clawWebXlsxP01Start" hidden disabled>파일 읽기 허락 요청</button>' in html
    assert 'SELECTIONS + "/" + encodeURIComponent(ref) + "/p01-decision"' in js
    assert 'SELECTIONS + "/" + encodeURIComponent(selectionRef) + "/p01-status"' in js
    assert 'body: JSON.stringify({ decision })' in js
    assert "attemptedRefs.add(ref)" in js
    assert 'credentials: "same-origin", cache: "no-store"' in js


def test_browser_real_xlsx_approval_ui_one_shot_and_server_only_state():
    if shutil.which("node") is None:
        pytest.skip("Node unavailable locally; required B62 Linux CI browser test")
    result = subprocess.run(
        ["node", str(SCRIPT)], capture_output=True, text=True, encoding="utf-8",
        timeout=20, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for marker in (
        "WEB_XLSX_REAL_BROWSER_OWNER_DECISION=PASS",
        "WEB_XLSX_ONE_SHOT_UNKNOWN_OUTCOME=PASS",
        "WEB_XLSX_SERVER_STATUS_ONLY=PASS",
        "WEB_XLSX_READ_WORKCOPY_CONVERSATION_HANDOFF=PASS",
        "WEB_XLSX_COMPLETED_RESULT_REUSE_NEW_APPROVAL=PASS",
        "WEB_XLSX_REUSE_SELECTION_FAILURE_NEVER_REPORTS_SUCCESS=PASS",
    ):
        assert marker in result.stdout


def test_existing_result_reuse_is_one_owner_scoped_adopt_call():
    """#3933: the panel owns the adopt call; nothing else may mint a source."""
    js = sheets.sheet("claw-web-xlsx-sources.js")
    assert "function validateAdopt" in js
    assert '"/artifact-followup/adopt"' in js
    assert '"/api/claw/conversations/"' in js
    assert "body.file.document_id !== body.adopted_from_artifact_id" in js
    assert "body.previous_approval_reused === false" in js
    assert "body.processing_started === false" in js
    assert "adoptFromArtifact" in js
    # The adopted source is selected through the EXISTING selection route, so
    # a brand-new P01 READ approval is required before any processing.
    assert "await reload(true)" in js
    assert "await selectSource(item, true)" in js
    # A caller can never inject a document identity or a base64 body here.
    assert "artifact_id: artifactId, integrity_ref: integrityRef" in js
    assert "base64" not in js.split("function validateAdopt")[1].split("function init")[0]
    # CTO blocker fix: the follow-up is complete only when the SEPARATE
    # selection actually bound, so a refused selection can never be announced
    # as a successful continuation.
    assert "const selected = await selectSource(item, true);" in js
    assert "selected !== true" in js
    assert "selectedDocumentId !== body.file.document_id" in js
    assert "!SELECTION_ID.test(String(selectedSelectionRef))" in js
    assert "자동으로 다시 시도하지 않습니다" in js
