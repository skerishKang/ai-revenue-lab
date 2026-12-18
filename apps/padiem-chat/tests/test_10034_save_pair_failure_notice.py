"""#10034: a swallowed exchange-save failure is logged and disclosed once."""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

from padiem_ai_core.b14_execution import B14RouteMetadata
from padiem_ai_core.b14_streaming import B14StreamEvent
from padiem_control_plane.product_tier_routes_private import free_primary_model_id

from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.main import create_app

import app.chat_pc_drive as lane
import app.pc_work_context as pc_work_context
from app import orchestration_routes as routes
from app.history import HistoryForbidden

CONVERSATION = "chat_" + "c" * 32
RUN = "chat_pcq_" + "a" * 32
ANSWER_MARKER = "PC 연결을 확인하지 못했습니다."
PRIVATE_BODY_MARKER = "private-store-body-must-not-log"


class _Records(logging.Handler):
    def __init__(self, records):
        super().__init__()
        self.records = records

    def emit(self, record):
        self.records.append(record)


def _capture_log(monkeypatch):
    records = []
    logger = logging.getLogger("test_10034_save_pair.capture")
    logger.handlers.clear()
    logger.setLevel(logging.WARNING)
    logger.propagate = False
    logger.addHandler(_Records(records))
    monkeypatch.setattr(lane, "_LOG", logger)
    return records


def _assert_one_save_log(records, *, exception="RuntimeError", at_suffix="append_exchange"):
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.WARNING
    message = record.getMessage()
    assert PRIVATE_BODY_MARKER not in message
    payload = json.loads(message)
    assert set(payload) == {"event", "stage", "exception", "at"}
    assert payload["event"] == "chat_pc_drive"
    assert payload["stage"] == "save_pair"
    assert payload["exception"] == exception
    assert payload["at"].endswith(":" + at_suffix), payload["at"]


class _Store:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    async def append_exchange(
        self, user_id, conversation_id, user_text, answer, *, product_scope,
    ):
        self.calls.append({
            "user_id": user_id,
            "conversation_id": conversation_id,
            "user_text": user_text,
            "answer": answer,
            "product_scope": product_scope,
        })
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def _wire_save_branch(monkeypatch, store, *, branch):
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(history_store=store)),
        cookies={},
    )
    context = SimpleNamespace(
        devices=() if branch == "no_target" else (
            SimpleNamespace(device_id="node/meshdomain1/owner-pc", state="READY"),
        ),
        tool_available=branch != "no_target",
    )

    async def _owner(request, uid):
        return SimpleNamespace(session_id="session-test"), "sub_" + "a" * 32, "tenant-test"

    async def _resolve(request, **kwargs):
        return context

    async def _save_selection(request, **kwargs):
        return SimpleNamespace(
            status=pc_work_context.SAVED_SELECTION_NONE, device_id=None,
        )

    async def _linked(request, uid):
        return []

    async def _grant(request, session, **kwargs):
        return branch != "denied"

    monkeypatch.setattr(lane, "auth_ready", lambda req: True)
    monkeypatch.setattr(lane, "current_user_id", lambda req: "usr_test")
    monkeypatch.setattr(lane, "_resolve_chat_owner", _owner)
    monkeypatch.setattr(lane, "_check_mesh_grant", _grant)
    monkeypatch.setattr(pc_work_context, "read_saved_device_selection", _save_selection)
    monkeypatch.setattr(pc_work_context, "linked_pc_targets", _linked)
    monkeypatch.setattr(pc_work_context, "resolve_pc_work_context", _resolve)
    monkeypatch.setattr(pc_work_context, "render_pc_work_context", lambda ctx: "PC")
    return request


async def _run_lane(request, *, conversation_id=CONVERSATION):
    return await lane.execute_chat_pc_drive_lane(
        request,
        user_text="PC 파일 목록",
        skill=None,
        model_id="test-model",
        conversation_id=conversation_id,
        selected_tool="files_list",
    )


def test_save_pair_logs_and_marks_unexpected_exception(monkeypatch):
    records = _capture_log(monkeypatch)
    store = _Store(RuntimeError(PRIVATE_BODY_MARKER))

    saved = asyncio.run(lane._save_pair(
        store, uid="usr_test", conversation_id=CONVERSATION,
        user_text="질문", answer="답",
    ))

    assert saved == CONVERSATION
    assert isinstance(saved, lane._UnsavedExchange)
    _assert_one_save_log(records)


def test_save_pair_history_forbidden_stays_none_and_silent(monkeypatch):
    records = _capture_log(monkeypatch)
    store = _Store(HistoryForbidden("private"))

    saved = asyncio.run(lane._save_pair(
        store, uid="usr_test", conversation_id=CONVERSATION,
        user_text="질문", answer="답",
    ))

    assert saved is None
    assert records == []


def test_save_pair_success_is_plain_and_silent(monkeypatch):
    records = _capture_log(monkeypatch)
    store = _Store(CONVERSATION)

    saved = asyncio.run(lane._save_pair(
        store, uid="usr_test", conversation_id=CONVERSATION,
        user_text="질문", answer="답",
    ))

    assert saved == CONVERSATION
    assert type(saved) is str
    assert records == []


