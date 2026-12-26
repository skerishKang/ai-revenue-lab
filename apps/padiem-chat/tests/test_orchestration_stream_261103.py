"""채팅 진행 표시의 종류·순서와 공개 필드만 내보내는지 확인한다."""
from __future__ import annotations

import json

from app.orchestration_stream import (
    PC_PROGRESS_STAGES,
    PROGRESS_EVENT_KINDS,
    PROGRESS_KINDS,
    ProgressFrameBuilder,
)


def test_progress_projection_is_allowlisted_and_drops_private_engine_fields():
    builder = ProgressFrameBuilder()
    results = [
        builder.frame("run_started"), builder.frame("context_prepared"),
        builder.frame("plan_created"), builder.frame("tool_started", tool_name="web_search"),
        builder.frame("tool_completed", tool_name="claw.pc.read_file"),
        builder.frame("tool_failed", tool_name="unknown-tool-name"),
        builder.frame("pc_progress", stage="executing", elapsed_ms=1200),
        builder.frame("heartbeat", elapsed_ms=5000),
    ]
    frames = [frame for frame in results if frame is not None]
    assert len(frames) == len(results)
    assert builder.frame("memory_read") is None
    assert builder.frame("pc_progress", stage="untrusted-stage") is None
    assert builder.frame("tool_completed", label="raw prompt") is None
    assert builder.frame("tool_started", stage="executing") is None
    assert PROGRESS_EVENT_KINDS == {
        "run_started", "context_prepared", "plan_created", "tool_started", "tool_completed", "tool_failed",
        "retry_started", "retry_completed", "answer_started",
    }
    assert PROGRESS_KINDS == PROGRESS_EVENT_KINDS | {"pc_progress", "heartbeat"}
    assert PC_PROGRESS_STAGES == {"accepted", "picked_up", "executing", "result"}
    assert [frame["kind"] for frame in frames] == [
        "run_started", "context_prepared", "plan_created", "tool_started", "tool_completed",
        "tool_failed", "pc_progress", "heartbeat",
    ]
    assert frames[0] == {
        "type": "progress", "kind": "run_started", "sequence": 1, "label": "질문을 확인하는 중이에요",
    }
    assert frames[3]["label"] == "웹 검색을 하는 중이에요"
    assert frames[4]["label"] == "PC 작업을 마쳤어요"
    assert frames[5]["label"] == "도구 작업을 하지 못했어요"
    assert frames[6] == {
        "type": "progress", "kind": "pc_progress", "sequence": 7, "label": "PC 작업을 하는 중이에요",
        "stage": "executing", "elapsed_ms": 1200,
    }
    assert all(set(frame) <= {"type", "kind", "stage", "sequence", "elapsed_ms", "label"} for frame in frames)
    serialized = json.dumps(frames, ensure_ascii=False)
    assert "unknown-tool-name" not in serialized
    assert "claw.pc.read_file" not in serialized
    assert "web_search" not in serialized
