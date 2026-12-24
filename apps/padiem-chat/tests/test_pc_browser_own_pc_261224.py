"""Own-PC pages in the browser step the PC receives and in the open tool's own words."""
import base64
import json

import pytest

from app.claw_pc_browser_command import (
    browser_address_refusal, browser_envelope, browser_step_op, pc_browser_command,
)
from app.mcp_gateway_transport import _browser_tool_definitions


@pytest.mark.parametrize("url", ["http://127.0.0.1:9082/docs", "http://localhost:3000/", "https://[::1]:8443/"])
def test_own_pc_step_is_built_and_recognized(url):
    command = pc_browser_command("browser_open", arguments={"url": url})
    assert browser_step_op("pc_browser:browser_open:ref1", command) == "browser_open"
    literal = command.split("FromBase64String('", 1)[1].split("'", 1)[0]
    assert json.loads(base64.b64decode(literal))["arguments"] == {"url": url}
    assert browser_envelope("browser_read", page_url=url)["url"] == url
    assert browser_address_refusal("pc_browser_open", {"url": url, "device": "PC"}) is None


def test_open_tool_says_which_addresses_it_opens():
    description = _browser_tool_definitions()[0]["description"]
    assert "localhost" in description and "공유기" in description
