"""#5015/#5573: Chat 스트림이 서버에서 검증한 등급으로 모델을 고른다."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from _support.pc_http_boundary import RecordingModel, chat_request, sse_frames, stream_body
from app import chat_routes as routes
from app.model_policy import ADMIN_B14_MODEL_ID
from padiem_control_plane.product_tier_routes import (
    ProductTierLabel,
)
from padiem_control_plane.product_tier_routes_private import effective_active_route_for

OWNER = "usr_" + "a" * 32
SUBJECT = "sub_" + "a" * 32
WORKSPACE = "ws_" + "a" * 32
PC_TEXT = (
    "내 PC의 MeshCentralTrial 폴더에서 파일 목록을 보고, "
    "meshcentral-padiem-trial.txt 파일 내용을 읽어줘"
)
ALIASED_TEXT = "/plus " + PC_TEXT


class _History:
    def __init__(self) -> None:
        self.runs: list[dict] = []
        self.sealed: list[dict] = []
        self.exchanged: list[dict] = []

    async def append_exchange(
        self, user_id, conversation_id, user_text, answer, *, product_scope, **options,
    ):
        self.exchanged.append({"user_text": user_text, "answer": answer})
        return conversation_id or "chat_" + "s" * 32

    async def record_chat_pc_drive_run(self, **fields):
        self.runs.append(fields)
        return "chat_" + "s" * 32

    async def get_claw_run(self, user_id, run_id):
        return {
            "run_id": run_id,
            "conversation_id": "chat_" + "s" * 32,
            "result_summary": "ok",
            "action": "pc_files_query",
        }

    async def seal_run_terminal(self, **fields):
        self.sealed.append(fields)
        return True


class _AdminStore:
    def __init__(self, is_admin: bool) -> None:
        self.is_admin = is_admin

    async def is_google_admin(self, user_id):
        return self.is_admin

    async def runtime_access(self, user_id):
        return {"status": "approved", "tier": "max"}


def _install(monkeypatch, *, is_admin: bool, pc_entry: bool = False):
    import app.chat_pc_drive as lane
    import app.pc_work_context as context

    model = RecordingModel()
    history = _History()

    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(routes, "current_user_id", lambda request: OWNER)

    monkeypatch.setattr(lane, "auth_ready", lambda request: True)
    monkeypatch.setattr(lane, "current_user_id", lambda request: OWNER)

    async def owner(request, uid):
        return SimpleNamespace(session_id="sess"), SUBJECT, WORKSPACE

    async def grant(request, session, *, device_id=None):
        return True

    async def selection(request, *, owner_id, workspace_id):
        return SimpleNamespace(status="none", device_id=None)

    async def work_context(
        request, *, owner_id, workspace_id, session_id, selected_device_id,
    ):
        # The turn has a verified PC; this harness only exercises tier/model
        # selection, so the inventory is one READY device.
        return SimpleNamespace(
            devices=(SimpleNamespace(device_id="node/mesh/owner-pc", state="READY"),),
            selected_confirmed=False,
            execution=SimpleNamespace(ready=False),
        )

    async def _entry(request, *, uid, model_id):
        return pc_entry

    monkeypatch.setattr(lane, "_resolve_chat_owner", owner)
    monkeypatch.setattr(lane, "_check_mesh_grant", grant)
    monkeypatch.setattr(lane, "pc_tool_entry_available", _entry)
    monkeypatch.setattr(context, "read_saved_device_selection", selection)
    monkeypatch.setattr(context, "resolve_pc_work_context", work_context)
    monkeypatch.setattr(context, "render_pc_work_context", lambda pc_context: "")
    return model, history, _AdminStore(is_admin)


def _request(payload, model, history, admin_store):
    request = chat_request(payload, history, model)
    request.app.state.b66_member_admin_store = admin_store
    return request


def _payload(tier: str, text: str = PC_TEXT) -> dict:
    return {"messages": [{"role": "user", "content": text}], "tier": tier}


def test_admin_tier_reaches_the_chat_request(monkeypatch) -> None:
    model, history, admin_store = _install(monkeypatch, is_admin=True)

    status, raw = asyncio.run(stream_body(
        _request(_payload("admin"), model, history, admin_store),
    ))

    assert status == 200, raw
    assert sse_frames(raw)[-1][0] == "done"
    assert len(model.calls) == 1
    assert model.calls[0]["policy"].model_id == ADMIN_B14_MODEL_ID
    # No browser-supplied PC plan or target rides this surface's request.
    assert "agent_plan" not in model.calls[0]
    assert "tool_arguments" not in model.calls[0]
    assert history.runs == []


def test_non_admin_admin_tier_is_refused_before_the_lane(monkeypatch) -> None:
    model, history, admin_store = _install(monkeypatch, is_admin=False)

    status, raw = asyncio.run(stream_body(
        _request(_payload("admin"), model, history, admin_store),
    ))

    assert status == 403
    assert json.loads(raw)["error"]["code"] == "admin_forbidden"
    assert model.calls == []
    assert history.runs == []


def test_a_pc_capable_turn_defers_only_after_the_administrator_gate(monkeypatch) -> None:
    """The deferral cannot be a way around the tier and grade gates.

    An administrator tier from a non-administrator is refused with its own 403
    even when this account could be offered PC tools: the refusal decision is
    taken first, so no PC turn is ever started for a caller who is not allowed
    the tier it asked for.
    """
    model, history, admin_store = _install(
        monkeypatch, is_admin=False, pc_entry=True,
    )

    status, raw = asyncio.run(stream_body(
        _request(_payload("admin"), model, history, admin_store),
    ))

    assert status == 403
    assert json.loads(raw)["error"]["code"] == "admin_forbidden"
    assert model.calls == []


def test_plus_tier_reaches_the_chat_request(monkeypatch) -> None:
    model, history, admin_store = _install(monkeypatch, is_admin=False)
    expected = effective_active_route_for(ProductTierLabel.PLUS).model_id

    status, raw = asyncio.run(stream_body(
        _request(_payload("plus"), model, history, admin_store),
    ))

    assert status == 200, raw
    assert sse_frames(raw)[-1][0] == "done"
    assert len(model.calls) == 1
    assert model.calls[0]["policy"].model_id == expected
    assert model.calls[0]["policy"].model_id != (
        effective_active_route_for(ProductTierLabel.FREE).model_id
    )


def test_slash_text_without_tier_keeps_the_default_model_and_prompt(
    monkeypatch,
) -> None:
    model, history, admin_store = _install(monkeypatch, is_admin=False)
    expected = effective_active_route_for(ProductTierLabel.FREE).model_id

    status, raw = asyncio.run(stream_body(
        _request(
            {"messages": [{"role": "user", "content": ALIASED_TEXT}]},
            model, history, admin_store,
        ),
    ))

    assert status == 200, raw
    assert sse_frames(raw)[-1][0] == "done"
    assert model.calls[0]["policy"].model_id == expected
    # Slash-prefixed text is ordinary prompt text and is never rewritten.
    assert model.calls[0]["messages"][0]["content"] == ALIASED_TEXT
    assert history.exchanged[0]["user_text"] == ALIASED_TEXT


def test_admin_tier_keeps_slash_text_in_the_chat_prompt(monkeypatch) -> None:
    model, history, admin_store = _install(monkeypatch, is_admin=True)

    status, raw = asyncio.run(stream_body(
        _request(_payload("admin", ALIASED_TEXT), model, history, admin_store),
    ))

    assert status == 200, raw
    assert sse_frames(raw)[-1][0] == "done"
    assert model.calls[0]["policy"].model_id == ADMIN_B14_MODEL_ID
    # Slash-prefixed text is ordinary prompt text and is never rewritten.
    assert model.calls[0]["messages"][0]["content"] == ALIASED_TEXT
    assert history.exchanged[0]["user_text"] == ALIASED_TEXT
