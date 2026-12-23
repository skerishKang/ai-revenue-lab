"""저장 구간(save_ms)이 실제로 재어지는지 본다.

구간 시계는 표식 이름 두 개 사이를 잰다. 요청 길이 남기는 이름이 시계가 기다리는 이름과
다르면 그 구간은 언제나 -1(재지 못함)로 남고, 느린 저장이 이름 없는 시간이 된다.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.orchestration_timing import STAGES, OrchestrationTiming

pytestmark = pytest.mark.no_model

APP = Path(__file__).resolve().parents[1] / "app"
LANES = ("orchestration_routes.py", "orchestration_stream.py")


def _marks(name: str) -> set[str]:
    tree = ast.parse((APP / name).read_text(encoding="utf-8"))
    return {
        call.args[0].value
        for call in ast.walk(tree)
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
        and call.func.attr == "mark" and call.args and isinstance(call.args[0], ast.Constant)
    }


def test_every_mark_the_answer_lanes_leave_is_one_the_clock_reads():
    known = {mark for _stage, begin, end in STAGES for mark in (begin, end)} | {"first_token"}
    for name in LANES:
        assert _marks(name) <= known, name


def test_the_save_stage_ends_with_the_mark_the_lanes_leave():
    end = next(end for stage, _begin, end in STAGES if stage == "save")
    for name in LANES:
        assert end in _marks(name), name
    timing = OrchestrationTiming()
    timing.mark("engine")
    timing.mark(end)
    assert "save_ms=-1.0" not in timing.line()
