"""#9554: after a 201 the confirmation and receipt stay visible outside the panel.

The council feedback widget used to put "의견을 보냈습니다. 감사합니다." inside
the panel and close the panel in the same tick. The shipped widget now shows a
dismissible, auto-hiding live-region toast with the message and the sf_… id
from the response. Failures keep the panel open with the existing error copy.
Locale copy is read through globalThis.__padiemLocale with Korean/English
fallbacks.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
APP_ROOT = TESTS.parent
REPO_ROOT = APP_ROOT.parents[1]
WIDGET = APP_ROOT / "static" / "site-feedback.js"
LOCALE_GROUP = REPO_ROOT / "apps" / "padiem-chat" / "static" / "locale-feedback-news.js"

HARNESS = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const widgetPath = process.argv[2];
const localePath = process.argv[3];
const widgetSource = fs.readFileSync(widgetPath, "utf8");

const localeContext = { window: {} };
vm.runInNewContext(fs.readFileSync(localePath, "utf8"), localeContext);
const group = localeContext.window.PadiemLocaleGroups["feedback-news"];
assert.ok(group && group.ko && group.en, "feedback-news locale group is missing");
const labels = { ko: group.ko, en: group.en };
const ID = "sf_0123456789abcdef0123456789abcdef";

class El {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.children = [];
    this.listeners = {};
    this.attrs = {};
    this.value = "";
    this.hidden = false;
    this.disabled = false;
    this.textContent = "";
    this.className = "";
    this.name = "";
    this.type = "";
  }
  appendChild(child) { this.children.push(child); child.parent = this; return child; }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  setAttribute(key, value) { this.attrs[key] = String(value); }
  getAttribute(key) { return this.attrs[key]; }
  focus() {}
  all(out = []) { out.push(this); for (const child of this.children) child.all(out); return out; }
  fire(type, event = {}) { for (const fn of this.listeners[type] || []) fn(event); }
}
const hasClass = (el, name) => String(el.className || "").split(/\s+/).includes(name);

function makeLocale(lang) {
  return {
    text(key, variables) {
      let value = labels[lang][key] ?? key;
      if (variables && typeof variables === "object") {
        for (const [name, replacement] of Object.entries(variables)) {
          value = value.replaceAll("{" + name + "}", String(replacement));
        }
      }
      return value;
    },
  };
}

function okResponse(id = ID) {
  return { status: 201, json: async () => ({ ok: true, feedback: { id } }) };
}

function runWidget({ locale, lang = "ko", responder } = {}) {
  const bodyEl = new El("body");
  const timers = new Map();
  let nextTimer = 1;
  const context = {
    document: {
      body: bodyEl,
      documentElement: { lang },
      createElement: (tag) => new El(tag),
    },
    location: { origin: "https://chat.padiem.net", pathname: "/apps/council/" },
    window: { innerWidth: 390, innerHeight: 844 },
    setTimeout: (fn, ms) => { const id = nextTimer++; timers.set(id, { fn, ms }); return id; },
    clearTimeout: (id) => { timers.delete(id); },
    console,
  };
  if (locale) context.__padiemLocale = locale;
  context.globalThis = context;
  const fetches = [];
  context.fetch = async (url, init) => {
    fetches.push({ url, init });
    return responder ? responder(url, init) : okResponse();
  };
  vm.runInNewContext(widgetSource, context, { filename: widgetPath });
  const els = bodyEl.all();
  const open = els.find((e) => e.textContent === "의견 보내기");
  const panel = els.find((e) => e.attrs.role === "dialog");
  const area = els.find((e) => e.tagName === "TEXTAREA");
  const send = els.find((e) => e.type === "submit");
  const status = panel.all().find((e) => e.attrs.role === "status");
  const toast = els.find((e) => hasClass(e, "pf-cfb-toast"));
  assert.ok(open && panel && area && send && status, "widget base elements are missing");
  assert.ok(toast, "feedback sent toast was not created");
  const insideToast = toast.all();
  const live = insideToast.find((e) => e.attrs.role === "status");
  const message = insideToast.find((e) => hasClass(e, "pf-cfb-toast-message"));
  const receipt = insideToast.find((e) => hasClass(e, "pf-cfb-toast-receipt"));
  const close = insideToast.find((e) => hasClass(e, "pf-cfb-toast-close"));
  assert.ok(live && message && receipt && close, "toast parts are missing");
  return { bodyEl, els, timers, fetches, open, panel, area, send, status, toast, live, message, receipt, close };
}

async function submit(widget, text = "의견을 보냅니다") {
  widget.open.fire("click");
  widget.area.value = text;
  widget.panel.fire("submit", { preventDefault() {} });
  await new Promise((resolve) => setTimeout(resolve, 15));
}

(async () => {
  // 1. Korean fallback: panel closes, toast stays visible with message, receipt and live region.
  {
    const w = runWidget();
    await submit(w);
    assert.equal(w.fetches.length, 1);
    assert.equal(w.fetches[0].url, "https://chat.padiem.net/api/site-feedback");
    assert.equal(w.panel.hidden, true, "panel must close after 201");
    assert.equal(w.open.hidden, false, "reopen button must come back after 201");
    assert.equal(w.area.value, "", "textarea must be cleared after 201");
    assert.equal(w.toast.hidden, false, "toast must stay visible after the panel closes");
    assert.equal(w.message.textContent, "의견을 보냈습니다. 감사합니다.");
    assert.equal(w.receipt.textContent, "접수 번호: " + ID);
    assert.equal(w.receipt.hidden, false);
    assert.equal(w.close.textContent, "닫기");
    assert.equal(w.live.attrs.role, "status");
    assert.equal(w.live.attrs["aria-live"], "polite");
    assert.equal(w.live.attrs["aria-atomic"], "true");
    assert.equal(w.timers.size, 1, "toast must arm one auto-hide timer");
    const [timer] = [...w.timers.values()];
    assert.ok(timer.ms >= 3000 && timer.ms <= 10000, "toast visible time should be a few seconds: " + timer.ms);
    // Dismiss button clears the timer and hides the toast.
    w.close.fire("click");
    assert.equal(w.toast.hidden, true, "close button must dismiss the toast");
    assert.equal(w.timers.size, 0, "dismiss must clear the auto-hide timer");
  }

  // 2. Auto-hide fires after the delay.
  {
    const w = runWidget();
    await submit(w);
    const [timer] = [...w.timers.values()];
    assert.equal(w.toast.hidden, false);
    timer.fn();
    assert.equal(w.toast.hidden, true, "toast must auto-hide when its timer fires");
  }

  // 3. Reopening the panel steps the toast aside so it never covers the form.
  {
    const w = runWidget();
    await submit(w);
    assert.equal(w.toast.hidden, false);
    w.open.fire("click");
    assert.equal(w.toast.hidden, true, "opening the panel must dismiss the toast");
    assert.equal(w.panel.hidden, false);
  }

  // 4. Real locale groups: Korean and English copy, including variables.
  {
    const w = runWidget({ locale: makeLocale("ko") });
    await submit(w);
    assert.equal(w.message.textContent, "의견을 보냈습니다. 감사합니다.");
    assert.equal(w.receipt.textContent, "접수 번호: " + ID);
    assert.equal(w.close.textContent, "닫기");
  }
  {
    const w = runWidget({ locale: makeLocale("en") });
    await submit(w);
    assert.equal(w.message.textContent, "Your feedback has been sent. Thank you.");
    assert.equal(w.receipt.textContent, "Reference: " + ID);
    assert.equal(w.close.textContent, "Close");
  }

  // 5. No locale / unknown-key host locale falls back to screen language, never the raw key.
  {
    const w = runWidget({ lang: "en" });
    await submit(w);
    assert.equal(w.message.textContent, "Your feedback has been sent. Thank you.");
    assert.equal(w.receipt.textContent, "Reference: " + ID);
    assert.equal(w.close.textContent, "Close");
  }
  {
    // council-app.js installs a PC-only __padiemLocale whose text() returns the key.
    const w = runWidget({ lang: "ko", locale: { text: (key) => key } });
    await submit(w);
    assert.equal(w.message.textContent, "의견을 보냈습니다. 감사합니다.");
    assert.equal(w.receipt.textContent, "접수 번호: " + ID);
    assert.equal(w.close.textContent, "닫기");
  }

  // 6. Failure keeps the panel open with the existing copy and sends no toast.
  {
    const failures = [
      { status: 400, body: { ok: false }, expected: "보내지 못했습니다. 잠시 후 다시 시도해 주세요." },
      { status: 429, body: { ok: false }, expected: "오늘은 더 이상 보낼 수 없습니다. 내일 다시 시도해 주세요." },
      { status: 500, body: { ok: false }, expected: "보내지 못했습니다. 잠시 후 다시 시도해 주세요." },
      { throw: true, expected: "보내지 못했습니다. 잠시 후 다시 시도해 주세요." },
    ];
    for (const item of failures) {
      const responder = () => {
        if (item.throw) throw new TypeError("Failed to fetch");
        return { status: item.status, json: async () => item.body };
      };
      const w = runWidget({ responder });
      await submit(w, "지워지면 안 되는 의견");
      assert.equal(w.fetches.length, 1);
      assert.equal(w.panel.hidden, false, "failure must keep the panel open: " + JSON.stringify(item));
      assert.equal(w.open.hidden, true, "reopen button must stay hidden while the panel stays open");
      assert.equal(w.toast.hidden, true, "failure must not show the sent toast");
      assert.equal(w.area.value, "지워지면 안 되는 의견", "failure must keep the typed text");
      assert.equal(w.status.textContent, item.expected);
      assert.equal(w.send.disabled, false, "send button must be usable again after failure");
      assert.equal(w.timers.size, 0, "failure must not arm a toast timer");
    }
  }

  console.log("SITE_FEEDBACK_TOAST=PASS");
})().catch((error) => { console.error(error); process.exit(1); });
"""


