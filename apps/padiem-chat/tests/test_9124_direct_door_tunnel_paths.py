"""#9124 - the tunnel rule for the connector host lets through exactly what the app answers.

The rule and the app are two halves of one door: a path the rule admits and the app
refuses is noise, and a path the app answers and the rule drops is an outage. This
reads the example rule and compares it with the app's own list.

An alias address is one lowercase word after the MCP path and its document: the rule
admits those two shapes and nothing else, the way the app does.
"""
from __future__ import annotations

import re
from pathlib import Path

from app.mcp_connector_address import ConnectorAddress
from app.mcp_oauth_metadata import MCP_RESOURCE_PATH, PROTECTED_RESOURCE_METADATA_RESOURCE_PATH
from app.pc_helper_door import PC_HELPER_CONNECT_PATH
from app.pc_helper_jobs import PC_HELPER_JOBS_TAKE_PATH

EXAMPLE = (Path(__file__).resolve().parents[3] / "deploy" / "host-com2" / "chat"
           / "cloudflared-chat-direct-door.example.yml")
DOOR_PORT = 8805
ALIAS = "alpha-1"


def test_the_tunnel_example_names_exactly_the_paths_the_app_answers():
    lines = EXAMPLE.read_text(encoding="utf-8").splitlines()
    (expression,) = [line.split(":", 1)[1].strip().strip("'") for line in lines
                     if line.strip().startswith("path:")]
    assert "service: http://127.0.0.1:%d" % DOOR_PORT in [line.strip() for line in lines]
    answered = ConnectorAddress("https://mcp.padiem.test", True).paths() | {
        PC_HELPER_CONNECT_PATH, PC_HELPER_JOBS_TAKE_PATH}
    # The alias forms of the two MCP paths are answered by the app as well.
    answered |= {MCP_RESOURCE_PATH + "/" + ALIAS,
                 PROTECTED_RESOURCE_METADATA_RESOURCE_PATH + "/" + ALIAS}
    resource_document = "/.well-known/oauth-protected-resource"
    server_document = "/.well-known/oauth-authorization-server"
    probes = set(answered) | {"/", "/health", "/api/chat", "/oauth/authorize", "/api/mcp/",
                              "/api/mcp/Upper", "/api/mcp/has_underscore",
                              "/api/mcp/" + ALIAS + "/extra", "/api/mcp/" + "a" * 33,
                              server_document + "/api/mcp",
                              resource_document + "/x", "/oauth/tokens",
                              PC_HELPER_CONNECT_PATH + "/x", "/api/pc/helper",
                              PC_HELPER_JOBS_TAKE_PATH + "/x", "/api/pc/helper/jobs", "/api/pc/helper/jobs/give",
                              "/api/pc/pairings/claim"}
    assert {path for path in probes if re.search(expression, path)} == set(answered)
