"""#45: final MCP image gate uses verified grade; no test-to-test imports."""
from __future__ import annotations

import base64

import pytest

from _support.mcp_gateway_transport import gateway, post  # noqa: F401
from app import member_grade_access


@pytest.mark.parametrize("grade,allowed", [
    (True, True),   # verified administrator does not hit our final 300 KB cap
    (False, False), # ordinary member has the original cap
    (None, False),  # unreadable authority fails closed to member
])
def test_final_mcp_image_cap_is_verified_grade_only(gateway, monkeypatch, grade, allowed):
    member_grade_access._PC_TOOL_LIMITS_CACHE.clear()

    async def authority(_request, _user_id):
        if grade is None:
            raise RuntimeError("authority lookup unavailable")
        return grade

    monkeypatch.setattr(member_grade_access, "is_model_admin", authority)
    encoded = base64.b64encode(b"x" * 300001).decode("ascii")

    async def pc_result(*_args, **_kwargs):
        return {
            "status": "completed", "content": "image",
            "_pc_image": {
                "type": "image", "mimeType": "image/png", "data": encoded,
                "original_bytes": 300001, "result_bytes": 300001,
            },
        }

    gateway.app.state.mcp_gateway_executor = pc_result
    result = post(gateway, "tools/call", params={
        "name": "pc_read", "arguments": {"path": "picture.png"},
    }).json()["result"]
    assert result["isError"] is not allowed
    images = [block for block in result["content"] if block["type"] == "image"]
    assert (len(images) == 1) is allowed
    if allowed:
        assert images[0]["data"] == encoded
    else:
        assert result["structuredContent"]["code"] == "pc_image_size_limit_exceeded"
    assert encoded not in str(result["structuredContent"])
