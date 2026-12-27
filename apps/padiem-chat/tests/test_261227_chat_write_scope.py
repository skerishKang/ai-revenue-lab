"""Chat 쓰기 차례에 목록·읽기·이름 찾기가 같은 허용 범위로 붙는다.

지어낸 경로만 쓰고 실제 모델·PC·대기열에는 닿지 않는다.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from types import SimpleNamespace

from app import oracle_mesh_read_return_routes as routes
from app.chat_pc_drive import (
    _declared_plan_for_tool, build_chat_pc_files_agent_plan,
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


def test_write_intent_opens_the_write_plan_even_when_the_first_tool_is_read():
    offered = ("files", "files_write")
    assert _declared_plan_for_tool("files", READ_PLAN,
                                   user_text="그 안내문을 같은 폴더에 안내문.txt로 저장해 줘",
                                   offered_tools=offered) == WRITE_PLAN
    assert _declared_plan_for_tool("files_list", NAME_SEARCH_PLAN,
                                   user_text="견적서를 그 폴더로 옮겨 줘",
                                   offered_tools=offered) == WRITE_PLAN
    # 읽기만 부탁한 차례, "바꾸지 마" 차례, 쓰기 도구가 제공되지 않은 차례는 그대로.
    assert _declared_plan_for_tool("files", READ_PLAN, user_text="작은메모.txt 읽어 줘",
                                   offered_tools=offered) == READ_PLAN
    assert _declared_plan_for_tool("files", READ_PLAN, user_text="파일을 바꾸지 마",
                                   offered_tools=offered) == READ_PLAN
    assert _declared_plan_for_tool("files", READ_PLAN, user_text="안내문.txt로 저장해 줘",
                                   offered_tools=("files",)) == READ_PLAN
    # 편집 전용·폴더 만들기 전용 계획은 그대로.
    edit_plan = build_chat_pc_files_edit_agent_plan()
    assert _declared_plan_for_tool("files_edit", edit_plan,
                                   user_text="한 줄 바꿔 줘", offered_tools=offered) == edit_plan
    assert _declared_plan_for_tool("files_mkdir", MKDIR_PLAN,
                                   user_text="1월자료 폴더 만들어 줘",
                                   offered_tools=offered) == MKDIR_PLAN


def test_read_only_and_denied_turns_never_offer_a_write_tool():
    context = {"pc_tools": {"allowed_scopes": ["files", "files_write"], "device_id": "dev_a"}}
    offered = {tool.name for tool in pc_tools_for_context(context, "작은메모.txt 읽어 줘")}
    assert "files_write" not in offered
    offered = {tool.name for tool in pc_tools_for_context(context, "파일을 바꾸지 마")}
    assert "files_write" not in offered
    assert "files_write" in {tool.name for tool in pc_tools_for_turn("안내문.txt로 저장해 줘")}
    assert "files_write" not in {tool.name for tool in pc_tools_for_turn("파일을 바꾸지 마")}
    request = SimpleNamespace(state=SimpleNamespace(pc_confirmation_text=None, used_pc_card=False))
    tools, choice = pressed_pc_tools(request, (), "파일을 바꾸지 마", other_tools=())
    assert tools == () and choice != "required"


def test_chat_signed_claim_and_pre_dispatch_verifier_agree():
    from kagent.pc_query_adapter import (
        PC_CHAT_WRITE_TOOL_IDS, StructuredPCQueryStepDriver, pc_query_authorization,
    )

    chat_ops = ["list", "read", "search_name", "write", "move", "delete", "mkdir"]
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
    for op in ("list", "read", "search_name", "write", "move", "delete", "mkdir"):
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
