"""An ended login is named with what to do; no other failure is called one."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app import chat_pc_drive
from app.chat_pc_errors import ChatPCDriveError
from app.control_plane_identity import IdentityBridgeError

MESSAGE = ("파디엠 로그인이 만료됐어요. chat.padiem.net에서 로그아웃 후 다시 로그인하면 이어서 쓸 수 있어요. "
           "커넥터는 다시 연결하지 않아도 돼요.")
NOT_FOUND = IdentityBridgeError(401, "canonical_auth_session_not_found", "none")
#: Failures signing in again cannot fix.
OTHER_FAILURES = [
    IdentityBridgeError(503, "control_plane_identity_unavailable", "down"),
    IdentityBridgeError(503, "control_plane_rpc_invalid", "bad"),
    IdentityBridgeError(503, "identity_authority_storage_error", "storage"),
    IdentityBridgeError(401, "canonical_product_identity_link_not_found", "link"),
    IdentityBridgeError(401, "canonical_product_identity_link_not_active", "link"),
    TimeoutError("slow"), RuntimeError("canonical_auth_session_not_found"),
]


class Authority:
    def __init__(self, error):
        self.error = error

    async def resolve_current_auth_session(self, *, product_id, product_user_id):
        raise self.error


def refusal(error):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        control_plane_identity_authority=Authority(error))))
    with pytest.raises(ChatPCDriveError) as caught:
        asyncio.run(chat_pc_drive._resolve_chat_owner(request, "usr_1"))
    return caught.value


def test_ended_login_says_so_and_what_to_do(capsys):
    error = refusal(NOT_FOUND)
    assert (error.code, error.status_code) == ("chat_pc_login_expired", 401)
    assert error.public_error() == {"code": "chat_pc_login_expired", "message": MESSAGE}
    assert "stage=resolve_b62 outcome=canonical_auth_session_not_found" in capsys.readouterr().out


@pytest.mark.parametrize("failure", OTHER_FAILURES, ids=lambda e: getattr(e, "code", type(e).__name__))
def test_other_failures_are_never_called_an_ended_login(failure):
    error = refusal(failure)
    assert (error.code, error.status_code) == ("chat_pc_identity_unavailable", 503)
    assert "로그인" not in error.user_message
