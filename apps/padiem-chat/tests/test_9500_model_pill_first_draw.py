"""#9500 the model pill names a tier only after the server verified one.

The reload used to paint the boot default (a grade the server had not confirmed
for this account) and replace it a moment later - the reported flash. These
cases replay the real load order against the shipped module with a behaviour
harness: the pill starts as a neutral placeholder, stays nameless while the
server answers are pending, draws the verified tier exactly once, and falls to
the guest default when verification fails or never answers (fail-closed, the
deadline keeps a hung answer from holding the placeholder forever).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CAPABILITIES = ROOT / "static" / "product-capabilities.js"
BYOK_ONE_SCREEN = ROOT / "static" / "byok-one-screen.js"
GATE = ROOT / "static" / "tier-label-gate.js"

# The verified label per account shape, in the shipped Korean copy.
KO_LABEL = {
    "admin": "Padiem 관리자",
    "max": "Padiem Max",
    "free": "Padiem Free",
}
ARIA_LABEL = "AI 등급"

HARNESS = r"""
const fs = require("fs");
const vm = require("vm");

const CAPABILITIES = process.env.HARNESS_CAPABILITIES;
const BYOK_ONE_SCREEN = process.env.HARNESS_BYOK_ONE_SCREEN;
const GATE = process.env.HARNESS_GATE;

function makeEl(tag) {
  const el = {
    tagName: String(tag || "div").toUpperCase(),
    children: [], listeners: {}, dataset: {}, style: {}, className: "",
    textContent: "", hidden: false, disabled: false, id: "",
    classList: { add() {}, remove() {}, contains() { return false; } },
  };
  el.setAttribute = (k, v) => {
    el[k] = String(v);
    if (k.startsWith("data-")) {
      el.dataset[k.slice(5).replace(/-(\w)/g, (m, c) => c.toUpperCase())] = String(v);
    }
  };
  el.getAttribute = (k) => (k in el ? el[k] : null);
  el.removeAttribute = (k) => { delete el[k]; };
  el.appendChild = (c) => { el.children.push(c); c.parentNode = el; return c; };
  el.append = (...cs) => cs.forEach((c) => el.appendChild(c));
  el.removeChild = (c) => { el.children = el.children.filter((x) => x !== c); };
  el.contains = () => false;
  el.closest = () => null;
  el.addEventListener = (t, fn) => { (el.listeners[t] = el.listeners[t] || []).push(fn); };
  el.removeEventListener = () => {};
  el.querySelector = (sel) => el.querySelectorAll(sel)[0] || null;
  el.querySelectorAll = (sel) => {
    const out = [];
    const walk = (node) => {
      node.children.forEach((child) => {
        if (matches(child, sel)) out.push(child);
        walk(child);
      });
    };
    walk(el);
    return out;
  };
  el.focus = () => {};
  el.blur = () => {};
  el.click = () => (el.listeners.click || []).forEach((fn) => fn({ preventDefault() {}, target: el, key: "" }));
  return el;
}

function matches(el, sel) {
  const s = String(sel || "").trim();
  if (!s) return false;
  if (s.startsWith("[")) {
    const m = /^\[data-([a-zA-Z0-9-]+)\]$/.exec(s);
    if (!m) return false;
    const key = m[1].replace(/-(\w)/g, (mm, c) => c.toUpperCase());
    return Object.prototype.hasOwnProperty.call(el.dataset, key);
  }
  if (s.startsWith(".")) return String(el.className || "").split(/\s+/).includes(s.slice(1));
  // Tag selectors (the pill reads its label with "span:last-child"): the tag
  // must match, pseudo-classes are ignored because the harness keeps one child.
  const tag = /^[a-zA-Z][a-zA-Z0-9-]*/.exec(s);
  return Boolean(tag) && el.tagName === tag[0].toUpperCase();
}

