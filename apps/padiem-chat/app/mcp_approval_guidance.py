"""외부 AI에 주는 승인 안내. 승인하는 화면의 메뉴 이름은 서버에서 여기 한 곳에만 적는다.

화면이 쓰는 이름(locale-settings.js, locale-pc-connect.js)과 도움말이 이 이름과 같은지는 시험이 본다.
"""
from __future__ import annotations

APPROVAL_MENU = ("설정", "고급 설정", "연결된 AI", "확인이 필요한 작업")
APPROVAL_MENU_PATH = " → ".join(APPROVAL_MENU)


def approval_instructions(*, with_url: bool) -> str:
    """What the external AI tells the member, and what it does after the approval."""
    open_it = "회원에게 approval_url 주소를 그대로 보여 주세요. 누르면 승인할 작업이 바로 열립니다. " if with_url else ""
    return (open_it + "회원이 PADIEM " + APPROVAL_MENU_PATH + "에서 이 작업을 승인한 뒤, "
            "외부 AI에 같은 작업을 다시 요청해 주세요. 한 번 실행됩니다.")


ATTACHMENT_APPROVAL_ANSWER = (
    "이 첨부를 PC에 저장하려면 " + APPROVAL_MENU_PATH + "에서 승인한 뒤, 같은 내용으로 다시 요청해야 저장됩니다.")

__all__ = ["APPROVAL_MENU", "APPROVAL_MENU_PATH", "ATTACHMENT_APPROVAL_ANSWER", "approval_instructions"]
