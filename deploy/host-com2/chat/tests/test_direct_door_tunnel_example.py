"""The direct door tunnel rule reaches only the second listener, for named paths.

A hostname that does not pass the front must not become a second way into the
whole app: its rule ends on the door port, never on the port the front calls, and
carries an anchored path expression. Anything else falls to the final 404.

No file here is installed by this repository and nothing contacts Cloudflare.
"""
import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
EXAMPLE = HERE / "cloudflared-chat-direct-door.example.yml"
ORIGIN_EXAMPLE = HERE / "cloudflared-chat-com2.example.yml"
ENV_EXAMPLE = HERE / ".env.example"
FRONT_PORT = "8798"
DOOR_SERVICE = "http://127.0.0.1:8805"


def rules(path):
    """The flat ingress list of one example: one dict per rule, values unquoted."""
    entries, current, inside = [], None, False
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.strip() == "ingress:":
            inside = True
            continue
        if not inside:
            continue
        body = line.strip()
        if body.startswith("- "):
            current = {}
            entries.append(current)
            body = body[2:]
        key, _, value = body.partition(":")
        current[key.strip()] = value.strip().strip("'\"")
    return entries


class DirectDoorTunnelExample(unittest.TestCase):
    def test_every_named_host_ends_on_the_door_and_never_on_the_front_port(self):
        entries = rules(EXAMPLE)
        named = [entry for entry in entries if "hostname" in entry]
        self.assertEqual([entry["hostname"] for entry in named], ["mcp.padiem.net"])
        for entry in named:
            self.assertEqual(entry["service"], DOOR_SERVICE)
            self.assertNotIn(FRONT_PORT, entry["service"])

    def test_every_named_host_carries_an_anchored_path_expression(self):
        for entry in rules(EXAMPLE):
            if "hostname" not in entry:
                continue
            expression = entry.get("path", "")
            self.assertTrue(expression.startswith("^/") and expression.endswith("$"), expression)
            pattern = re.compile(expression)
            for refused in ("/", "/health", "/api/chat", "/oauth/authorize",
                            "/api/mcp/", "/api/mcp/extra/path", "/api/mcp/Upper",
                            "/api/mcp/has_underscore", "/api/mcp/" + "a" * 33, "/x/api/mcp",
                            "/api/account/mcp/tokens", "/internal/store",
                            "/api/pc/helper/connect/extra", "/api/pc/helper", "/api/pc/pairings/claim",
                            "/api/pc/helper/jobs/take/extra", "/api/pc/helper/jobs", "/api/pc/helper/jobs/give",
                            "/api/claw/connector/mesh-reads/helper-report"):
                self.assertIsNone(pattern.search(refused), refused)
            # One alias word after the MCP path, and its document, reach the door.
            for admitted in ("/api/mcp", "/api/mcp/alpha-1",
                             "/.well-known/oauth-protected-resource/api/mcp/alpha-1"):
                self.assertIsNotNone(pattern.search(admitted), admitted)

    def test_everything_else_falls_to_the_final_404(self):
        entries = rules(EXAMPLE)
        self.assertEqual(entries[-1].get("service"), "http_status:404")
        self.assertNotIn("hostname", entries[-1])

    def test_the_front_origin_example_keeps_its_port_and_names_no_door_host(self):
        origin = ORIGIN_EXAMPLE.read_text(encoding="utf-8")
        self.assertIn("http://127.0.0.1:" + FRONT_PORT, origin)
        self.assertNotIn("mcp.padiem.net", origin)
        self.assertNotIn(DOOR_SERVICE, origin)

    def test_the_environment_example_names_the_door_and_leaves_it_off(self):
        lines = ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
        for name in ("PADIEM_CHAT_DIRECT_DOOR_PORT", "PADIEM_MCP_CONNECTOR_BASE_URL",
                     "PADIEM_MCP_CONNECTOR_ISSUER"):
            self.assertIn(name + "=", lines)


if __name__ == "__main__":
    unittest.main()
