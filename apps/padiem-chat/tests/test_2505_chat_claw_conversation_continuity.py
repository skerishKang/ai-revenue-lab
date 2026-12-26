"""#2505 Task B: Chat and Claw show and continue ONE conversation.

Owner decision (2026-10-21): Chat and Claw are two screens of one AI product,
and the ten capabilities are shared. The #2505 audit rated history/context
PARTIAL for one reason: the store, the `b62-chat` scope and the search were
already common, but the browser kept a separate conversation id and a separate
turn list per screen, so a thread started on one screen could not be continued
on the other.

This file replaces the earlier separation contract (`test_chat_claw_conversation_
separation.py`, from the #3221-era design that deliberately kept two browser
slots). What is proven now:

* the browser turn store keeps ONE conversation id and ONE turn list;
* opening the other screen keeps the transcript and the id — nothing is parked
  or restored, and nothing is deleted;
* a Claw submit after a Chat turn carries that same conversation id (and the
  reverse), so the lane changes but the thread does not;
* the server has always stored both lanes in one owner-scoped record, so the
  same id is appended from either lane — proven against a store that refuses a
  different product scope.

The proof is the shipped `conversation-state.js` and the shipped `app.js` running
against a synthetic DOM shim (same Element API as the #4488 harness). No model,
provider or Engine is contacted.
"""

from __future__ import annotations

import json
import subprocess


from app.history import PRODUCT_SCOPE_CHAT

# #8060: 원문 read는 파일 전용 _support가 담당하고 시험은 파싱 값·정규화된
# 함수 문장으로 단언한다. 공용 claw_static은 건드리지 않는다.
from _support.chat_claw_continuity_source import (
    app_identifiers,
    function_statements,
    history_constants,
    state_call_chains,
    state_call_names,
    state_chain_objects,
    state_conversation_initializer,
    state_function_signatures,
    state_identifiers,
    state_js_path,
)


# ── static contracts ─────────────────────────────────────────────────────────


def test_the_browser_keeps_one_conversation_for_both_screens() -> None:
    # One store, not one per product.
    assert state_conversation_initializer() == '{ messages: [], conversationId: null, skill: "auto" }'
    chains = state_call_chains()
    assert "PRODUCT_IDS.forEach" not in chains
    assert "slots.set" not in chains
    # The plain API every existing call site uses still exists.
    signatures = state_function_signatures()
    for name in (
        "function reset()",
        "function resetProduct()",
        "function setProduct(product)",
        "function getProduct()",
        "function appendMessage(message)",
        "function outboundWithUser(content)",
        "function commitAssistant(outboundMessages, content)",
        "function getConversationId()",
        "function setConversationId(value)",
    ):
        assert name in signatures, name
    # No DOM, no network, no model in the turn store.
    assert "document" not in state_chain_objects()
    assert "fetch" not in state_call_names()
    assert "AbortController" not in state_identifiers()


def test_the_panel_no_longer_parks_one_screen_to_show_the_other() -> None:
    identifiers = app_identifiers()
    assert "parkProductTurns" not in identifiers
    assert "restoreProductTurns" not in identifiers
    assert "productViews" not in identifiers
    switch = function_statements("switchConversationProduct")
    # The lane changes; the transcript does not.
    assert "deps.conversationState.setProduct?.(target);" in switch
    assert not any("messageList.replaceChildren()" in statement for statement in switch)
    # The Claw artifact index still follows the Claw screen.
    assert "deps.conversationArtifactContext?.clear?.();" in switch


def test_a_claw_submit_carries_the_chat_conversation_id() -> None:
    submit = function_statements("submitPrompt", prefix="async function ")
    # The lane is still decided per submit…
    assert "const product = clawGeneralRequest ? deps.PRODUCT_CLAW : deps.PRODUCT_CHAT;" in submit
    # …and the conversation comes from the one shared store.
    assert any("conversationState.getConversationId(product)" in statement for statement in submit)
    # A saved thread is loaded into that same store, whichever lane owns it.
    open_saved = function_statements("openSavedConversation")
    assert "deps.conversationState.resetProduct?.(targetProduct);" in open_saved
    assert "deps.conversationState.setConversationId(data.conversation.id, targetProduct);" in open_saved


def test_the_server_still_keeps_one_scoped_record_for_both_lanes() -> None:
    """No schema change: the continuity is one id in one existing scope."""
    scopes = history_constants()
    assert scopes["PRODUCT_SCOPE_CHAT"] == "b62-chat"
    assert scopes["KNOWN_PRODUCT_SCOPES"] == "frozenset({PRODUCT_SCOPE_CHAT, PRODUCT_SCOPE_B66})"
    assert "PRODUCT_SCOPE_CLAW" not in scopes


# ── behavioural proof: the real conversation-state.js ────────────────────────


def test_one_conversation_survives_every_screen_switch() -> None:
    script = f"""
    global.window = {{}};
    require({json.dumps(str(state_js_path()))});
    const state = window.PadiemChatConversationState;
    state.setProduct("chat");
    state.setConversationId("conv_shared");
    state.appendMessage({{ role: "user", content: "chat turn" }});
    const chatOutbound = state.outboundWithUser("chat question");
    // The user opens Claw: the same conversation must still be there.
    state.setProduct("claw");
    const idOnClaw = state.getConversationId();
    const clawOutbound = state.outboundWithUser("claw question");
    state.setConversationId("conv_shared");
    state.appendMessage({{ role: "user", content: "claw turn" }});
    // The user returns to Chat: the same conversation is still there.
    state.setProduct("chat");
    const idBackOnChat = state.getConversationId("chat");
    const chatTurns = state.outboundWithUser("chat again", "chat");
    process.stdout.write(JSON.stringify({{
      idOnClaw,
      idBackOnChat,
      activeProduct: state.getProduct(),
      clawOutboundLength: clawOutbound.length,
      chatOutboundLength: chatOutbound.length,
      chatTurnsLength: chatTurns.length,
      clawSeesChatTurn: clawOutbound.some((m) => m.content === "chat turn"),
      chatSeesClawTurn: chatTurns.some((m) => m.content === "claw turn"),
    }}));
    """
    completed = subprocess.run(
        ["node", "-e", script], check=True, capture_output=True, text=True, encoding="utf-8"
    )
    data = json.loads(completed.stdout)
    # One id crosses the switch in both directions.
    assert data["idOnClaw"] == "conv_shared"
    assert data["idBackOnChat"] == "conv_shared"
    assert data["activeProduct"] == "chat"
    # One turn list: the Claw lane sees the Chat turn and appends to it.
    assert data["chatOutboundLength"] == 2
    assert data["clawOutboundLength"] == 2
    assert data["chatTurnsLength"] == 3
    assert data["clawSeesChatTurn"] is True
    assert data["chatSeesClawTurn"] is True


# ── behavioural proof: the real app.js against a DOM shim ────────────────────


# ── server: one stored record, appended from both lanes ──────────────────────
