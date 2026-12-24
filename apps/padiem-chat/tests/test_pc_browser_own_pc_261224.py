"""Own-PC pages through the connector tools: opened, remembered, and refused in plain words."""
import asyncio
import base64
import json

import pytest

from app.claw_pc_browser_command import browser_envelope, browser_step_op, pc_browser_command
from app.mcp_browser_context import load_browser_context, save_browser_context
from app.mcp_gateway_transport import _browser_tool_definitions
from test_mcp_browser_gateway_3782 import CONVERSATION, PRINCIPAL, History, LocalDiskR2, gateway, post  # noqa: F401

OWN = "http://127.0.0.1:9082/docs"


@pytest.mark.parametrize("url", [OWN, "http://localhost:3000/", "https://[::1]:8443/"])
def test_own_pc_step_is_built_and_recognized(url):
    command = pc_browser_command("browser_open", arguments={"url": url})
    assert browser_step_op("pc_browser:browser_open:ref1", command) == "browser_open"
    literal = command.split("FromBase64String('", 1)[1].split("'", 1)[0]
    assert json.loads(base64.b64decode(literal))["arguments"] == {"url": url}
    assert browser_envelope("browser_read", page_url=url)["url"] == url


def test_own_pc_page_is_remembered_for_the_next_call(tmp_path):
    async def scenario():
        history = History(LocalDiskR2(tmp_path))
        assert await save_browser_context(history, PRINCIPAL, url=OWN, conversation_id=CONVERSATION)
        assert (await load_browser_context(history, PRINCIPAL))["url"] == OWN
    asyncio.run(scenario())


def test_open_tool_accepts_an_own_pc_page_and_says_so(gateway):
    response = post(gateway, "tools/call", params={"name": "pc_browser_open", "arguments": {"url": OWN}})
    assert response.json()["result"]["isError"] is False
    assert gateway.calls[0][1:3] == ("pc_browser_open", {"url": OWN})
    description = _browser_tool_definitions()[0]["description"]
    assert "localhost" in description and "공유기" in description


@pytest.mark.parametrize("url", ["http://192.168.0.1/", "file:///C:/x.html", "http://u:p@localhost/", "http://127.1/"])
def test_refused_address_is_explained(gateway, url):
    error = post(gateway, "tools/call", params={
        "name": "pc_browser_open", "arguments": {"url": url}}).json()["error"]
    assert error["code"] == -32602 and "이 PC 안 주소(localhost, 127.0.0.1, ::1)" in error["message"]
    assert not gateway.calls


@pytest.mark.parametrize("name,arguments", [
    ("pc_browser_open", {}), ("pc_browser_open", {"url": OWN, "cookie": "x"}), ("pc_browser_act", {"action": "click"}),
])
def test_other_invalid_calls_keep_the_general_refusal(gateway, name, arguments):
    error = post(gateway, "tools/call", params={"name": name, "arguments": arguments}).json()["error"]
    assert error["message"] == "Unknown tool or invalid arguments"