function boot(fixture) {
  const modePill = makeEl("button");
  modePill.className = "model-pill composer-tier-trigger";
  // The shipped page paints a hard-coded tier name before the module runs; the
  // pill is invisible until the control is installed, so the module's first
  // draw decides what a reloading browser actually sees.
  const initialLabel = makeEl("span");
  initialLabel.textContent = "Padiem Plus";
  modePill.appendChild(initialLabel);
  const modeHost = makeEl("div");
  modeHost.className = "composer-tools";
  const head = makeEl("head");
  const body = makeEl("body");

  const document = {
    documentElement: { lang: "ko", classList: { add() {}, remove() {}, contains() { return false; } } },
    head, body, readyState: "complete", activeElement: null,
    getElementById: () => null,
    querySelector: (sel) => {
      if (sel === ".model-pill") return modePill;
      if (sel === ".composer-tools") return modeHost;
      return null;
    },
    querySelectorAll: () => [],
    createElement: (tag) => makeEl(tag),
    addEventListener() {},
  };

  const windowListeners = {};
  const timers = [];
  let timerSeq = 0;
  let clockOffset = 0;

  const state = {
    accounts: Object.assign({}, fixture.accounts || {}),
    account: fixture.account || "account-a",
    authenticated: fixture.authenticated !== false,
    memberGrade: fixture.member_grade || "plus",
    adminMode: fixture.admin_mode || "not_admin",
    failStatus: fixture.fail_status === true,
    gated: fixture.gated === true,
    released: {},
    pending: {},
    requests: [],
  };

  function currentGrade() {
    return state.memberGrade;
  }

  function allowedTiers() {
    const order = ["free", "plus", "pro", "max"];
    const index = order.indexOf(currentGrade());
    return order.slice(0, index < 0 ? 1 : index + 1);
  }

  function jsonResponse(status, obj) {
    return { ok: status >= 200 && status < 300, status, json: async () => obj };
  }

  function gateKey(url) {
    if (url.indexOf("/api/auth/status") === 0) return "status";
    if (url.indexOf("/api/b66/admin/me") === 0) return "admin";
    if (url.indexOf("/api/account/model-selection") === 0) return "selection";
    return null;
  }

  function answer(key) {
    if (key === "status") {
      if (state.failStatus) throw new Error("status down");
      return jsonResponse(200, {
        ready: true,
        authenticated: state.authenticated,
        session_state: state.authenticated ? "signed_in" : "guest",
        user: state.authenticated ? { name: "Member" } : null,
        member_grade: currentGrade(),
        history_ready: false,
        project_files_ready: false,
      });
    }
    if (key === "admin") {
      if (state.adminMode === "unknown") {
        return jsonResponse(503, { ok: false, error: { code: "admin_unavailable" } });
      }
      return jsonResponse(200, {
        ok: true,
        admin: state.adminMode === "admin",
        state: state.adminMode === "admin" ? "admin" : "not_admin",
      });
    }
    if (key === "selection") {
      const stored = state.accounts[state.account] || null;
      const allowed = allowedTiers();
      const admin = state.adminMode === "admin";
      const defaultTier = admin ? "admin" : (allowed.length ? allowed[allowed.length - 1] : null);
      let restorable = null;
      if (stored && allowed.includes(stored)) restorable = stored;
      else if (stored === "admin" && admin) restorable = "admin";
      if (restorable === null) restorable = defaultTier;
      return jsonResponse(200, {
        ok: true,
        selection: stored ? { tier: stored, updated_at: "2026-10-20T00:00:00Z" } : null,
        stored_tier: stored,
        restorable_tier: restorable,
        default_tier: defaultTier,
        allowed_tiers: allowed,
        admin_available: admin,
      });
    }
    return jsonResponse(200, {});
  }

  async function fetchImpl(url) {
    const u = String(url);
    state.requests.push({ url: u });
    const key = gateKey(u);
    if (key !== null && state.gated && !state.released[key]) {
      // Hold the answer until the runner releases it: the load order then has
      // a window in which the pill must still show the neutral placeholder.
      await new Promise((resolve) => { (state.pending[key] = state.pending[key] || []).push(resolve); });
    }
    if (key !== null && state.failStatus && key === "status") throw new Error("status down");
    return answer(key || "other");
  }

  class CustomEvent {
    constructor(type, init) {
      this.type = type;
      this.detail = (init && init.detail) || null;
    }
  }

  const RealDate = Date;
  class FakeDate extends RealDate {
    constructor(...args) {
      if (args.length === 0) super(RealDate.now() + clockOffset);
      else super(...args);
    }
    static now() { return RealDate.now() + clockOffset; }
  }

  const sandbox = {
    console,
    Date: FakeDate,
    CustomEvent,
    setTimeout: (fn, ms) => { const id = ++timerSeq; timers.push({ id, fn, ms }); return id; },
    clearTimeout: (id) => { const at = timers.findIndex((t) => t.id === id); if (at >= 0) timers.splice(at, 1); },
    setInterval: () => 0,
    clearInterval: () => {},
    AbortController: class { constructor() { this.signal = {}; } abort() {} },
    document,
    fetch: fetchImpl,
    __padiemLocale: { text: (k) => k },
  };
  sandbox.window = sandbox;
  sandbox.self = sandbox;
  sandbox.addEventListener = (type, fn) => { (windowListeners[type] = windowListeners[type] || []).push(fn); };
  sandbox.removeEventListener = () => {};
  sandbox.dispatchEvent = (event) => {
    (windowListeners[event.type] || []).forEach((fn) => fn(event));
    return true;
  };

  vm.createContext(sandbox);
  // The gate module ships before product-capabilities.js on the page and the
  // module reads it off window, so the harness loads them in the same order.
  // fixture.gate === false loads product-capabilities alone, to prove the
  // module keeps today's drawing when the gate module is missing.
  if (fixture.gate !== false) {
    vm.runInContext(fs.readFileSync(GATE, "utf8"), sandbox, { filename: "tier-label-gate.js" });
  }
  vm.runInContext(fs.readFileSync(CAPABILITIES, "utf8"), sandbox, { filename: "product-capabilities.js" });
  vm.runInContext(fs.readFileSync(BYOK_ONE_SCREEN, "utf8"), sandbox, { filename: "byok-one-screen.js" });

  return {
    state,
    modePill,
    pill: () => (modePill.querySelector("span:last-child") || {}).textContent,
    pillAria: () => modePill.getAttribute("aria-label"),
    verifying: () => modePill.querySelector("span:last-child").getAttribute("data-tier-verifying") === "true",
    tier: () => sandbox.window.PadiemTierSelection.get(),
    ready: () => sandbox.window.PadiemTierSelection.ready(),
    release: (key) => {
      state.released[key] = true;
      const waiting = state.pending[key] || [];
      state.pending[key] = [];
      waiting.forEach((fn) => fn());
    },
    flushTimers: () => {
      clockOffset += 10000;
      const pending = timers.splice(0, timers.length);
      pending.forEach((t) => t.fn());
      return pending.length;
    },
  };
}

