"""저장 구간의 시작과 끝을 표시하면 시계가 save_ms를 기록한다."""
from __future__ import annotations

import pytest

from app.orchestration_timing import STAGES, OrchestrationTiming

pytestmark = pytest.mark.no_model


def test_the_save_stage_is_measured():
    assert ("save", "engine", "save") in STAGES
    timing = OrchestrationTiming()
    timing.mark("engine")
    timing.mark("save")
    assert float(timing.line().split("save_ms=")[1].split()[0]) >= 0
