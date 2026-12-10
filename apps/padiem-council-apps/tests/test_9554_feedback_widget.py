"""#9554: the council feedback widget runs shipped JS against a fake DOM.

Open -> type -> submit must POST the public contract (site/body/screen/
rendered_at/honeypot) and close on 201; a filled honeypot must not send.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"
WIDGET = STATIC / "site-feedback.js"

HARNESS = r"""
const fs = require("fs");
class El {
  constructor(tag) {
    this.tagName = tag.toUpperCase(); this.children = []; this.listeners = {};
    this.attrs = {}; this.style = {}; this.value = ""; this.hidden = false;
    this.disabled = false; this.textContent = ""; this.className = "";
  }
  appendChild(c) { this.children.push(c); return c; }
  addEventListener(t, f) { (this.listeners[t] ||= []).push(f); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k]; }
  focus() {}
  all(out = []) { out.push(this); for (const c of this.children) c.all(out); return out; }
  fire(t, ev = {}) { for (const f of this.listeners[t] || []) f(ev); }
}
const bodyEl = new El("body");
global.document = {
  body: bodyEl,
  createElement: (tag) => new El(tag),
};
global.location = { origin: "https://chat.padiem.net", pathname: "/apps/council/" };
global.window = { innerWidth: 390, innerHeight: 844 };
const fetches = [];
global.fetch = async (url, init) => {
  fetches.push({ url, init });
  return { status: 201, json: async () => ({ ok: true }) };
};
eval(fs.readFileSync(process.argv[2], "utf8"));
(async () => {
  const els = bodyEl.all();
  const open = els.find((e) => e.textContent === "의견 보내기");
  const panel = els.find((e) => e.attrs.role === "dialog");
  const area = els.find((e) => e.tagName === "TEXTAREA");
  const trap = els.find((e) => e.name === "website");
  const send = els.find((e) => e.type === "submit");
  const results = {};
  open.fire("click");
  results.opened = panel.hidden === false;
  area.value = "의원 도구 의견 9554";
  send.fire("click");
  panel.fire("submit", { preventDefault() {} });
  await new Promise((r) => setTimeout(r, 10));
  results.fetchCount = fetches.length;
  if (fetches.length) {
    results.url = fetches[0].url;
    results.payload = JSON.parse(fetches[0].init.body);
    results.renderedType = typeof results.payload.rendered_at;
  }
  results.closedAfter201 = panel.hidden === true && area.value === "";
  trap.value = "spam";
  area.value = "다시 보냅니다";
  panel.fire("submit", { preventDefault() {} });
  await new Promise((r) => setTimeout(r, 10));
  results.fetchCountAfterHoneypot = fetches.length;
  console.log(JSON.stringify(results));
})();
"""


def _run_widget(tmp_path):
    harness = tmp_path / "widget_harness.js"
    harness.write_text(HARNESS, encoding="utf-8")
    completed = subprocess.run(
        ["node", str(harness), str(WIDGET)],
        capture_output=True, text=True, timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed in this lane")
def test_council_widget_posts_public_contract_and_honeypot_blocks(tmp_path):
    seen = _run_widget(tmp_path)
    assert seen["opened"] is True
    assert seen["fetchCount"] == 1
    assert seen["url"].endswith("/api/site-feedback")
    payload = seen["payload"]
    assert payload["site"] == "council"
    assert payload["body"] == "의원 도구 의견 9554"
    assert payload["screen"]["url"] == "https://chat.padiem.net/apps/council/"
    assert payload["screen"]["width"] == 390
    assert payload["honeypot"] == ""
    assert seen["renderedType"] == "number"
    assert seen["closedAfter201"] is True
    assert seen["fetchCountAfterHoneypot"] == 1
