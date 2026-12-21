"""Regression: automation authority status and available rule controls (#8872)."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from _support import theme_sheets

STATIC = Path(__file__).resolve().parents[1] / "static"
MODULE = STATIC / "chat-automation-module.js"

NODE_CHECK = r"""
const assert = require("node:assert/strict");
global.window = {};
class El {
  constructor(tag = "div") {
    this.tag = tag;
    this.children = [];
    this.dataset = {};
    this.attributes = {};
    this.hidden = false;
  }
  append(...items) { this.children.push(...items); }
  appendChild(item) { this.children.push(item); }
  replaceChildren(...items) { this.children = [...items]; }
  setAttribute(key, value) { this.attributes[key] = String(value); }
  addEventListener() {}
  focus() {}
}
const nodes = new Map();
global.document = {
  createElement: tag => new El(tag),
  getElementById: id => {
    if (!nodes.has(id)) nodes.set(id, new El());
    return nodes.get(id);
  },
};
require(process.argv[1]);
const list = new El();
const deps = {
  clawAutomationList: list,
  clawAutomation: new El(),
  authState: {authenticated: true},
  uiT: key => key,
};
const api = window.PadiemChatAutomationModule.create(deps);
const base = {
  rule_id: "r1", name: "Morning", enabled: true,
  schedule_expression: "0 9 * * *", schedule_timezone: "Asia/Seoul",
  target_source: "memory", output_type: "alert",
};
const marker = (row, key) =>
  row.children.find(n => n.dataset && n.dataset.localeKey === key);
const action = (row, key) =>
  row.children.find(n => n.dataset && n.dataset[key] === "r1");
const result = {};
api.renderClawAutomationRules([{
  ...base, authority_status: "canonical", background_eligible: true,
}]);
result.canonicalNoStoppedNotice = !marker(list.children[0], "automation-rule-quarantined");
result.canonicalHasActions = !!action(list.children[0], "ruleToggleRuleId")
  && !!action(list.children[0], "ruleEditRuleId");
const toggle = action(list.children[0], "ruleToggleRuleId");
result.switchReflectsStoredState = toggle?.attributes.role === "switch"
  && toggle?.attributes["aria-checked"] === "true";
api.renderClawAutomationRules([{
  ...base, authority_status: "legacy_quarantined", background_eligible: false,
}]);
result.legacyOnlyHasWarning = !!marker(list.children[0], "automation-rule-quarantined")
  && !action(list.children[0], "ruleToggleRuleId")
  && !action(list.children[0], "ruleEditRuleId");
api.renderClawAutomationRules([base]);
result.missingAuthorityNeverCalledStopped = !marker(
  list.children[0], "automation-rule-quarantined");
result.missingAuthorityNotActionable = !action(list.children[0], "ruleToggleRuleId")
  && !action(list.children[0], "ruleEditRuleId");
global.fetch = async () => ({
  ok: true, status: 200,
  json: async () => ({ok: true, rules: [base]}),
});
api.loadClawAutomationRules().then(() => {
  result.invalidResponseFailsClosed =
    nodes.get("clawAutomationError").hidden === false
    && list.children.length === 0;
  process.stdout.write(JSON.stringify(result));
}).catch(err => { process.stderr.write(String(err)); process.exit(1); });
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js unavailable")
def test_automation_authority_is_truthful_and_actions_are_safe() -> None:
    process = subprocess.run(
        ["node", "-e", NODE_CHECK, str(MODULE)],
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=30,
        check=True,
    )
    checks = json.loads(process.stdout)
    assert all(checks.values()), checks


def test_authority_badge_uses_existing_theme_danger_token() -> None:
    badges = [
        rule for rule in theme_sheets.rules("claw-focus-layout.css")
        if rule.selector.strip() == (
            '.app-shell[data-state="automation"] '
            '#clawAutomation .claw-automation-quarantine'
        )
    ]
    assert len(badges) == 1
    assert any(
        decl.prop == "color" and decl.value.strip() == "var(--danger)"
        and not decl.important
        for decl in badges[0].decls
    )