@pytest.mark.parametrize("branch", ["no_target", "denied"])
def test_lane_save_failure_is_logged_and_marked_with_answer_kept(monkeypatch, branch):
    records = _capture_log(monkeypatch)
    store = _Store(RuntimeError(PRIVATE_BODY_MARKER))
    request = _wire_save_branch(monkeypatch, store, branch=branch)

    outcome = asyncio.run(_run_lane(request))

    assert len(store.calls) == 1
    assert outcome == (outcome[0], CONVERSATION)
    assert outcome[0] and ANSWER_MARKER not in outcome[0]
    assert outcome[0] == store.calls[0]["answer"]
    assert outcome.save_failed is True
    assert outcome.save_notice == lane.SAVE_FAILED_NOTICE
    assert lane.SAVE_FAILED_NOTICE == "이 대화는 기록에 저장되지 못했습니다."
    _assert_one_save_log(records)


def test_lane_save_failure_without_original_conversation_id_still_answers(monkeypatch):
    records = _capture_log(monkeypatch)
    store = _Store(RuntimeError(PRIVATE_BODY_MARKER))
    request = _wire_save_branch(monkeypatch, store, branch="no_target")

    outcome = asyncio.run(_run_lane(request, conversation_id=None))

    assert outcome[0] == store.calls[0]["answer"]
    assert outcome[1] is None
    assert outcome.save_failed is True
    assert outcome.save_notice == lane.SAVE_FAILED_NOTICE
    _assert_one_save_log(records)


def test_lane_history_forbidden_keeps_conversation_not_found(monkeypatch):
    records = _capture_log(monkeypatch)
    store = _Store(HistoryForbidden("private"))
    request = _wire_save_branch(monkeypatch, store, branch="no_target")

    with pytest.raises(lane.ChatPCDriveError) as excinfo:
        asyncio.run(_run_lane(request))

    assert excinfo.value.code == "conversation_not_found"
    assert excinfo.value.status_code == 404
    assert records == []


def test_lane_normal_save_keeps_plain_tuple_shape(monkeypatch):
    records = _capture_log(monkeypatch)
    store = _Store(CONVERSATION)
    request = _wire_save_branch(monkeypatch, store, branch="no_target")

    outcome = asyncio.run(_run_lane(request))

    assert outcome == (store.calls[0]["answer"], CONVERSATION)
    assert outcome.save_failed is False
    assert outcome.save_notice is None
    assert records == []


class _ToolStream:
    def __init__(self):
        self.emitted = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.emitted:
            raise StopAsyncIteration
        self.emitted = True
        return SimpleNamespace(
            tool_call=SimpleNamespace(name="files_list"),
            delta_thought=None,
            delta_content=None,
            done=False,
        )

    async def aclose(self):
        pass


@asynccontextmanager
async def _tier(*args, **kwargs):
    yield


async def _ndjson_frames(monkeypatch, outcome):
    async def open_stream(*args, **kwargs):
        return _ToolStream()

    async def execute(*args, **kwargs):
        return outcome

    monkeypatch.setattr(routes, "_model_first_open_stream", open_stream)
    monkeypatch.setattr(routes, "execute_model_first_tool", execute)
    monkeypatch.setattr(routes, "chat_request_tier_context", _tier)
    routes.reset_wait_reason()
    try:
        frames = []
        async for chunk in routes._model_first_ndjson(
            SimpleNamespace(headers={}),
            timing=routes.OrchestrationTiming(),
            raw={"pc_run_id": RUN, "tier": "free"},
            messages=[],
            skill=None,
            policy=SimpleNamespace(model_id="synthetic"),
            context=None,
            tools=(SimpleNamespace(name="files_list"),),
            uid="owner",
            user_text="PC 파일 목록",
            conversation_id=None,
            store=None,
            grounding_notice={},
            grounded_evidence=[],
            grounding_context=None,
        ):
            frames.append(json.loads(chunk))
        return frames
    finally:
        routes.reset_wait_reason()


def test_ndjson_done_carries_save_notice_and_keeps_answer(monkeypatch):
    outcome = lane.ChatPCLaneOutcome(
        ANSWER_MARKER, CONVERSATION, save_failed=True,
    )
    frames = asyncio.run(_ndjson_frames(monkeypatch, outcome))
    delta = "".join(
        frame.get("text", "") for frame in frames if frame.get("type") == "delta"
    )
    done = next(frame for frame in frames if frame.get("type") == "done")
    assert delta == ANSWER_MARKER
    assert done["save_notice"] == lane.SAVE_FAILED_NOTICE
    assert done["conversation_id"] == CONVERSATION
    assert done["turn_status"] == "complete"


class _Guard:
    def __init__(self):
        self.settled = False

    async def fail(self, *args, **kwargs):
        pass

    async def interrupt(self, *args, **kwargs):
        pass


