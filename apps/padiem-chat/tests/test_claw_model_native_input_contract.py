"""Claw general AI input follows provider-native size inside explicit HTTP guards.

No live provider, DB, Engine, secret or approval side effects.
"""
from __future__ import annotations

# #8060: shipped reads live in _support; assertions stay here.
from _support.final_share_source import read

from pathlib import Path

import pytest

from kagent.contracts import ClawTaskIntent, ContractError, ExecutionMode
from kagent.p01_adapter import P01RequestFactory
from kagent.p01_run_flow import create_claw_run


LONG = ("긴 요청과 긴 문맥 " * 4200) + "마지막 끝"  # well beyond 12k; no truncation


def test_model_only_claw_long_prompt_reaches_real_p01_execution_request():
    run = create_claw_run("padiem-chat", LONG, model_only_text=True)
    bundle = P01RequestFactory().build(run, selected_model_id="fixture/model")
    assert run.intent.task == LONG
    assert bundle.execution_request.messages[0]["content"] == LONG
    assert bundle.execution_request.agent.allowed_tools == ()
    assert bundle.execution_request.agent.max_steps == 1
    assert bundle.orchestration_request.execution_request.messages[0]["content"] == LONG


def test_other_claw_tasks_keep_12k_and_model_lane_cannot_be_reassigned():
    with pytest.raises(ContractError, match="12000"):
        create_claw_run("some-repo", LONG)
    with pytest.raises(ContractError, match="12000"):
        ClawTaskIntent(
            task_id="task_cloud", task=LONG, repository_ref="padiem-chat",
            source_surface="padiem_claw_general_model_only", execution_mode=ExecutionMode.CLOUD,
        )
    with pytest.raises(ContractError, match="12000"):
        ClawTaskIntent(
            task_id="task_other", task=LONG, repository_ref="external",
            source_surface="padiem_claw_general_model_only",
        )
    with pytest.raises(Exception):
        create_claw_run("external", LONG, model_only_text=True)


def test_manual_ui_does_not_reapply_independent_4000_character_limit():
    from pathlib import Path
    src = read(Path(__file__).resolve().parents[1] / "static" / "app.js")
    assert 'input.setAttribute("maxlength", "4000")' not in src
    assert "body.length > 4000" not in src
