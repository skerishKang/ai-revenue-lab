"""Exercise the shipped token/approval settings code without issuing real tokens."""
from pathlib import Path
import re
import shutil
import subprocess
from html.parser import HTMLParser

import pytest

import locale_bundle
from _support import settings_ui_source as sheets

HERE = Path(__file__).resolve().parent
NODE = shutil.which("node")


def test_mcp_settings_use_the_shared_dialog_and_accessible_controls():
    html = sheets.index_html()
    start = html.index('id="mcpGatewaySettings"')
    section = html[start:start + 4000]
    assert 'aria-labelledby="mcpGatewayTitle"' in section
    assert 'role="status" aria-live="polite"' in section
    assert '<form' not in section
    for name in ("Endpoint", "Name", "Device", "Token"):
        assert f'for="mcpGateway{name}"' in section
    assert './mcp-gateway-settings.js' in html
    assert './mcp-gateway-settings.css' in html
    assert 'aria-describedby="mcpGatewayTokenHelp"' in section
    assert 'mcp-settings-once' in section


def test_all_mcp_settings_copy_and_exact_operation_labels_are_localized():
    locale = locale_bundle.source()
    ko, en = locale.split('    en: {', 1)
    keys = set(re.findall(r'"(mcp-settings-[^"]+)":', ko))
    assert keys == set(re.findall(r'"(mcp-settings-[^"]+)":', en))
    source = sheets.mcp_settings_js()
    css = sheets.mcp_settings_css()
    html = sheets.index_html()
    used = set(re.findall(r'"(mcp-settings-[a-z-]+)"', source))
    used |= set(re.findall(r'data-locale-[\w-]+="(mcp-settings-[^"]+)"', html))
    classes = set(re.findall(r'\.(mcp-settings-[a-z-]+)', css))
    assert used - classes <= keys
    assert {"mcp-settings-content", "mcp-settings-source", "mcp-settings-destination", "mcp-settings-path"} <= keys


@pytest.mark.skipif(NODE is None, reason="node is required for the DOM harness")
def test_personal_tokens_and_exact_request_approvals_in_the_settings_module():
    result = subprocess.run(
        [NODE, str(HERE / "mcp_gateway_settings_harness.js"), str(sheets.static_path("mcp-gateway-settings.js"))],
        text=True, encoding="utf-8", capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "MCP_GATEWAY_SETTINGS=PASS" in result.stdout
    # #7168 added the grouped-AI-card checks (bundle render, revoke, empty,
    # failure and signed-out states, locale switch) to the same harness.
    assert result.stdout.count("MCP_GATEWAY_CHECK") == 23


def test_expiry_selection_has_expected_options_and_default():
    class ExpiryParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.inside = False
            self.options = []

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == "select" and attrs.get("id") == "mcpGatewayExpiry":
                self.inside = True
            elif self.inside and tag == "option":
                self.options.append((attrs.get("value"), "selected" in attrs))

        def handle_endtag(self, tag):
            if tag == "select" and self.inside:
                self.inside = False

    parser = ExpiryParser()
    parser.feed(sheets.index_html())
    assert parser.options == [("30", False), ("90", True), ("365", False)]
    assert 'for="mcpGatewayExpiry"' in sheets.index_html()
