"""PC 결과 지연·경로 422 재발 방지: Engine PC 단계 프롬프트 계약.

- 사용자가 정확한 파일 경로를 말했으면 먼저 list_files 를 호출하라고 강제하지 않는다.
- 승인 루트가 여러 개일 때는 컨텍스트의 루트 이름표나 승인 루트 안의 절대 경로를 쓴다.
- 쓰기/수정 범위를 plan 으로 선언할 수 있고, 컨텍스트의 tools 가 그 범위를 보여 준다.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from app import claw_pc_query_step_driver as driver_module
from app.claw_pc_query_step_driver import build_live_pc_query_driver
from padiem_ai_core.agent_runtime import AgentStepContext


CONTEXT = {
    "device": {
        "device_id": "device-1",
        "status": "configured",
        "folder": {"name": "PWN-PC", "relative_path": "."},
        "online_verified": False,
    },
    "roots": [{"label": "C:"}, {"label": "D:"}],
    "tools": [
        "claw.pc.write_file", "claw.pc.edit_file", "claw.pc.move_file",
        "claw.pc.delete_file", "claw.pc.mkdir",
    ],
}


class _Model:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def execute(self, request):
        last = request.messages[-1]
        self.prompts.append(
            last["content"] if hasattr(last, "__getitem__") else last.content
        )
        return SimpleNamespace(answer=json.dumps(
            {"action": "complete", "answer": "완료"}, ensure_ascii=False,
        ))


def _first_prompt(monkeypatch) -> str:
    async def fake_signed_files_call(**_kwargs):
        return CONTEXT

    monkeypatch.setattr(driver_module, "_signed_files_call", fake_signed_files_call)
    model = _Model()
    token = driver_module._PC_QUERY_OWNER.set(("sub_1", "run_1", "padiem-chat", None))
    try:
        driver = build_live_pc_query_driver(
            b14_client=model, model_id="test/route", model_policy={},
            task_type=None, optimize_for=None,
            service=object(), request_factory=lambda *a, **k: None,
            secret="s" * 32,
        )
        context = AgentStepContext.with_results(
            run_id="run_1", step_index=1,
            input_text="내 PC C:/Users/limone/AppData/Local/Temp/a.txt 읽어 줘",
            results=(),
        )
        asyncio.run(driver.next_step(context, object()))
    finally:
        driver_module._PC_QUERY_OWNER.reset(token)
    assert model.prompts
    return model.prompts[0]


def test_explicit_file_path_does_not_force_a_list_first_round_trip(monkeypatch):
    prompt = _first_prompt(monkeypatch)
    assert "first call claw.pc.list_files" not in prompt
    assert "call claw.pc.list_files with an approved path" in prompt
    assert "instead of listing the folder first" in prompt
    assert "Never pass \".\" to read_file or write_file" in prompt


def test_multi_root_guidance_names_the_context_roots(monkeypatch):
    prompt = _first_prompt(monkeypatch)
    assert "approved root labels" in prompt
    assert "when there are several roots" in prompt
    assert '"roots": [{"label": "C:"}, {"label": "D:"}]' in prompt


def test_write_and_edit_are_offerable_scopes_and_context_tools_are_shown(monkeypatch):
    prompt = _first_prompt(monkeypatch)
    assert "files_write (create, save, replace, move, delete or make a folder)" in prompt
    assert "files_edit (replace part of a file)" in prompt
    assert "claw.pc.mkdir {\"path\":" in prompt
    assert "claw.pc.edit_file {" in prompt
    assert '"tools": ["claw.pc.write_file", "claw.pc.edit_file"' in prompt


def test_the_delete_line_holds_for_the_recycle_bin_and_for_a_backup(monkeypatch):
    from kagent.pc_query_adapter import PC_DELETE_WAY_BACK, pc_delete_file_tool_spec

    line = next(line for line in _first_prompt(monkeypatch).splitlines() if line.startswith("- claw.pc.delete_file "))
    # The two places the model reads about a delete say the one sentence, and neither promises a backup.
    described = pc_delete_file_tool_spec().description
    assert line.endswith(PC_DELETE_WAY_BACK + ".") and described.endswith(PC_DELETE_WAY_BACK)
    for said in ("only if", "Recycle Bin or a backup", "the result says which"):
        assert said in PC_DELETE_WAY_BACK
    # No longer than the words they replaced: the rest of the turn lives in what is left.
    said_before = "delete a file after copying it to a backup, whose location is reported."
    assert len(line.partition("}: ")[2]) <= len(said_before)
    assert len(described) <= len("Delete one file inside the approved scope on the verified owner PC after copying it "
                                 "to a backup location")