module.exports = { boot };
"""

RUNNER = r"""
const harness = require(process.argv[2]);
const fixture = JSON.parse(process.argv[3]);
const scenario = process.argv[4];

const settle = (ms) => new Promise((resolve) => setTimeout(resolve, ms || 60));

(async () => {
  const api = harness.boot(fixture);
  const out = {};

  if (scenario === "delayed") {
    // The server answers are held back: the first draw and everything before
    // the answers must not name a tier.
    await settle(120);
    out.boot_label = api.pill();
    out.boot_aria = api.pillAria();
    out.boot_verifying = api.verifying();
    api.release("status");
    await settle(80);
    out.after_status = api.pill();
    out.after_status_verifying = api.verifying();
    api.release("admin");
    api.release("selection");
    await settle(120);
    out.final_label = api.pill();
    out.final_aria = api.pillAria();
    out.final_verifying = api.verifying();
    out.final_tier = api.tier();
    out.statusAsked = api.state.requests.some((r) => r.url.indexOf("/api/auth/status") === 0);
  } else if (scenario === "immediate") {
    // Ungated: the answers arrive at once; the pill still never paints a tier
    // name before the settle, then draws the verified one.
    await settle(120);
    out.final_label = api.pill();
    out.final_tier = api.tier();
    out.final_aria = api.pillAria();
  } else if (scenario === "fail_status") {
    await api.ready().catch(() => {});
    await settle(120);
    out.final_label = api.pill();
    out.final_tier = api.tier();
    out.final_verifying = api.verifying();
  } else if (scenario === "hang_then_deadline") {
    await settle(200);
    out.before_deadline = api.pill();
    out.before_deadline_verifying = api.verifying();
    api.flushTimers();
    await settle(120);
    out.after_deadline = api.pill();
    out.after_deadline_aria = api.pillAria();
    out.after_deadline_verifying = api.verifying();
  }
  process.stdout.write(JSON.stringify(out));
})().catch((error) => {
  process.stderr.write(String(error && error.stack ? error.stack : error));
  process.exit(1);
});
"""


@pytest.fixture(scope="module")
def runner():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is unavailable")
    directory = Path(tempfile.mkdtemp(prefix="9500-harness-"))
    harness_path = directory / "harness.cjs"
    harness_path.write_text(HARNESS, encoding="utf-8")
    runner_path = directory / "runner.cjs"
    runner_path.write_text(RUNNER, encoding="utf-8")

    def run(fixture: dict, scenario: str) -> dict:
        result = subprocess.run(
            [node, str(runner_path), str(harness_path), json.dumps(fixture), scenario],
            capture_output=True, text=True, encoding="utf-8", timeout=120,
            env={
                "PATH": __import__("os").environ.get("PATH", ""),
                "HARNESS_CAPABILITIES": str(CAPABILITIES),
                "HARNESS_BYOK_ONE_SCREEN": str(BYOK_ONE_SCREEN),
                "HARNESS_GATE": str(GATE),
                "SystemRoot": __import__("os").environ.get("SystemRoot", ""),
            },
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    yield run
    shutil.rmtree(directory, ignore_errors=True)


def test_the_pill_still_draws_the_real_tier_without_the_gate_module(runner):
    """A page that loads product-capabilities alone (the gate module missing or
    not yet arrived) keeps today's drawing: the label and the aria-label both
    update to the account's real tier once the answers settle."""
    out = runner(
        {"accounts": {"account-a": None}, "member_grade": "max",
         "admin_mode": "admin", "gate": False},
        "immediate",
    )
    assert out["final_label"] == KO_LABEL["admin"], out
    assert out["final_tier"] == "admin"
    assert out["final_aria"] == f"{ARIA_LABEL}: {KO_LABEL['admin']}", out


