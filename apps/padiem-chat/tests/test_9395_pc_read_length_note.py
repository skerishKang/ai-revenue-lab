"""#9395: pc_read 의 length 는 대략의 최대값이다 — 글자가 중간에서 잘리지 않도록 최대 3바이트를 더 돌려줄 수 있다."""
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS

from app.mcp_gateway_transport import _static_tool_definitions


def test_pc_read_description_says_length_is_approximate():
    for limits in (MEMBER_LIMITS, ADMIN_LIMITS):
        tools = {tool["name"]: tool for tool in _static_tool_definitions(file_limits=limits)}
        text = tools["pc_read"]["description"]
        assert "length 는 대략의 최대값이며, UTF-8 문자가 중간에서 잘리지 않게 최대 3바이트 더 돌려줄 수 있습니다." in text
        assert "한 번에 1,000,000바이트까지" in text
        assert "그림 파일은 이 응답 한도(256KiB) 밖입니다" in text
