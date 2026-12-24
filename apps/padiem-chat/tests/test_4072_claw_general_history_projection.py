from _r5_function_source import definition_source
"""#4072/#3928: real B54 general P01 result → existing owner run-history port.

Real TestClient route with provider-fake adapter; no Production D1, model,
Drive, Office, secrets, or external network activity.
"""


# #8060 51차: 시트·서버 소스 원문 읽기는 _support/claw_static이 담당하고
# 시험은 부재 금지 경계·구조 핀과 실행 관찰을 단언한다. 이 모듈은 원문
# read를 갖지 않는다.
from _support import claw_static


def test_storage_projection_has_no_fake_lineage_or_private_details():
    text = claw_static.server_source("claw_general_run_history")
    assert 'action="general"' in text
    assert 'channel="web"' in text
    assert 'status="completed"' in text
    assert "conversation_id=conversation_id" in text
    assert "artifact_document_id=None" in text
    assert "except Exception:" in text
    for forbidden in ("wrangler", "drive.files", "file_modified", "pdf_exported", "localStorage", "subprocess"):
        assert forbidden not in text

# #3929: the optional canonical conversation is no longer ignored when
# explicitly supplied. It is OWNER-checked before dispatch, then projected
# with the server-resolved canonical CP tenant, never browser workspace_id.


# #3936 Tabbit regression: a completed generic Claw reply becomes a real owner
# conversation. Continuation MUST use server-stored turns, not forged browser
# history, and saving may never turn a completed P01 into a retryable failure.


def test_browser_history_bridge_requires_owner_run_link_not_title():
    app = claw_static.sheet("app.js")
    module = claw_static.sheet("chat-history-module.js")
    assert "const clawConversationIds = new Set();" in app
    # The verified run-link filter moved with loadRecentConversations into
    # chat-history-module.js (#7216 R5 step 3); the same strings pin it there.
    assert 'run?.action === "general"' in module
    assert "run?.session?.conversation_id" in module
    assert "openClawWorkspace();" in app
    # #4806 made the resumed turn continue below the original home content, so
    # the owner-verified Claw bridge now also restores the saved transcript.
    # The contract asserted here is unchanged: the bridge keys on the owner run
    # link, never on a title, and it must preserve the Claw surface.
    assert "deps.showConversation({ preserveClaw: isVerifiedClawThread, restoreSaved: true });" in definition_source("openSavedConversation")