def test_the_first_draw_names_no_tier_while_the_answers_are_pending(runner):
    """An administrator's reload: nothing grade-shaped before the settle."""
    out = runner(
        {"accounts": {"account-a": None}, "member_grade": "max",
         "admin_mode": "admin", "gated": True},
        "delayed",
    )
    assert out["statusAsked"] is True
    assert out["boot_label"] == "", out
    assert out["boot_verifying"] is True
    assert out["boot_aria"] == ARIA_LABEL, out
    # The login answer alone must not draw the boot default either: the grade
    # and the administrator lane are still unverified.
    assert out["after_status"] == "", out
    assert out["after_status_verifying"] is True
    # One draw, straight to the verified administrator lane.
    assert out["final_label"] == KO_LABEL["admin"], out
    assert out["final_tier"] == "admin"
    assert out["final_verifying"] is False
    assert out["final_aria"] == f"{ARIA_LABEL}: {KO_LABEL['admin']}", out


def test_a_max_member_draws_only_the_verified_max(runner):
    out = runner(
        {"accounts": {"account-a": None}, "member_grade": "max",
         "admin_mode": "not_admin", "gated": True},
        "delayed",
    )
    assert out["boot_label"] == ""
    assert out["after_status"] == ""
    assert out["final_label"] == KO_LABEL["max"], out
    assert out["final_tier"] == "max"


def test_a_stored_selection_still_arrives_in_one_draw(runner):
    out = runner(
        {"accounts": {"account-a": "plus"}, "member_grade": "pro",
         "admin_mode": "not_admin", "gated": True},
        "delayed",
    )
    assert out["boot_label"] == ""
    assert out["after_status"] == ""
    assert out["final_label"] == "Padiem Plus", out
    assert out["final_tier"] == "plus"


def test_a_guest_draws_the_guest_tier_once_the_status_answered(runner):
    out = runner(
        {"authenticated": False, "gated": True},
        "delayed",
    )
    assert out["boot_label"] == ""
    # A guest has no grade to verify beyond the status answer itself.
    assert out["final_label"] == KO_LABEL["free"], out
    assert out["final_tier"] == "free"


def test_ungated_answers_still_draw_once(runner):
    out = runner(
        {"accounts": {"account-a": None}, "member_grade": "max",
         "admin_mode": "admin"},
        "immediate",
    )
    assert out["final_label"] == KO_LABEL["admin"], out
    assert out["final_tier"] == "admin"


def test_a_failed_status_check_draws_the_fail_closed_default(runner):
    """A status read that finished without an answer keeps today's behaviour:
    the guest default draws once - never an unverified higher grade."""
    out = runner({"fail_status": True}, "fail_status")
    assert out["final_label"] == KO_LABEL["free"], out
    assert out["final_tier"] == "free"
    assert out["final_verifying"] is False


def test_a_hung_verification_ends_at_the_deadline(runner):
    """A late answer cannot hold the placeholder forever, and never invents a grade."""
    out = runner({"gated": True}, "hang_then_deadline")
    assert out["before_deadline"] == "", out
    assert out["before_deadline_verifying"] is True
    assert out["after_deadline"] == KO_LABEL["free"], out
    assert out["after_deadline_verifying"] is False
    assert out["after_deadline_aria"] == f"{ARIA_LABEL}: {KO_LABEL['free']}", out
