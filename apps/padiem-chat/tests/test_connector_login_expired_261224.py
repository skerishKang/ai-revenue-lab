"""An ended login is named with what to do; no other failure is called one."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app import chat_pc_drive
from app.chat_pc_errors import ChatPCDriveError
from app.control_plane_identity import IdentityBridgeError
from app.mcp_gateway_dispatch import dispatch_mcp_tool
from app.mcp_gateway_execution import execute_mcp_pc_tool
from test_mcp_multi_device_261104 import (
    DEVICE_A, DEVICE_B, _issue_token, app_with, principal_for, request_for, setup,
)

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


def connector(error, *, online=(DEVICE_A, DEVICE_B)):
    db, owner, _other, store = setup()
    app, _ = app_with(owner, store, online=online)
    app.state.control_plane_identity_authority = Authority(error)
    return app, principal_for(owner, DEVICE_A, _issue_token(store, db, owner), scope="all")


def test_connector_tool_carries_the_message():
    app, principal = connector(NOT_FOUND)
    app.state.mcp_gateway_executor = execute_mcp_pc_tool
    outcome = asyncio.run(dispatch_mcp_tool(request_for(app), principal, "pc_list", {"path": "docs"}))
    assert outcome["status"] == "unavailable"
    assert (outcome["code"], outcome["answer"]) == ("chat_pc_login_expired", MESSAGE)


def test_pc_devices_names_the_ended_login_and_still_lists_the_pcs():
    app, principal = connector(NOT_FOUND, online=(DEVICE_B,))
    outcome = asyncio.run(execute_mcp_pc_tool(request_for(app), principal, "pc_devices", {}))
    assert outcome["status"] == "completed" and outcome["answer"].startswith(MESSAGE)
    assert [item["reason"] for item in outcome["devices"]] == ["device_offline", "chat_pc_login_expired"]
    assert all(item["guidance"] == MESSAGE and item["ready"] is False for item in outcome["devices"])


@pytest.mark.parametrize("failure", OTHER_FAILURES[:2])
def test_pc_devices_keeps_owner_unverified_for_an_outage(failure):
    app, principal = connector(failure)
    outcome = asyncio.run(execute_mcp_pc_tool(request_for(app), principal, "pc_devices", {}))
    assert {item["reason"] for item in outcome["devices"]} == {"owner_unverified"}
    assert "로그인" not in outcome["answer"] and not any("guidance" in item for item in outcome["devices"])
