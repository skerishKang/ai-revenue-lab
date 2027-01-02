"""Chat 쓰기 차례에 목록·읽기·이름 찾기가 같은 허용 범위로 붙는다.

지어낸 경로만 쓰고 실제 모델·PC·대기열에는 닿지 않는다.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from types import SimpleNamespace

from app import oracle_mesh_read_return_routes as routes
from app.chat_pc_drive import (
    PC_WRITE_TOOL_DEFINITION, _declared_plan_for_tool, _pc_failure_answer,
    _pc_lane_verdict, _pc_required_action, build_chat_pc_files_agent_plan,
    build_chat_pc_files_edit_agent_plan, build_chat_pc_files_mkdir_agent_plan,
    build_chat_pc_files_write_agent_plan, build_chat_pc_search_files_agent_plan,
    pc_tools_for_turn,
)
from app.chat_pc_front import pressed_pc_tools
from app.model_first import pc_tools_for_context

SECRET = "s" * 48
WRITE_PLAN = build_chat_pc_files_write_agent_plan()
READ_PLAN = build_chat_pc_files_agent_plan(list_only=False)
NAME_SEARCH_PLAN = build_chat_pc_search_files_agent_plan()
MKDIR_PLAN = build_chat_pc_files_mkdir_agent_plan()
READ_SENTENCES = (
    "저장된 견적서 읽어 줘",
    "어제 작성한 보고서 내용 알려 줘",
    "수정한 날짜가 언제야?",
    "최근에 수정된 파일 보여 줘",
    "삭제된 파일 있어?",
    "C:\\이동\\메모.txt 읽어 줘",
    "변경 이력 파일 열어 줘",
)


def _claim_request(claim, *, product="chat", raw=b'{"mode":"context"}'):
    encoded = json.dumps(claim, sort_keys=True, separators=(",", ":"))
    timestamp = "1762000000"
    proof = hmac.new(
        SECRET.encode(), timestamp.encode() + b"." + raw + b"." + encoded.encode(),
        hashlib.sha256,
    ).hexdigest()
    return SimpleNamespace(
        headers={
            "X-Claw-PC-Scope": encoded, "X-Claw-PC-Scope-Proof": proof,
            "X-Claw-Engine-Time": timestamp,
        },
        app=SimpleNamespace(state=SimpleNamespace(claw_engine_desktop_secret=SECRET)),
    )


def _claim(ops, *, product="chat", admitted="files_write"):
    return {
        "version": 1, "requested": admitted, "admitted": admitted,
        "source": "declared", "ops": ops,
        "app_id": "padiem-chat" if product == "chat" else "b54-padiem-claw",
    }


def test_read_sentences_keep_the_read_plan_and_demand_no_write_result():
    list_plan = build_chat_pc_files_agent_plan(list_only=True)
    for sentence in READ_SENTENCES:
        # 첫 모델이 files를 골라도 읽기 계획 그대로이고, 쓰기 결과를 요구하지 않는다.
        assert _declared_plan_for_tool("files", READ_PLAN) == READ_PLAN
        assert _declared_plan_for_tool("files_list", NAME_SEARCH_PLAN) == list_plan
        assert _pc_required_action(READ_PLAN) is None
    assert _pc_required_action(WRITE_PLAN) == "write"
    # "바꾸지 마"처럼 부정한 차례는 쓰기 도구조차 건네지 않는다.
    assert "files_write" not in {tool.name for tool in pc_tools_for_turn("파일을 바꾸지 마")}


def test_write_requests_offer_the_write_tool_with_consistent_descriptions():
    context = {"pc_tools": {"allowed_scopes": ["files", "files_list", "files_write"],
                            "device_id": "dev_a"}}
    for sentence in ("그 안내문을 같은 폴더에 안내문.txt로 저장해 줘",
                     "견적서를 그 폴더로 옮겨 줘"):
        assert "files_write" in {tool.name for tool in pc_tools_for_turn(sentence)}
        assert "files_write" in {tool.name for tool in pc_tools_for_context(context, sentence)}
        assert _declared_plan_for_tool("files_write", WRITE_PLAN) == WRITE_PLAN
    tools = {tool.name: tool.description for tool in pc_tools_for_turn("견적서를 그 폴더로 옮겨 줘")}
    assert "Save, change, fix, move, rename or delete a file" in PC_WRITE_TOOL_DEFINITION.description
    assert "The previous contents are kept as a backup" in PC_WRITE_TOOL_DEFINITION.description
    assert "found or read first" not in PC_WRITE_TOOL_DEFINITION.description
    assert tools["files"] == (
        "Use only when the user wants to find, list or read files and no file or folder change is requested. "
        "If the same request also asks to create, save, sort into folders, move, organize, or otherwise change "
        "files, choose files_write instead."
    )
    assert tools["files_list"] == (
        "Use only when the user wants to see the names in one drive or folder and that list alone is the whole "
        "request. If the same request asks to create, save, sort into folders, move, organize, or otherwise "
        "change files, do not use this tool; choose files_write instead."
    )
    assert tools["files_write"] == PC_WRITE_TOOL_DEFINITION.description
    # 편집 전용·폴더 만들기 전용 계획은 그대로.
    edit_plan = build_chat_pc_files_edit_agent_plan()
    assert _declared_plan_for_tool("files_edit", edit_plan) == edit_plan
    assert _declared_plan_for_tool("files_mkdir", MKDIR_PLAN) == MKDIR_PLAN


def test_ordinary_reads_offer_write_but_denied_turns_do_not():
    context = {"pc_tools": {"allowed_scopes": ["files", "files_write"], "device_id": "dev_a"}}
    offered = {tool.name for tool in pc_tools_for_context(context, "작은메모.txt 읽어 줘")}
    assert "files_write" in offered
    refusals = (
        "파일을 바꾸지 마", "수정 없이 보여 줘", "저장 없이 목록만 보여 줘",
        "do not edit the file", "without save, show the list",
    )
    for sentence in refusals:
        offered = {tool.name for tool in pc_tools_for_context(context, sentence)}
        assert "files_write" not in offered, sentence
    assert "files_write" in {tool.name for tool in pc_tools_for_turn("안내문.txt로 저장해 줘")}
    assert "files_write" not in {tool.name for tool in pc_tools_for_turn("파일을 바꾸지 마")}
    request = SimpleNamespace(state=SimpleNamespace(pc_confirmation_text=None, used_pc_card=False))
    tools, choice = pressed_pc_tools(request, (), "파일을 바꾸지 마", other_tools=())
    assert tools == () and choice != "required"


def test_confirmation_card_followup_must_be_the_immediately_prior_assistant_turn():
    from app.chat_pc_drive import confirmation_followup

    card = '```a2ui\n{"card":"confirm","text":"quotes에 저장할까요?"}\n```'
    assert confirmation_followup([
        {"role": "assistant", "content": card}, {"role": "user", "content": "네"},
    ], "네") == "quotes에 저장할까요?"
    assert confirmation_followup([
        {"role": "assistant", "content": card},
        {"role": "user", "content": "다른 질문"},
        {"role": "assistant", "content": "목록만 확인했습니다."},
        {"role": "user", "content": "네"},
    ], "네") is None


def test_only_searching_on_a_write_turn_is_not_counted_as_changed():
    verdict = asyncio.run(_pc_lane_verdict(
        SimpleNamespace(), uid="u", run_id="r", agent_plan=WRITE_PLAN, pc_outcome="completed"))
    assert verdict == "failed"
    failure = _pc_failure_answer(WRITE_PLAN)
    assert "했습니다" not in failure and "바꿨" not in failure


def test_chat_signed_claim_and_pre_dispatch_verifier_agree():
    from kagent.pc_query_adapter import (
        PC_CHAT_WRITE_TOOL_IDS, StructuredPCQueryStepDriver, pc_query_authorization,
    )

    chat_ops = ["list", "read", "read_chunk", "search_name", "write", "move", "delete", "mkdir"]
    claim = _claim(chat_ops)
    parsed, error = routes._engine_pc_scope_claim(
        _claim_request(claim), b'{"mode":"context"}', product="chat")
    assert error is None and parsed == claim
    # Engine이 실제로 서명하는 주장도 같은 묶음이어야 한다.
    grants = pc_query_authorization("padiem-chat", SimpleNamespace(
        runtime_profile=SimpleNamespace(id="agent")))
    driver = StructuredPCQueryStepDriver(select_step=None)
    driver.configure_request_scope(
        grants, ceiling_tool_ids=PC_CHAT_WRITE_TOOL_IDS, declared_plan="files_write")
    driver._admit_request_scope({})
    engine_claim = {**driver.scope_state["claim"], "app_id": "padiem-chat"}
    assert set(engine_claim["ops"]) == set(chat_ops)
    parsed, error = routes._engine_pc_scope_claim(
        _claim_request(engine_claim), b'{"mode":"context"}', product="chat")
    assert error is None and parsed == engine_claim
    # PC로 보내기 직전의 확인도 같은 답을 내야 한다.
    for op in ("list", "read", "read_chunk", "search_name", "write", "move", "delete", "mkdir"):
        assert op in parsed["ops"]
    # 다른 제품의 쓰기 범위에는 읽기·목록이 그대로 막힌다.
    claw = _claim(["write", "move", "delete", "mkdir"], product="claw")
    parsed, error = routes._engine_pc_scope_claim(
        _claim_request(claw, product="claw"), b'{"mode":"context"}', product="claw")
    assert error is None and parsed == claw
    widen = _claim(chat_ops, product="claw")
    _parsed, error = routes._engine_pc_scope_claim(
        _claim_request(widen, product="claw"), b'{"mode":"context"}', product="claw")
    assert error is not None and error.status_code == 422


def test_write_tool_and_rule_descriptions_match_main_text():
    from app.harness_tool_rules import harness_tool_rules
    assert PC_WRITE_TOOL_DEFINITION.description == (
        "Save, change, fix, move, rename or delete a file, or create a folder, "
        "on the user's verified PC when the user asks for it. This also covers sorting several files into folders "
        "and reading files in order to save a new combined file. The previous contents "
        "are kept as a backup, and the answer says which file changed and "
        "where the backup is."
    )
    assert "files_write to save, move or delete a file" in harness_tool_rules(["files_write"])
