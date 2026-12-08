"""#9615: harness tool-use rules, turn-end status, continuation ceiling.

The rules themselves are prose for the model; the machine contracts pinned
here are (1) the rules travel only on turns that carry tools, (2) the
turn-end footer parses into a closed status, and (3) system continuations
are marked and capped.
"""
from __future__ import annotations

import sys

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
)


def test_rules_cover_verify_report_recover_shell_plan_handover():
    for needle in (
        "마지막 수정 뒤 확인",
        "확인 못 함",
        "오류를 안 냈다",
        "최종 보고",
        "완료 / 진행 중",
        "확인 필요",
        "다른 방법",
        "한 번에 한 가지",
        "전용 도구",
        "할 일 목록",
        "한도",
        "[턴상태: 완료]",
        "[turn-status: complete]",
        "pc_read",
        "pc_write",
        "pc_edit",
        "pc_search",
        "셸",
        "종료 코드",
    ):
        assert needle in HARNESS_TOOL_RULES, needle


def test_rules_travel_only_on_tool_bearing_turns():
    from app.b14_client import _execution_request
    from app.task_modes import get_task_mode, TaskMode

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

    plain = build(())
    with_tools = build((ToolDefinition(name="pc_read", description="파일 읽기"),))
    assert "마지막 수정 뒤 확인" not in (plain.additional_system_context or "")
    assert "마지막 수정 뒤 확인" in (with_tools.additional_system_context or "")
    assert "제품 맥락" in (with_tools.additional_system_context or "")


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
        "[턴상태: 확인필요] 무엇을: 실행 권한 확인"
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
