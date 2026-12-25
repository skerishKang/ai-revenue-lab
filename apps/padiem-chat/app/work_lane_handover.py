"""이전 시작 주소에서는 로그인만 확인하고 채팅으로 넘긴다."""
from __future__ import annotations


from starlette.requests import Request
from starlette.responses import JSONResponse

from .auth_routes import auth_ready, current_user_id

async def hand_over_every_start(request: Request) -> JSONResponse:
    """작업 길의 시작 주소. 로그인만 보고, 본문을 읽지 않고 채팅 길로 넘긴다.

    읽지 않으므로 이용 횟수, 실행 번호, 대화 기록이 여기서는 생기지 않는다. 멈춘 승인을 이어
    가는 주소와 취소, 상태 주소는 이 문을 지나지 않는다.
    """
    if not auth_ready(request) or current_user_id(request) is None:
        code, message, status = "unauthorized", "이 기능을 사용하려면 로그인이 필요합니다.", 401
    else:
        code, message, status = "orchestration_not_applicable", "이 요청은 기존 채팅 경로에서 처리합니다.", 409
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)