def test_locale_group_has_sent_and_receipt_copy_in_korean_and_english():
    source = LOCALE_GROUP.read_text(encoding="utf-8")
    assert '"site-feedback-sent": "의견을 보냈습니다. 감사합니다."' in source
    assert '"site-feedback-receipt": "접수 번호: {id}"' in source
    assert '"site-feedback-dismiss": "닫기"' in source
    assert '"site-feedback-sent": "Your feedback has been sent. Thank you."' in source
    assert '"site-feedback-receipt": "Reference: {id}"' in source
    assert '"site-feedback-dismiss": "Close"' in source


def test_widget_reads_locale_through_global_this_and_announces_with_aria_live():
    source = WIDGET.read_text(encoding="utf-8")
    for key in ("site-feedback-sent", "site-feedback-receipt", "site-feedback-dismiss"):
        assert f'globalThis.__padiemLocale?.text?.("{key}"' in source
    assert "window.__padiemLocale" not in source
    assert 'setAttribute("aria-live", "polite")' in source
    assert 'setAttribute("role", "status")' in source


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed in this lane")
def test_widget_toast_success_failure_locale_and_timer_under_node(tmp_path):
    harness = tmp_path / "feedback_toast_harness.js"
    harness.write_text(HARNESS, encoding="utf-8")
    completed = subprocess.run(
        ["node", str(harness), str(WIDGET), str(LOCALE_GROUP)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "SITE_FEEDBACK_TOAST=PASS" in completed.stdout
    assert "FAIL" not in completed.stdout
