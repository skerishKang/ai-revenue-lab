"""#9615: harness tool-use rules, turn-end status, continuation ceiling.

The rules themselves are prose for the model; the machine contracts pinned
here are (1) the completion rules travel once on every turn via the shared
dispatch pre-instruction while the remaining tool rules travel only on turns
that carry tools, (2) the
turn-end footer parses into a closed status, and (3) system continuations
are marked and capped.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, ".")

from app.harness_tool_rules import (
    AUTO_CONTINUATION_MARKER,
    HARNESS_TOOL_RULES,
    MAX_AUTO_CONTINUATIONS,
    auto_continuation_allowed,
    count_trailing_auto_continuations,
    is_auto_continuation_message,
    make_auto_continuation_message,
    parse_turn_status,
    strip_turn_status_footer,
    turn_status_fields,
)


def test_rules_cover_verify_report_recover_shell_plan_handover():
    for needle in (
        "not verified",
        "the tool reported no error",
        "complete / in progress (next step) / needs confirmation",
        "a different approach once",
        "One shell step at a time",
        "pc_read",
        "pc_write",
        "pc_edit",
        "pc_search",
        "list the steps first",
        "[turn-status: complete]",
        "[turn-status: in-progress]",
        "[turn-status: needs-confirmation]",
        "exit code",
    ):
        assert needle in HARNESS_TOOL_RULES, needle


def test_rules_are_one_language_and_wire_status_is_english_only():
    # The rules travel as one English set; the Korean status form stays
    # readable only for older answers, never in the instruction.
    assert "[도구 사용 규칙]" not in HARNESS_TOOL_RULES
    assert "[턴상태:" not in HARNESS_TOOL_RULES
    assert "[turn-status: complete]" in HARNESS_TOOL_RULES


def test_completion_rules_once_on_every_turn_harness_rules_only_with_tools():
    # #9615 dedup: the three completion rules live in the shared dispatch
    # pre-instruction, so they appear exactly once on plain and tool turns
    # alike; the English duplicates are gone, and the remaining tool rules
    # still travel only on turns that carry tools.
    # #9672 (stage 2): Core composes that pre-instruction once where the
    # system message is built, and the Chat client no longer adds its own
    # copy to additional_system_context. The counts below therefore read
    # the final composed system instruction the model receives, not the
    # client-side request field.
    from datetime import datetime, timezone

    from app.b14_client import _execution_request
    from app.task_modes import get_task_mode, TaskMode
    from padiem_ai_core.execution_runtime import _compose_system_instruction

    skill = get_task_mode()

    def build(tools):
        return _execution_request(
            [{"role": "user", "content": "파일 읽어줘"}],
            skill=skill, model="probe-model",
            required_capabilities=("chat",),
            additional_system_context="제품 맥락",
            tools=tools,
        )

    from padiem_ai_core.tool_channel import ToolDefinition

    completion_markers = (
        "마지막으로 고친 뒤에는 다시 읽거나",
        "최종 보고로 끝내고",
        "한도에 가까워지면 새 일을 시작하지 말고",
    )
    duplicate_markers = (
        "Verify after the last edit",
        "final report (done / verified / remaining)",
        "handover note",
    )
    tool_only_markers = (
        "the tool reported no error",
        "One shell step at a time",
        "[turn-status: complete]",
    )
    sample = datetime(2026, 12, 11, tzinfo=timezone.utc)
    plain = build(())
    plain_context = _compose_system_instruction(plain, lambda: sample) or ""
    with_tools = build((ToolDefinition(name="pc_read", description="파일 읽기"),))
    tool_context = _compose_system_instruction(with_tools, lambda: sample) or ""
    for context in (plain_context, tool_context):
        for marker in completion_markers:
            assert context.count(marker) == 1, marker
        for marker in duplicate_markers:
            assert context.count(marker) == 0, marker
    for marker in tool_only_markers:
        assert plain_context.count(marker) == 0, marker
        assert tool_context.count(marker) == 1, marker
    assert "제품 맥락" in tool_context


def test_turn_status_footer_parses_closed_values():
    assert parse_turn_status("끝났습니다\n[턴상태: 완료]") == {
        "status": "complete", "detail": "", "found": True,
    }
    got = parse_turn_status("작업 중입니다\n[턴상태: 진행중] 다음 단계: 출력 확인")
    assert got["status"] == "in_progress" and got["found"] is True
    assert "출력 확인" in got["detail"]
    got = parse_turn_status("멈췄습니다\n[turn-status: needs-confirmation] what: 승인 필요")
    assert got["status"] == "needs_confirmation" and got["found"] is True
    assert parse_turn_status("상태 표기 없음")["found"] is False
    assert parse_turn_status("")["found"] is False
    assert parse_turn_status(None)["found"] is False


def test_turn_status_only_counts_on_the_last_line():
    # A footer in the middle is not a turn-end signal.
    assert parse_turn_status("[턴상태: 완료]\n뒤에 도구 호출이 더 있습니다")["found"] is False


def test_auto_continuation_is_marked_capped_and_distinct_from_user():
    user = {"role": "user", "content": "계속해줘"}
    first = make_auto_continuation_message("오류 뒤 이어가기")
    assert is_auto_continuation_message(first) is True
    assert is_auto_continuation_message(user) is False
    assert first["content"].startswith(AUTO_CONTINUATION_MARKER)
    assert first["role"] == "system"

    thread = [user, first, make_auto_continuation_message("두 번째"),
              make_auto_continuation_message("세 번째")]
    assert count_trailing_auto_continuations(thread) == 3
    assert auto_continuation_allowed(thread) is False
    assert auto_continuation_allowed(thread[:-1]) is True
    assert MAX_AUTO_CONTINUATIONS == 3


def test_strip_turn_status_footer_removes_only_the_footer_line():
    # The machine-readable footer never reaches the visible answer or the
    # stored conversation body.
    answer = "한 것: 수정\n확인 결과: 다시 읽음\n남은 일: 없음\n[turn-status: complete]"
    assert strip_turn_status_footer(answer) == "한 것: 수정\n확인 결과: 다시 읽음\n남은 일: 없음"
    # The Korean form stays readable for older answers.
    ko = "답변입니다\n[턴상태: 진행중] 다음 단계: 출력 확인"
    assert strip_turn_status_footer(ko) == "답변입니다"
    # A footer-looking line in the middle is real content and stays.
    mid = "[turn-status: complete]\n뒤에 본문이 더 있습니다"
    assert strip_turn_status_footer(mid) == mid
    # No footer: the answer is unchanged apart from trailing whitespace.
    assert strip_turn_status_footer("표기 없음") == "표기 없음"
    assert strip_turn_status_footer("") == ""
    assert strip_turn_status_footer(None) == ""


def test_turn_status_fields_carry_only_the_machine_state():
    fields = turn_status_fields(
        "한 것: 수정\n남은 일: 없음\n[turn-status: in-progress] next: 출력 확인"
    )
    assert fields == {"turn_status": "in_progress", "turn_status_detail": "next: 출력 확인"}
    assert turn_status_fields("답변입니다") == {}


def test_route_stores_stripped_answer_and_done_frame_carries_fields():
    """Server-side contract of the shipped streaming route (source pin).

    The store write must persist the footer-free answer and the done frame
    must carry the state as its own fields, so the footer stays
    machine-readable only even for clients that never render it.
    """
    route_source = (Path(__file__).resolve().parents[1] / "app" / "chat_answer_end.py").read_text(
        encoding="utf-8"
    )
    assert 'text = "".join(parts)' in route_source
    assert "answer = strip_turn_status_footer(text)" in route_source
    assert "**turn_status_fields(text)" in route_source


def test_fake_model_error_then_one_retry_then_handover():
    """A scripted fake model: error, one different retry, then a handover report.

    The harness rule is prose, so the machine-checkable flow is the footer
    plus the continuation ceiling: after one failed attempt and one
    different attempt the turn ends in a needs-confirmation state instead
    of looping, and a system continuation afterwards is capped.
    """
    script = [
        {"tool": "pc_shell", "command": "긴 체이닝 명령", "ok": False},
        {"tool": "pc_read", "command": "다른 방법", "ok": False},
    ]
    attempts = []
    for step in script:
        attempts.append(step)
        if step["ok"]:
            break
    else:
        # Both attempts failed: one retry with a different approach, then stop.
        assert len(attempts) == 2
        assert {a["tool"] for a in attempts} == {"pc_shell", "pc_read"}

    answer = (
        "한 것: 첫 방법 실패, 다른 방법도 실패\n"
        "막힌 곳: 실행 결과 확인 불가\n"
        "남은 일: 사람이 확인 후 계속\n"
        "[turn-status: needs-confirmation] what: 실행 권한 확인"
    )
    parsed = parse_turn_status(answer)
    assert parsed["status"] == "needs_confirmation"
    assert parsed["found"] is True

    # The system continuation that follows is marked and capped.
    thread = [
        {"role": "user", "content": "작업해줘"},
        make_auto_continuation_message("오류 뒤 이어가기"),
        make_auto_continuation_message("이어가기"),
        make_auto_continuation_message("이어가기"),
    ]
    assert auto_continuation_allowed(thread) is False


def test_public_projection_carries_turn_status_but_not_footer_text():
    """#9615 2차: 완료 경로도 상태 필드를 싣고 본문에는 푸터를 남기지 않는다."""
    from app.public_chat import public_chat_result

    answer = "한 것: 수정\n확인 결과: 다시 읽음\n[turn-status: complete]"
    fields = turn_status_fields(answer)
    internal = {"answer": strip_turn_status_footer(answer), **fields}
    public = public_chat_result(internal)
    assert public["turn_status"] == "complete"
    assert "[turn-status:" not in public["answer"]
    in_progress = turn_status_fields("작업 중\n[turn-status: in-progress] next: 출력 확인")
    public2 = public_chat_result({"answer": "작업 중", **in_progress})
    assert public2["turn_status"] == "in_progress"
    assert public2["turn_status_detail"] == "next: 출력 확인"


def test_completed_paths_pin_stripped_store_and_fields():
    """#9615 2차 보정: 완료(비스트림) 경로도 저장 본문에 푸터를 남기지 않는다."""
    route_source = (Path(__file__).resolve().parents[1] / "app" / "chat_routes.py").read_text(
        encoding="utf-8"
    )
    # 메인·커스텀 완료 경로는 답을 벗긴 뒤 상태 필드를 싣는다.
    pin = 'result.update(turn_status_fields(result["answer"])); result["answer"] = strip_turn_status_footer(result["answer"])'
    assert route_source.count(pin) == 2
    # 캘린더 완료 경로는 벗긴 result["answer"]를 저장한다(원본 answer 아님).
    assert 'store.append_exchange(uid, conversation_id, latest_user_text, result["answer"], product_scope=PRODUCT_SCOPE_CHAT)' in route_source
