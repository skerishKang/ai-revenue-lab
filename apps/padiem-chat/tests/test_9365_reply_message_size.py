"""#9365 follow-up: one pc_shell_read reply stays inside the MCP message size.

12-03 production: an admin's pc_shell_read of an 8,640,000-byte stored copy, from offset 0
for the whole length, came back as one reply. The receiving side refused that message
("message too large") and the connection closed. The same copy read 262,144 bytes at a time
came back equal to the original. These tests read stored copies through the real MCP
tools/call transport, measure every reply body on the wire, and join the pieces back to the
original. The first oversized reply is the failure on main.
"""
from __future__ import annotations

import pytest

from _support.mcp_gateway_transport import gateway, post
from _support.stored_read_fixture import DEVICE, JOB, SUBJECT, TOKEN, USER, _file_text, _returns, _World
from app import mcp_gateway_shell as shell
from app import member_grade_access
from padiem_ai_core.pc_tool_limits import limits_for_admin

# The receiving side's message size: the whole JSON-RPC body of one reply, as the client gets it.
REPLY_MAX_BYTES = 256 * 1024
# The 12-03 request: offset 0 and the whole length of the stored copy.
WHOLE_COPY_BYTES = 8_640_000
# A bound on the loop, so a copy that never ends fails the test instead of hanging it.
MAX_REPLIES = 400


def _escape_heavy_text(lines: int) -> str:
    """Quotes, backslashes, tabs, control bytes and Korean: the JSON encoder escapes most of it."""
    return "".join(f'{number:06d} "q" \\ \t \x01 한글\n' for number in range(lines))


def _admin_world(monkeypatch, gateway_app, text: str):
    world = _World(monkeypatch, text=text)
    monkeypatch.setattr(member_grade_access, "verified_pc_tool_limits", _returns(limits_for_admin(True)))

    async def executor(request, principal, name, arguments, *, approval=None):
        return await shell.execute_pc_shell_read(
            world.request, identity={"user_id": USER, "device_id": DEVICE, "token_id": TOKEN},
            subject_id=SUBJECT, arguments=arguments)

    gateway_app.state.mcp_gateway_executor = executor
    return world


def _read_all_replies(gateway, *, length: int):
    """pc_shell_read through the transport, asking the same length each time, until eof.

    Every reply body is checked against the message size as it is received. Returns the
    output pieces in order; each piece must start where the previous one ended.
    """
    pieces, offset = [], 0
    for _ in range(MAX_REPLIES):
        response = post(gateway, "tools/call", params={
            "name": "pc_shell_read", "arguments": {"job_id": JOB, "offset": offset, "length": length}})
        assert response.status_code == 200
        body_bytes = len(response.content)
        page = response.json()["result"]["structuredContent"]
        assert body_bytes <= REPLY_MAX_BYTES, (body_bytes, page.get("status"))
        if page["status"] == "running":
            continue
        assert page["status"] == "completed", page
        assert page["offset"] == offset and isinstance(page["next_offset"], int), page
        pieces.append(page["output"])
        offset = page["next_offset"]
        if page["eof"]:
            return pieces
    raise AssertionError("the stored copy did not end within MAX_REPLIES replies")


def test_the_admin_whole_copy_read_is_paged_inside_the_message_size(monkeypatch, gateway):
    world = _admin_world(monkeypatch, gateway.app, _file_text(120_000))
    assert len(world.raw) == WHOLE_COPY_BYTES
    pieces = _read_all_replies(gateway, length=WHOLE_COPY_BYTES)
    assert len(pieces) > 1, "one reply carried the whole copy"
    assert "".join(pieces) == world.text


@pytest.mark.parametrize("kind", ["korean", "escape_heavy"])
def test_joined_replies_equal_the_original_whatever_the_escaping(monkeypatch, gateway, kind):
    text = _file_text(40_000) if kind == "korean" else _escape_heavy_text(30_000)
    world = _admin_world(monkeypatch, gateway.app, text)
    pieces = _read_all_replies(gateway, length=len(world.raw))
    assert len(pieces) > 1
    assert "".join(pieces) == world.text
