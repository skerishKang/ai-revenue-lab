"""Member-facing PC command text hides transport framing, not the result."""
from __future__ import annotations

from app.history_pc_answer import member_pc_result, _member_messages


def test_success_is_plain_and_keeps_the_command_output():
    stored = (
        "작업실 PC 명령 실행 결과\n명령: {\"shell\":\"Get-Date\"}\n"
        "실행 방식: PowerShell (MeshCentral runcommand --reply)\n"
        "출력: stdout+stderr 병합\n종료 상태: exited\n종료 코드: 0\n"
        "--- 출력 시작 ---\n2027년 1월 1일 금요일\n--- 출력 끝 ---"
    )
    member = member_pc_result(stored)
    assert member == "PC에서 요청한 작업을 마쳤어요.\n결과:\n2027년 1월 1일 금요일"
    assert "PowerShell" not in member
    assert "{\"shell\"" not in member
    assert "종료 상태:" not in member


def test_failure_is_plain_but_keeps_failure_and_reason():
    stored = (
        "명령 실행 결과\n명령: {\"shell\":\"Get-Item missing.txt\"}\n"
        "실행 방식: PowerShell (MeshCentral runcommand --reply)\n"
        "출력: stdout+stderr 병합\n종료 상태: exited\n종료 코드: 1\n"
        "--- 출력 시작 ---\nGet-Item: 경로를 찾을 수 없습니다.\n--- 출력 끝 ---"
    )
    member = member_pc_result(stored)
    assert member is not None
    assert "작업을 마치지 못했어요" in member
    assert "종료 코드 1" in member
    assert "경로를 찾을 수 없습니다" in member
    assert "MeshCentral" not in member


def test_non_command_messages_are_not_rewritten():
    assert member_pc_result("PC 파일 읽기 결과\nhello") is None
    assert member_pc_result(None) is None


def test_conversation_history_keeps_internal_record_but_member_gets_projection():
    internal = (
        "작업실 PC 명령 실행 결과\n명령: {\"shell\":\"Get-Date\"}\n"
        "실행 방식: PowerShell (MeshCentral runcommand --reply)\n"
        "종료 상태: exited\n종료 코드: 0\n"
        "--- 출력 시작 ---\n2027년 1월 1일\n--- 출력 끝 ---"
    )
    messages = [
        {"role": "user", "content": "Get-Date"},
        {"role": "assistant", "content": internal},
    ]
    rows = [
        {"id": "user-1", "role": "user", "created_at": "2027-01-01T00:00:00Z"},
        {"id": "mesh_dsp-" + "a" * 28, "role": "assistant", "created_at": "2027-01-01T00:00:01Z"},
    ]
    projected = _member_messages(messages, rows, [], "ko")
    assert projected[1]["content"] == "PC에서 요청한 작업을 마쳤어요.\n결과:\n2027년 1월 1일"
    assert messages[1]["content"] == internal
