"""PC 작업 실패·완료 상태 프레임 계약 (2026-12-09 CTO 승인).

윈도우 만료 사유에 따라 서버가 보내는 프레임 순서와 done 필드를 고정한다.
- dispatch 없음: tool_failed + 느린 답변 준비 문구 (PC 확인 문구 금지)
- dispatch 등록 후 대기: pc_pending 유지 + 기존 계속 진행 문구
- dispatch 등록 후 PC 무응답 확정: 기존 PC 문구 + tool_failed
- 성공: tool_completed + turn_status complete

레인 문구 분기는 test_7841_pc_dispatch_no_result.py의 스토어 흉내를 재사용하되,
여기서는 dispatch_state의 failed/none 구분까지 검증한다.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app import orchestration_routes as routes
from app import pc_dispatch_wait_window as window
from app.chat_pc_drive import CHAT_PC_QUERY_AGENT_ID, _execute_chat_pc_files_lane
from app.orchestration_bridge import B62EngineOrchestrationBridge

RUN = "chat_pcq_" + "a" * 32
CONVERSATION = "chat_" + "b" * 32
DEVICE_ID = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
PLAN = {
    "agent_id": CHAT_PC_QUERY_AGENT_ID,
    "steps": [{"step_id": "query", "tool_id": "claw.pc.query_drives"}],
}
CODE = window.PC_DISPATCH_NO_RESULT_CODE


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


async def _frames(monkeypatch, execute) -> list[dict]:
    async def open_stream(*args, **kwargs):
        return _ToolStream()

    monkeypatch.setattr(routes, "_model_first_open_stream", open_stream)
    monkeypatch.setattr(routes, "execute_model_first_tool", execute)
    monkeypatch.setattr(routes, "chat_request_tier_context", _tier)
    window.reset_wait_reason()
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
            user_text="드라이브 목록",
            conversation_id=None,
            store=None,
            grounding_notice={},
            grounded_evidence=[],
            grounding_context=None,
        ):
            frames.append(json.loads(chunk))
        return frames
    finally:
        window.reset_wait_reason()


def _progress_kinds(frames) -> list[str]:
    return [
        frame["kind"] for frame in frames
        if frame.get("type") == "progress" and "kind" in frame
    ]


def _done(frames) -> dict:
    done = [frame for frame in frames if frame.get("type") == "done"]
    assert len(done) == 1, frames
    return done[0]


def _delta_text(frames) -> str:
    return "".join(
        frame.get("text", "") for frame in frames if frame.get("type") == "delta"
    )


@pytest.mark.asyncio
async def test_no_dispatch_window_expiry_fails_tool_with_slow_copy(monkeypatch):
    async def execute(*args, **kwargs):
        window.note_wait_reason(CODE)
        # PR1.1 (나): the lane verdict the real drive lane records before the
        # notice copy is chosen; the card label pins from the same verdict.
        window.note_dispatch_state("none")
        return window.PC_PRE_DISPATCH_WAIT_TEXT, CONVERSATION

    frames = await _frames(monkeypatch, execute)

    assert _progress_kinds(frames) == ["tool_started", "tool_failed"]
    started_frame = next(f for f in frames if f.get("kind") == "tool_started")
    assert started_frame["label"] == "PC 작업을 준비하는 중이에요"
    failed_frame = next(f for f in frames if f.get("kind") == "tool_failed")
    # PR1.1 (나): no dispatch visible at the check reads as result
    # unconfirmed, matching the body; a late dispatch may still exist.
    assert failed_frame["label"] == "PC 작업 결과를 확인하지 못했어요"
    assert _delta_text(frames) == window.PC_PRE_DISPATCH_WAIT_TEXT
    assert "PC가 응답하지 않습니다" not in _delta_text(frames)
    assert "PC가 켜져 있고" not in _delta_text(frames)
    done = _done(frames)
    assert done["turn_status"] == "failed"
    assert done["error_code"] == CODE
    assert "pc_pending" not in done
    # Frame order: tool_failed progress, then the notice delta, then done.
    types = [frame.get("type") for frame in frames]
    assert types.index("progress") < types.index("delta") < types.index("done")


@pytest.mark.asyncio
async def test_registered_dispatch_failure_uses_pc_copy_as_failed(monkeypatch):
    async def execute(*args, **kwargs):
        window.note_wait_reason(CODE)
        window.note_dispatch_state("failed")
        return window.PC_DISPATCH_NO_RESULT_TEXT, CONVERSATION

    frames = await _frames(monkeypatch, execute)

    assert _progress_kinds(frames) == ["tool_started", "tool_failed"]
    started_frame = next(f for f in frames if f.get("kind") == "tool_started")
    assert started_frame["label"] == "PC 작업을 준비하는 중이에요"
    failed_frame = next(f for f in frames if f.get("kind") == "tool_failed")
    assert failed_frame["label"] == "PC 작업을 하지 못했어요"
    assert _delta_text(frames) == window.PC_DISPATCH_NO_RESULT_TEXT
    done = _done(frames)
    assert done["turn_status"] == "failed"
    assert done["error_code"] == CODE
    assert "pc_pending" not in done


@pytest.mark.asyncio
async def test_pending_dispatch_keeps_pc_pending_and_waiting_copy(monkeypatch):
    async def execute(*args, **kwargs):
        window.note_wait_reason(CODE)
        window.note_result_still_pending(RUN)
        return window.PC_RESULT_WAITING_TEXT, CONVERSATION

    frames = await _frames(monkeypatch, execute)

    assert _delta_text(frames) == window.PC_RESULT_WAITING_TEXT
    done = _done(frames)
    assert done["pc_pending"] is True
    assert done["run_id"] == RUN
    assert done["conversation_id"] == CONVERSATION
    assert done["turn_status"] == "in_progress"
    assert "error_code" not in done
    assert "tool_failed" not in _progress_kinds(frames)


@pytest.mark.asyncio
async def test_successful_tool_completes_with_complete_status(monkeypatch):
    async def execute(*args, **kwargs):
        return "정상 PC 결과", CONVERSATION

    frames = await _frames(monkeypatch, execute)

    assert _progress_kinds(frames) == ["tool_started", "tool_completed", "answer_started"]
    labels = {f["kind"]: f["label"] for f in frames if f.get("type") == "progress"}
    assert labels["tool_started"] == "PC 작업을 준비하는 중이에요"
    assert labels["tool_completed"] == "PC 작업을 마쳤어요"
    assert _delta_text(frames) == "정상 PC 결과"
    done = _done(frames)
    assert done["turn_status"] == "complete"
    assert "error_code" not in done
    assert "pc_pending" not in done


def test_model_first_payload_carries_turn_status_fields():
    failed = routes._model_first_payload(
        "실패 문구", CONVERSATION, {}, [],
        turn_status="failed", error_code=CODE,
    )
    assert failed["turn_status"] == "failed"
    assert failed["error_code"] == CODE

    pending = routes._model_first_payload(
        window.PC_RESULT_WAITING_TEXT, CONVERSATION, {}, [],
        turn_status="in_progress", pc_pending=True, run_id=RUN,
    )
    assert pending["turn_status"] == "in_progress"
    assert pending["pc_pending"] is True
    assert pending["run_id"] == RUN

    done = routes._model_first_payload("ok", CONVERSATION, {}, [])
    assert done["turn_status"] == "complete"
    assert "error_code" not in done and "pc_pending" not in done


class _Store:
    def __init__(self, *, pending_dispatch=False, failed_dispatch=False):
        self.records = []
        self.pending_dispatch = pending_dispatch
        self.failed_dispatch = failed_dispatch
        self.status = "pending"
        self.summary = None

    async def record_chat_pc_drive_run(self, **kwargs):
        return "chat_conv"

    async def get_claw_run(self, uid, run_id):
        return {
            "run_id": run_id, "conversation_id": "chat_conv",
            "status": self.status, "result_summary": self.summary,
        }

    async def get_oracle_mesh_run_open_state(self, *, user_id, run_id):
        return {
            "pending_dispatch_id": "dsp_synthetic" if self.pending_dispatch else None,
            "failed_dispatch_id": "dsp_failed" if self.failed_dispatch else None,
        }

    async def get_oracle_mesh_run_correlation(self, *, user_id, run_id):
        return None

    async def append_local_task_result(self, **kwargs):
        if self.status == "completed" or (
            self.summary is not None and self.summary != kwargs["summary"]
        ):
            return False
        self.status = kwargs["status"]
        self.summary = kwargs["summary"]
        self.records.append(kwargs)
        return True

    async def append_exchange(self, *args, **kwargs):
        return "chat_conv"


class _NoResultBridge(B62EngineOrchestrationBridge):
    def __init__(self):
        super().__init__(client=object(), store=object())

    async def start(self, **kwargs):
        await asyncio.sleep(30)


@pytest.fixture(autouse=True)
def _no_delegation(monkeypatch):
    import app.pc_delegation_routes as delegation

    async def _none(request, uid):
        return None

    monkeypatch.setattr(delegation, "load_pc_delegation", _none)
    window.reset_wait_reason()


def _request(bridge):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(orchestration_bridge=bridge))
    )


async def _lane_text(store, db=None):
    request = _request(_NoResultBridge())
    request.app.state.account_data_db = db
    result = await _execute_chat_pc_files_lane(
        request, store=store,
        uid="usr_" + "1" * 32, subject_id="sub_1", workspace_id="ws_1",
        user_text="내 PC D드라이브 목록 보여줘",
        skill=SimpleNamespace(id="auto"), model_id="test/model",
        conversation_id=None, device_id=DEVICE_ID, agent_plan=PLAN,
        result_wait_seconds=0.02,
    )
    return result


@pytest.mark.asyncio
async def test_pc_no_response_counts_only_failed_dispatch():
    from _support.account_isolation_sweep import ThreadSafeSqliteD1, apply_all_migrations
    from app.feature_usage import kst_day

    db = ThreadSafeSqliteD1()
    apply_all_migrations(db)
    for store in (_Store(), _Store(pending_dispatch=True), _Store(failed_dispatch=True)):
        await asyncio.wait_for(_lane_text(store, db), timeout=5)
        rows = db.conn.execute("SELECT day, feature, count FROM feature_usage_daily")
        expected = [(kst_day(), "pc_no_response", 1)] if store.failed_dispatch else []
        assert [tuple(row) for row in rows] == expected


@pytest.mark.asyncio
async def test_pc_no_response_notice_survives_counter_failure(caplog):
    from _support.account_isolation_sweep import ThreadSafeSqliteD1

    # No migrations: the counter write must fail without interrupting the lane.
    store = _Store(failed_dispatch=True)
    text, _ = await asyncio.wait_for(_lane_text(store, ThreadSafeSqliteD1()), timeout=5)
    assert text == window.PC_DISPATCH_NO_RESULT_TEXT
    assert len(store.records) == 1
    assert "feature usage record failed feature=pc_no_response" in caplog.messages


@pytest.mark.asyncio
async def test_lane_without_dispatch_answers_slow_copy_not_pc_copy():
    store = _Store()
    text, _saved = await _lane_text(store)
    assert text == window.PC_PRE_DISPATCH_WAIT_TEXT
    assert window.PC_DISPATCH_NO_RESULT_TEXT not in text
    assert window.last_dispatch_state() == "none"
    assert len(store.records) == 1
    assert store.records[0]["content"] == window.PC_PRE_DISPATCH_WAIT_TEXT
    assert store.records[0]["status"] == "failed"
    assert store.records[0]["summary"] == window.PC_RESULT_WINDOW_EXPIRED


@pytest.mark.asyncio
async def test_lane_failed_dispatch_answers_pc_copy():
    store = _Store(failed_dispatch=True)
    text, _saved = await _lane_text(store)
    assert text == window.PC_DISPATCH_NO_RESULT_TEXT
    assert window.last_dispatch_state() == "failed"
    assert len(store.records) == 1
    assert store.records[0]["status"] == "failed"
    assert store.records[0]["summary"] == window.PC_RESULT_WINDOW_EXPIRED


@pytest.mark.asyncio
async def test_lane_pending_dispatch_stays_pending():
    store = _Store(pending_dispatch=True)
    text, _saved = await _lane_text(store)
    assert text == window.PC_RESULT_WAITING_TEXT
    assert window.result_still_pending() is True
    assert store.records == []