async def test_json_response_carries_save_notice_and_keeps_answer(monkeypatch):
    outcome = lane.ChatPCLaneOutcome(
        ANSWER_MARKER, CONVERSATION, save_failed=True,
    )

    async def open_stream(*args, **kwargs):
        return _ToolStream()

    async def execute(*args, **kwargs):
        return outcome

    monkeypatch.setattr(routes, "_turn_guard", lambda *args, **kwargs: _Guard())
    monkeypatch.setattr(routes, "_model_first_open_stream", open_stream)
    monkeypatch.setattr(routes, "execute_model_first_tool", execute)
    monkeypatch.setattr(routes, "chat_request_tier_context", _tier)
    routes.reset_wait_reason()
    try:
        response = await routes._model_first_json(
            SimpleNamespace(headers={}),
            timing=routes.OrchestrationTiming(),
            raw={"pc_run_id": RUN, "tier": "free"},
            messages=[],
            skill=None,
            policy=SimpleNamespace(model_id="synthetic"),
            context=None,
            tools=(SimpleNamespace(name="files_list"),),
            uid="owner",
            user_text="PC 파일 목록",
            conversation_id=None,
            store=None,
            grounding_notice={},
            grounded_evidence=[],
            grounding_context=None,
        )
    finally:
        routes.reset_wait_reason()
    payload = json.loads(response.body)
    assert payload["answer"] == ANSWER_MARKER
    assert payload["save_notice"] == lane.SAVE_FAILED_NOTICE
    assert payload["conversation_id"] == CONVERSATION


USER_ID = "usr_" + "4" * 32
SSE_CONVERSATION = "chat_" + "1" * 32


class _Catalog:
    def __init__(self, rows):
        self.rows = list(rows)

    async def list_registered_models(self):
        return list(self.rows)


class _ToolClient:
    def __init__(self, script):
        self.script = list(script)

    async def stream_text_auto(self, messages, **kwargs):
        for item in self.script:
            if isinstance(item, BaseException):
                raise item
            yield item


def _done_event():
    route = B14RouteMetadata(
        route_mode="auto",
        selected_provider="synthetic-route",
        selected_model="synthetic-model",
        selected_upstream_model="synthetic-model",
        selected_route_id="synthetic:route",
        fallback_used=False,
        attempt_count=1,
    )
    return B14StreamEvent(
        model="synthetic-model", delta_content=None, route=route, done=True,
    )


def _sse_settings():
    return Settings.from_values(
        runtime_mode="mock",
        auth_mode="google",
        public_base_url="https://chat.example.test",
        google_client_id="local-client.apps.googleusercontent.com",
        google_client_secret="local-test-client-value",
        session_secret="local-test-session-material-0000000000",
        session_max_age_seconds=3600,
    )


class _SseStore:
    async def get_pc_run_scope_notice(self, *, user_id, run_id):
        return None


def test_sse_tool_done_carries_save_notice_and_keeps_answer(monkeypatch):
    settings = _sse_settings()
    model_id = free_primary_model_id()
    client = _ToolClient([
        SimpleNamespace(tool_call=SimpleNamespace(
            id="call_1", name="files_list", arguments={"path": "보고서"},
        )),
        _done_event(),
    ])
    app = create_app(settings, history_store=_SseStore())
    app.state.b14_client = client
    app.state.usage_gate_enforced = False
    app.state.b14_catalog_source = _Catalog([{
        "model_id": model_id,
        "capabilities": ["tools"],
        "b14_enabled": True,
        "owner_excluded": False,
    }])

    async def _available(request, *, uid):
        return True

    async def _lane(request, **kwargs):
        return lane.ChatPCLaneOutcome(
            ANSWER_MARKER, SSE_CONVERSATION, save_failed=True,
        )

    monkeypatch.setattr(lane, "chat_pc_tools_available", _available)
    monkeypatch.setattr(lane, "execute_chat_pc_drive_lane", _lane)

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://chat.example.test",
        ) as http:
            http.cookies.set(
                SESSION_COOKIE,
                create_session_token(
                    settings, USER_ID, canonical_session_id="session_test_a",
                ),
                domain="chat.example.test",
                path="/",
            )
            return await http.post(
                "/api/chat/stream",
                json={"messages": [{"role": "user", "content": "PC 파일 목록"}]},
            )

    response = asyncio.run(scenario())
    assert response.status_code == 200, response.text
    assert '"delta":"' + ANSWER_MARKER + '"' in response.text
    assert '"save_notice":"' + lane.SAVE_FAILED_NOTICE + '"' in response.text
    assert SSE_CONVERSATION in response.text


def test_public_projection_keeps_save_notice_without_changing_answer():
    from app.public_chat import public_chat_result
    public = public_chat_result({
        "answer": ANSWER_MARKER, "save_notice": lane.SAVE_FAILED_NOTICE,
    })
    assert public == {
        "answer": ANSWER_MARKER, "save_notice": lane.SAVE_FAILED_NOTICE,
    }