@pytest.fixture(scope="module")
def local_automation_page():
    import http.server
    import threading

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(STATIC), **kwargs)

        def log_message(self, *_args):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{server.server_address[1]}/index.html"
        server.shutdown()


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("theme", ["light", "dark", "padiem-glass", "cinematic", "padiem-home"])
def test_automation_control_layout_in_real_browser(
    local_automation_page: str, width: int, theme: str
) -> None:
    # Optional browser dependency; never block non-browser CI collection.
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        pytest.skip("Playwright is not installed in this job")

    auth = {
        "ok": True, "ready": True, "authenticated": True,
        "user": {"name": "Test"}, "history_ready": True,
        "project_files_ready": True,
    }
    base = {
        "rule_id": "r1", "name": "Scheduled report", "enabled": True,
        "schedule_expression": "0 9 * * *",
        "schedule_timezone": "Asia/Seoul",
        "target_source": "memory", "output_type": "alert",
    }
    rules = {"ok": True, "rules": [
        {**base, "authority_status": "canonical", "background_eligible": True},
        {**base, "rule_id": "r2", "name": "Legacy report", "enabled": False,
         "authority_status": "legacy_quarantined", "background_eligible": False},
    ]}
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            if "Executable doesn't exist" in str(exc) or "playwright install" in str(exc):
                pytest.skip("Playwright browser is not installed in this job")
            raise
        page = browser.new_page(
            viewport={"width": width, "height": 920},
            reduced_motion="reduce",
        )
        try:
            page.route(
                "**/api/auth/status",
                lambda r: r.fulfill(status=200, content_type="application/json",
                                    body=json.dumps(auth)),
            )
            page.route(
                "**/api/claw/automation/rules",
                lambda r: r.fulfill(status=200, content_type="application/json",
                                    body=json.dumps(rules)),
            )
            page.goto(local_automation_page, wait_until="domcontentloaded")
            page.wait_for_timeout(750)
            page.evaluate(
                "() => document.getElementById('automationNavButton').click()"
            )
            page.locator('#clawAutomationList [data-rule-id="r1"]').wait_for()
            page.evaluate("(theme) => document.documentElement.dataset.theme = theme", theme)
            # The entrance rise animates an ancestor transform; its floating-point
            # bounding rect can round a 44px control to 43.99998 on loaded runners.
            # Wait for the resting layout before measuring it.
            page.wait_for_function(
                "() => document.getAnimations().every((a) => a.playState === 'finished')"
            )

            layout = page.evaluate("""() => {
              const one = document.querySelector('#clawAutomationList [data-rule-id="r1"]');
              const two = document.querySelector('#clawAutomationList [data-rule-id="r2"]');
              const toggle = one.querySelector('[data-rule-toggle-rule-id]');
              const edit = one.querySelector('[data-rule-edit-rule-id]');
              const badge = two.querySelector('.claw-automation-quarantine');
              const title = two.querySelector('strong');
              const meta = two.querySelector('small:not(.claw-automation-quarantine)');
              const ownMeta = one.querySelector('small:not(.claw-automation-quarantine)');
              const r = node => node.getBoundingClientRect();
              const overlaps = (a, b) => a.left < b.right - 1 &&
                a.right > b.left + 1 && a.top < b.bottom - 1 &&
                a.bottom > b.top + 1;
              return {
                toggleWidth: r(toggle).width, toggleHeight: r(toggle).height,
                editWidth: r(edit).width, editHeight: r(edit).height,
                switchRole: toggle.getAttribute('role'),
                switchChecked: toggle.getAttribute('aria-checked'),
                badgeVisible: r(badge).height > 0,
                actionsRight: r(toggle).left >= r(one.querySelector('strong')).right - 1
                  && r(edit).left > r(toggle).left,
                actionsAboveMeta: r(toggle).bottom <= r(ownMeta).top + 1
                  && r(edit).bottom <= r(ownMeta).top + 1,
                actionsOverlap: overlaps(r(toggle), r(edit)),
                badgeTitleOverlap: overlaps(r(badge), r(title)),
                badgeMetaOverlap: overlaps(r(badge), r(meta)),
                rowOverflow: r(one).right > window.innerWidth + 1 ||
                  r(two).right > window.innerWidth + 1
              };
            }""")
            assert layout["toggleWidth"] >= 44, (width, theme, layout)
            assert layout["toggleHeight"] >= 44, (width, theme, layout)
            assert layout["editWidth"] >= 44, (width, theme, layout)
            assert layout["editHeight"] >= 44, (width, theme, layout)
            assert layout["switchRole"] == "switch", layout
            assert layout["switchChecked"] == "true", layout
            assert layout["badgeVisible"], layout
            assert layout["actionsRight"], (width, theme, layout)
            assert layout["actionsAboveMeta"], (width, theme, layout)
            assert not layout["actionsOverlap"], (width, theme, layout)
            assert not layout["badgeTitleOverlap"], (width, theme, layout)
            assert not layout["badgeMetaOverlap"], (width, theme, layout)
            assert not layout["rowOverflow"], (width, theme, layout)
        finally:
            browser.close()
