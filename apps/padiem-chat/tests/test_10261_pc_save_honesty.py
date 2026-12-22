"""#10261 PC save/browser honesty and PC-step grade propagation.

Synthetic identifiers only; no provider call, PC, or queue service is reached.
The real bridge request builder and the real lane verdict code run against a
recording transport and an in-memory history double.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app import chat_pc_drive as lane
from app import orchestration_routes as routes
from app.b14_client import ChatStreamEvent, ChatToolCall
from app.chat_attachment_pc_save import (
    ATTACHMENT_SAVE_ANSWER_FAILED, attachment_pc_save_request, _pick_attachment_path,
)
from app.orchestration_bridge import (
    B62EngineOrchestrationBridge, B62OrchestrationError, OrchestrationSnapshot,
)
from padiem_ai_core.conversation_bounds import ConversationTurnOptions

OWNER = "usr_" + "a" * 32
SUBJECT = "sub_" + "a" * 32
WORKSPACE = "ws_" + "a" * 32
DEVICE = "dev_" + "a" * 32
CONVERSATION = "chat_" + "b" * 32
WRITE_PLAN = lane.build_chat_pc_files_write_agent_plan()
BROWSER_PLAN = lane.build_chat_pc_browser_agent_plan()
READ_PLAN = lane.build_chat_pc_files_agent_plan()


class _History:
    def __init__(self, *, open_state=None, done=True, run_status="running"):
        self.open_state = open_state or {
            "pending_dispatch_id": None, "failed_dispatch_id": None,
        }
        self.done = done
        self.run_status = run_status
        self.messages: list[dict] = []
        self.status_updates: list[tuple[str, str]] = []
        self.runs: list[dict] = []

    async def record_chat_pc_drive_run(self, **fields):
        self.runs.append(fields)
        return CONVERSATION

    async def get_claw_run(self, user_id, run_id):
        return {
            "run_id": run_id, "conversation_id": CONVERSATION,
            "result_summary": "ok", "action": "pc_files_query",
            "status": self.run_status,
        }

    async def append_local_task_result(self, **fields):
        self.messages.append({"kind": "result", **fields})
        return True

    async def append_step_result_message(self, **fields):
        self.messages.append({"kind": "step", **fields})
        return True

    async def seal_run_terminal(self, **fields):
        self.messages.append({"kind": "seal", **fields})
        return True

    async def update_claw_run_status(self, user_id, run_id, status):
        self.status_updates.append((run_id, status))
        self.run_status = status
        return True

    async def get_oracle_mesh_run_open_state(self, *, user_id, run_id):
        return dict(self.open_state)

    async def get_oracle_mesh_run_correlation(self, *, user_id, run_id):
        return {"dispatch_id": "dsp_" + "1" * 32} if self.done else None


class _Bridge(B62EngineOrchestrationBridge):
    def __init__(self, *, result=None, error=None):
        super().__init__(client=object(), store=object())
        self.ready = True
        self.result = result
        self.error = error
        self.fields: dict | None = None
        self.engine_request: dict | None = None

    async def start(self, **fields):
        self.fields = fields
        self.engine_request = B62EngineOrchestrationBridge.build_engine_request(
            user_id=fields["user_id"],
            messages=fields["messages"],
            skill=fields["skill"],
            model_id=fields["model_id"],
            conversation_id=fields["conversation_id"],
            additional_system_context=fields.get("additional_system_context"),
            subject_id=fields.get("subject_id"),
            agent_plan=fields.get("agent_plan"),
            tool_arguments=fields.get("tool_arguments"),
            session_id=fields.get("session_id"),
            conversation_options=fields.get("conversation_options"),
        )
        if self.error is not None:
            raise self.error
        return self.result or SimpleNamespace(
            answer="PC에 저장했어요.", orchestration={},
        )


def _request(bridge, *, grade: str | None = None):
    state = SimpleNamespace()
    if grade is not None:
        state.conversation_model_plan = SimpleNamespace(
            wire=ConversationTurnOptions(grade, grade == "admin", 4, "default", None),
        )
    return SimpleNamespace(
        state=state,
        app=SimpleNamespace(state=SimpleNamespace(
            orchestration_bridge=bridge, pc_delegation_store=None,
        )),
    )


def _run_lane(monkeypatch, *, plan, bridge, history, grade=None, tool="files_write"):
    monkeypatch.setattr(lane, "auth_ready", lambda request: True)
    monkeypatch.setattr(lane, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(lane, "_resolve_chat_owner", lambda request, uid: _owner())
    request = _request(bridge, grade=grade)
    return asyncio.run(lane._execute_chat_pc_files_lane(
        request, store=history, uid=OWNER, subject_id=SUBJECT,
        workspace_id=WORKSPACE, user_text="PC에 메모.txt 저장해줘",
        skill=SimpleNamespace(id="auto"), model_id="example-a/alpha",
        conversation_id=CONVERSATION, device_id=DEVICE,
        additional_system_context="", agent_plan=plan,
        result_wait_seconds=30.0,
    ))


async def _owner():
    return SimpleNamespace(session_id="sess"), SUBJECT, WORKSPACE


@pytest.mark.parametrize("tool,plan,required", [
    ("files_write", WRITE_PLAN, "write"),
    ("browser", BROWSER_PLAN, "browser"),
    ("files", READ_PLAN, None),
])
def test_required_action_is_derived_from_the_closed_plan(tool, plan, required):
    assert lane._pc_required_action(plan) == required


def test_no_dispatch_nor_failed_dispatch_never_keeps_a_success_claim(monkeypatch):
    for history in (
        _History(open_state={"failed_dispatch_id": None, "pending_dispatch_id": None}, done=False),
        _History(open_state={"failed_dispatch_id": "dsp_" + "2" * 32, "pending_dispatch_id": None}, done=True),
        _History(open_state={"failed_dispatch_id": None, "pending_dispatch_id": "dsp_" + "3" * 32}, done=True),
    ):
        bridge = _Bridge(result=SimpleNamespace(answer="저장하도록 요청을 처리했습니다", orchestration={}))
        outcome = _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history)
        answer, saved = outcome
        assert saved == CONVERSATION
        assert outcome.failed is True and outcome.error_code == lane.PC_WORK_FAILED_CODE
        assert "했습니다" not in answer and "요청 범위와 허용 권한" not in answer
        assert history.status_updates and history.status_updates[-1][1] == "failed"


def test_engine_work_failure_is_a_saved_failure_not_a_model_claim(monkeypatch):
    history = _History()
    bridge = _Bridge(error=B62OrchestrationError(
        lane.PC_WORK_FAILED_CODE, "PC work was not verified.", status_code=400,
    ))
    outcome = _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history)
    assert outcome.failed is True
    assert outcome[0] == lane.PC_WORK_FAILED_TEXTS["write"]
    assert "했습니다" not in outcome[0]
    assert history.status_updates[-1][1] == "failed"


def test_server_failure_answer_with_a_done_dispatch_still_fails(monkeypatch):
    history = _History(open_state={"failed_dispatch_id": None, "pending_dispatch_id": None}, done=True)
    bridge = _Bridge(result=SimpleNamespace(
        answer="브라우저 작업의 실제 결과를 확인하지 못했습니다. 다시 확인할까요?",
        orchestration={},
    ))
    outcome = _run_lane(monkeypatch, plan=BROWSER_PLAN, bridge=bridge, history=history, tool="browser")
    assert outcome.failed is True
    assert outcome[0] == lane.PC_WORK_FAILED_TEXTS["browser"]
    assert "했습니다" not in outcome[0]
    assert history.status_updates[-1][1] == "failed"


def test_verified_dispatch_keeps_the_server_answer(monkeypatch):
    history = _History(open_state={"failed_dispatch_id": None, "pending_dispatch_id": None}, done=True)
    bridge = _Bridge(result=SimpleNamespace(
        answer="저장한 파일: C:/Docs/notes.txt (5바이트, 다시 읽어 확인했어요).",
        orchestration={},
    ))
    outcome = _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history)
    assert outcome.failed is False
    assert "notes.txt" in outcome[0] and "5바이트" in outcome[0]
    assert all(status != "failed" for _run, status in history.status_updates)


@pytest.mark.parametrize("grade", ["free", "plus", "pro", "max", "admin"])
def test_pc_step_request_carries_the_server_verified_product_tier(monkeypatch, grade):
    history = _History(open_state={"failed_dispatch_id": None, "pending_dispatch_id": None}, done=True)
    bridge = _Bridge(result=SimpleNamespace(answer="ok", orchestration={}))
    _run_lane(monkeypatch, plan=WRITE_PLAN, bridge=bridge, history=history, grade=grade)
    assert bridge.engine_request is not None
    policy = bridge.engine_request["agent"]["model_policy"]
    assert policy["product_tier"] == grade
    assert policy["conversation_options"]["grade"] == grade


def test_retry_keeps_the_same_verified_grade(monkeypatch):
    history = _History(open_state={"failed_dispatch_id": None, "pending_dispatch_id": None}, done=True)
    bridge = _Bridge(result=SimpleNamespace(answer="ok", orchestration={}))
    request = _request(bridge, grade="max")
    monkeypatch.setattr(lane, "auth_ready", lambda request: True)
    monkeypatch.setattr(lane, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(lane, "_resolve_chat_owner", lambda request, uid: _owner())
    for _ in range(2):
        asyncio.run(lane._execute_chat_pc_files_lane(
            request, store=history, uid=OWNER, subject_id=SUBJECT,
            workspace_id=WORKSPACE, user_text="PC에 메모.txt 저장해줘",
            skill=SimpleNamespace(id="auto"), model_id="example-a/alpha",
            conversation_id=CONVERSATION, device_id=DEVICE,
            additional_system_context="", agent_plan=WRITE_PLAN,
            result_wait_seconds=30.0,
        ))
    assert bridge.engine_request["agent"]["model_policy"]["product_tier"] == "max"


def test_approval_resume_keeps_the_stored_product_tier():
    options = ConversationTurnOptions("pro", False, 4, "default", None)
    built = B62EngineOrchestrationBridge.build_engine_request(
        user_id=OWNER, messages=({"role": "user", "content": "PC에 저장해줘"},),
        skill=SimpleNamespace(id="auto"), model_id="example-a/alpha",
        conversation_id=CONVERSATION, agent_plan=WRITE_PLAN,
        conversation_options=options,
    )
    assert built["agent"]["model_policy"]["product_tier"] == "pro"

    class Client:
        def __init__(self):
            self.resume_request = None

        async def resume_orchestration(self, request):
            self.resume_request = request
            return {
                "events": [{
                    "event_id": "evt_1", "run_id": "run_1", "trace_id": "tr_1",
                    "app_id": "padiem-chat", "kind": "run_completed",
                    "sequence": 1, "message": "done", "metadata": {},
                }],
                "execution": {"answer": "ok", "route": {}, "metadata": {
                    "trace_id": "tr_1", "app_id": "padiem-chat",
                    "agent_id": "auto", "status": "completed",
                }},
                "approval_pause": None,
                "continuation_ref": None,
            }

    class Store:
        async def load_active(self, *, user_id, continuation_ref):
            return OrchestrationSnapshot(
                continuation_ref=continuation_ref, user_id=user_id,
                pause_id="pause_1", engine_request=built, user_text="PC에 저장해줘",
                conversation_id=CONVERSATION,
                expires_at="2099-01-01T00:00:00+00:00", state="active",
            )

        async def record_decision(self, **fields):
            return None

        async def set_state(self, **fields):
            return None

    client = Client()
    bridge = B62EngineOrchestrationBridge(client=client, store=Store())
    asyncio.run(bridge.resume(
        user_id=OWNER, continuation_ref="cont_12345678", pause_id="pause_1",
        outcome="approved",
    ))
    assert client.resume_request["agent"]["model_policy"]["product_tier"] == "pro"


def test_attachment_save_detection_and_path_choice_are_owner_named_not_model_named():
    assert attachment_pc_save_request("첨부한 파일을 PC에 저장해줘", {}) is True
    assert attachment_pc_save_request("첨부 내용을 요약해줘", {}) is False
    assert attachment_pc_save_request("첨부 파일을 표로 작성해줘", {}) is False
    roots = [
        {"label": "문서", "path": "D:/문서"},
        {"label": "바탕화면", "path": "C:/Users/owner/Desktop"},
    ]
    assert _pick_attachment_path(roots, "PC 바탕화면에 저장해줘", "report.pdf") == "바탕화면/report.pdf"
    assert _pick_attachment_path(roots, "'문서/월간.txt'에 저장해줘", "report.pdf") == "문서/월간.txt"
    assert _pick_attachment_path([{"label": "문서", "path": "D:/문서"}], "PC에 저장해줘", "report.pdf") == "report.pdf"


def _attachment_save_setup(monkeypatch, history, *, account_ok=True):
    import base64
    import hashlib
    import app.chat_attachment_pc_save as save_mod
    import app.mcp_pc_attachment as mcp_att

    data = b"hello"
    sha = hashlib.sha256(data).hexdigest()
    calls = []

    async def owner(request, uid):
        return SimpleNamespace(session_id="sess"), SUBJECT, WORKSPACE

    async def context(request, **kwargs):
        return {
            "subject_id": SUBJECT, "workspace_id": WORKSPACE,
            "pc_tools": {"device_id": DEVICE, "allowed_scopes": ["files_write"]},
        }

    async def roots(request, **kwargs):
        return [{"label": "문서", "path": "D:/문서"}], {"node_ref": "node//alpha"}

    async def target(request, **kwargs):
        return {
            "root": "D:/문서", "relative": "report.txt",
            "target_path": "D:/문서/report.txt",
            "target": {"node_ref": "node//alpha"},
        }, None

    async def dispatch(request, **kwargs):
        calls.append(kwargs)
        return {
            "dispatch_id": "dsp_" + "1" * 32, "device_id": DEVICE,
            "expires_at": "2099-01-01T00:00:00Z",
        }, None

    async def dispatch_output(request, *, uid, private_row):
        account = {
            "ok": account_ok, "op": "write", "target": "D:/문서/report.txt",
            "bytes": len(data),
            "verification": {
                "status": "observed", "target_sha256": sha,
                "target_bytes": len(data),
            } if account_ok else {"status": "unavailable"},
        }
        raw = json.dumps(account, ensure_ascii=False).encode("utf-8")
        line = "PADIEM_PC_ACCOUNT=" + base64.b64encode(raw).decode("ascii")
        return line, {"conversation_id": CONVERSATION}

    async def load_attachment(request, uid, attachment):
        return {
            "name": "report.txt", "media_type": "text/plain", "body": data,
            "size": len(data), "sha256": sha, "attachment_id": "file_" + "a" * 32,
        }

    history.get_pc_output_dispatch_for_owner = lambda **kwargs: _done_row()
    monkeypatch.setattr(save_mod, "_resolve_chat_owner", owner)
    monkeypatch.setattr(save_mod, "resolve_chat_pc_stream_context", context)
    monkeypatch.setattr(save_mod, "_resolve_roots", roots)
    monkeypatch.setattr(save_mod, "_load_save_attachment", load_attachment)
    monkeypatch.setattr(mcp_att, "_resolve_target", target)
    monkeypatch.setattr(mcp_att, "_dispatch", dispatch)
    monkeypatch.setattr(mcp_att, "_dispatch_output", dispatch_output)
    return save_mod, calls


async def _done_row():
    return {
        "dispatch_id": "dsp_" + "1" * 32, "state": "done",
        "run_id": "run", "device_id": DEVICE, "kind": "command",
    }


def test_attachment_save_lane_writes_chunks_and_answers_re_read_path_size(monkeypatch):
    history = _History()
    save_mod, calls = _attachment_save_setup(monkeypatch, history)
    payload = asyncio.run(save_mod.run_chat_attachment_pc_save(
        SimpleNamespace(), store=history, uid=OWNER, raw={},
        user_text="첨부한 파일을 PC 문서에 저장해줘", attachments=[object()],
        conversation_id=CONVERSATION,
    ))
    assert payload["turn_status"] == "complete"
    assert "D:/문서/report.txt" in payload["answer"]
    assert "5바이트" in payload["answer"]
    assert "했습니다" not in payload["answer"]
    assert len(calls) == 2
    assert calls[1]["job_operation"]["mode"] == "attachment"
    assert history.status_updates[-1][1] == "completed"


def test_attachment_save_failure_is_a_plain_failure_with_no_success_claim(monkeypatch):
    history = _History()
    save_mod, _calls = _attachment_save_setup(monkeypatch, history, account_ok=False)
    payload = asyncio.run(save_mod.run_chat_attachment_pc_save(
        SimpleNamespace(), store=history, uid=OWNER, raw={},
        user_text="첨부한 파일을 PC 문서에 저장해줘", attachments=[object()],
        conversation_id=CONVERSATION,
    ))
    assert payload["turn_status"] == "failed"
    assert payload["answer"] == ATTACHMENT_SAVE_ANSWER_FAILED
    assert "했습니다" not in payload["answer"]
    assert history.status_updates[-1][1] == "failed"


class _B14:
    def __init__(self, events):
        self._events = list(events)

    def stream_text_auto(self, messages, *, skill=None, additional_system_context=None, tools=(), tool_choice=None):
        events = list(self._events)

        class _Stream:
            def __aiter__(self):
                return self

            async def __anext__(self):
                if not events:
                    raise StopAsyncIteration
                return events.pop(0)

            async def aclose(self):
                return None

        return _Stream()


def test_model_first_ndjson_failure_card_and_done_status_agree(monkeypatch):
    import app.pc_work_context as pc_context_module

    async def _context(request, *, uid, requested_device_id=None, user_text=None):
        return {
            "pc_tools": {"device_id": DEVICE, "allowed_scopes": ["files_write"]},
            "subject_id": SUBJECT, "workspace_id": WORKSPACE,
        }

    async def _supported(request, model_id):
        return True

    async def _no_pc_text(request, *, owner_id):
        return None

    async def _failed_lane(request, **kwargs):
        return lane.ChatPCLaneOutcome(
            lane.PC_WORK_FAILED_TEXTS["write"], "chat_saved",
            failed=True, error_code=lane.PC_WORK_FAILED_CODE,
        )

    monkeypatch.setattr(routes, "_bridge", lambda request: SimpleNamespace(ready=True))
    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(routes, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(lane, "resolve_chat_pc_stream_context", _context)
    monkeypatch.setattr(lane, "chat_pc_route_declares_tools", _supported)
    monkeypatch.setattr(lane, "execute_chat_pc_drive_lane", _failed_lane)
    monkeypatch.setattr(pc_context_module, "build_pc_work_context_text", _no_pc_text)

    from starlette.requests import Request
    req = Request({
        "type": "http", "method": "POST", "path": "/api/orchestration",
        "headers": [
            (b"content-type", b"application/json"),
            (b"accept", b"application/x-ndjson"),
        ],
    })
    req.scope["app"] = SimpleNamespace(state=SimpleNamespace(
        orchestration_bridge=SimpleNamespace(ready=True),
        orchestration_stream_enabled=True,
        model_first_enabled=True,
        history_store=SimpleNamespace(),
        usage_gate_enforced=False,
        usage_gate=None,
        b14_client=_B14([ChatStreamEvent(
            tool_call=ChatToolCall(id="tc1", name="files_write", arguments={}),
        )]),
        auto_grounding=None,
        settings=SimpleNamespace(runtime_mode="mock"),
    ))
    req._body = json.dumps({
        "messages": [{"role": "user", "content": "PC에 메모.txt 저장해줘"}],
        "tier": "plus", "device_id": DEVICE, "stream": 1,
    }).encode("utf-8")

    async def _call():
        res = await routes.api_orchestration(req)
        body = b""
        async for chunk in res.body_iterator:
            body += chunk.encode() if isinstance(chunk, str) else chunk
        return [json.loads(line) for line in body.splitlines() if line.strip()]

    frames = asyncio.run(_call())
    kinds = [f.get("kind") for f in frames if f.get("type") == "progress"]
    assert kinds == ["tool_started", "tool_failed"]
    delta = "".join(f["text"] for f in frames if f.get("type") == "delta")
    done = [f for f in frames if f.get("type") == "done"][-1]
    assert delta == lane.PC_WORK_FAILED_TEXTS["write"]
    assert done["turn_status"] == "failed"
    assert done["error_code"] == lane.PC_WORK_FAILED_CODE
    assert "했습니다" not in delta
