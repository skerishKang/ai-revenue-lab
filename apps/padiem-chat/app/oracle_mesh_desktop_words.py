"""What a member reads about one screen step on their PC (#9124, desktop).

The PC answers in short English words. They are turned into plain sentences here; a note this table does
not know is shown as it came, so nothing that was observed is lost.
"""
from __future__ import annotations

import re

#: The head's line about how it ended, for each word the result route knows.
DESKTOP_ENDS = {
    "captured": "화면 확인 완료",
    "acted": "PC에 입력을 보냄",
    "desktop_unavailable": "PC 화면이 응답하지 않음",
    "timed_out": "모름 (PC에서 실행됐는지 확인하지 못함)",
    "not_executed": "실행되지 않음",
    "output_too_large": "화면 그림이 전송 한도를 초과",
}

_REASONS = {
    "helper_update_required": "이 PC의 프로그램을 새로 받아야 합니다",
    "screen_locked": "PC 화면이 잠겨 있습니다.",
    "secure_desktop": "PC에 관리자 확인 창이 떠 있습니다. PC에서 직접 확인해 주세요.",
    "session_not_active": "PC에 로그인한 화면이 연결돼 있지 않습니다.",
    "other_desktop": "PC에 화면 보호기 같은 다른 화면이 떠 있습니다.",
    "screen_black": "PC 화면이 모두 검게 나왔습니다.",
    "layout_changed": "모니터 구성이나 배율이 바뀌었습니다. 화면을 다시 찍어야 합니다.",
    "capture_failed": "PC 화면을 찍지 못했습니다.",
    "picture_too_large": "PC 화면 그림이 너무 큽니다.",
    "outside_screens": "고른 자리가 모니터 밖입니다.",
    "pointer_elsewhere": "마우스가 고른 자리로 가지 않았습니다.",
    "no_target_window": "입력을 받을 창이 없습니다.",
    "higher_rights_window": "관리자 권한으로 연 창이라 입력할 수 없습니다.",
    "keys_held_by_user": "PC에서 키나 마우스 단추를 누르고 있었습니다.",
    "focus_changed": "글을 쓰는 동안 앞에 있는 창이 바뀌었습니다.",
    "input_blocked": "Windows가 입력을 다 받지 않았습니다.",
    "input_failed": "입력을 보내다가 실패했습니다.",
    "release_failed": "누른 키나 단추가 떼어지지 않았을 수 있습니다. PC에서 확인해 주세요.",
    "stopped": "멈춤 요청을 받아 멈췄습니다.",
    "already_started": "이미 시작한 동작이라 다시 하지 않았습니다.",
    "job_expired": "시간이 지난 요청이라 하지 않았습니다.",
    "start_mark_failed": "한 번만 실행되게 하는 표시를 PC에 남기지 못했습니다.",
    "cancel_query_unconfirmed": "멈춤 요청이 있었는지 확인하지 못했습니다.",
    "not_user_session": "PC에 로그인한 화면에서 실행되지 않았습니다.",
    "not_windows": "Windows PC가 아닙니다.",
    "invalid_step": "PC가 읽을 수 없는 요청이었습니다.",
    "answer_unreadable": "PC의 답을 읽지 못했습니다.",
}
_REASON = re.compile(r"([a-z_]+)(?: after \d+ complete inputs; do not replay)?")
_SENT = re.compile(r"sent [\w -]+ on \d+x\d+; screen effect not verified")

DESKTOP_UNKNOWN_KO = (
    "PC에서 실행됐는지 모릅니다. 두 번 실행될 수 있어 다시 하지 않았습니다. "
    "다시 요청하기 전에 화면을 찍어 지금 상태를 확인해 주세요."
)
DESKTOP_FAILED_KO = (
    "PC에서 하지 못했습니다. 다시 요청하기 전에 화면을 찍어 지금 상태를 확인해 주세요."
)


def desktop_note_ko(note: str) -> str:
    """One observation in the member's words; an unknown one as it is."""
    if _SENT.fullmatch(note):
        return "PC에 입력을 보냈습니다. 화면이 바뀌었는지는 확인하지 않았습니다."
    reason = _REASON.fullmatch(note)
    return _REASONS.get(reason[1], note) if reason else note
