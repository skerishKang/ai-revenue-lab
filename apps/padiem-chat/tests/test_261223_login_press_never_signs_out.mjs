/**
 * 상태 확인이 한 번 실패해 "로그인"이 보일 때, 그 단추를 누른 회원이 로그아웃되지 않는지
 * 본다(Node, 브라우저 없음). 다시 읽은 상태가 로그인된 채라면 할 일은 그것으로 끝이다.
 */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const STATIC = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "static");
const SIGNED_IN = { ready: true, authenticated: true, history_ready: true, session_state: "signed_in",
  shared_login_enabled: true, shared_session_present: true, user: { name: "회원", email: "a@example.test" } };

function element() {
  const listeners = {};
  return { hidden: false, disabled: false, textContent: "", dataset: {}, style: {},
    setAttribute() {}, getAttribute: () => null, removeAttribute() {}, replaceChildren() {}, append() {},
    addEventListener: (type, run) => { listeners[type] = run; },
    press: () => listeners.click() };
}

/** Runs the shipped session modules; ``server.answer()`` is what /api/auth/status says. */
function harness(server) {
  const calls = [];
  const onDocument = {};
  const fetchImpl = async (url, options) => {
    calls.push((options?.method || "GET") + " " + url);
    if (!url.startsWith("/api/auth/status")) return { ok: true, status: 200, json: async () => ({ ok: true }) };
    const [status, body] = server.answer();
    if (status === 0) throw new TypeError("Failed to fetch");
    return { ok: status < 400, status, json: async () => body };
  };
  const document = { readyState: "complete", visibilityState: "visible", documentElement: { lang: "ko" },
    getElementById: () => null, querySelector: () => null, createElement: element,
    addEventListener: (type, run) => { onDocument[type] = run; } };
  const window = { document, fetch: fetchImpl, addEventListener() {}, dispatchEvent() {},
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} }, location: { search: "" } };
  window.window = window;
  const context = vm.createContext({ window, document, fetch: fetchImpl, setTimeout: () => 0, clearTimeout() {},
    CustomEvent: class { constructor(type) { this.type = type; } }, Date, URL });
  for (const name of ["auth-session.js", "chat-auth-module.js"]) {
    vm.runInContext(fs.readFileSync(path.join(STATIC, name), "utf8"), context, { filename: name });
  }
  const known = { authState: { ready: false, authenticated: false, user: null }, authViewEpoch: 0,
    uiT: (key) => key, loginButton: element(), accountName: element(), historySection: element(),
    historyEmpty: element(), historyList: element(), shell: element(),
    profileToggle: element(), profilePanel: element(),
    pendingNotificationRunId: "", pendingNotificationConversationId: "" };
  // Parts of the page this screen does not have; the module checks each before use.
  for (const name of ["accountContainer", "accountAvatar", "settingsAccountEmail",
    "accountSettingsSection", "advancedAccountSection", "accountPasswordActions", "accountDeleteActions",
    "accountDeleteConfirm", "accountSharedDeleteConfirm", "projectsBadge", "historyActionStatus",
    "advancedSettingsView", "settingsLogoutButton"]) known[name] = null;
  const deps = new Proxy(known, {
    get: (target, key) => (key in target ? target[key] : () => undefined),
    has: () => true,
  });
  const auth = window.PadiemChatAuthModule.create(deps);
  Object.assign(known, auth);
  const settle = async () => { for (let turn = 0; turn < 20; turn += 1) await new Promise((r) => setImmediate(r)); };
  return { calls, deps: known, auth, settle,
    returnToTab: async () => { onDocument.visibilitychange(); await settle(); } };
}

test("pressing 로그인 after a failed status read never signs the member out", async () => {
  const server = { answer: () => [0] };
  const h = harness(server);
  h.auth.wireLoginButton();
  await h.auth.loadAuthStatus();
  assert.equal(h.deps.authState.authenticated, false);

  server.answer = () => [200, SIGNED_IN];
  h.calls.length = 0;
  await h.deps.loginButton.press();
  assert.equal(h.deps.authState.authenticated, true);
  assert.deepEqual(h.calls.filter((call) => call.startsWith("POST")), []);
});

test("the button of a signed-in member still signs out", async () => {
  const h = harness({ answer: () => [200, SIGNED_IN] });
  h.auth.wireLoginButton();
  await h.auth.loadAuthStatus();
  await h.deps.loginButton.press();
  assert.ok(h.calls.includes("POST /api/auth/logout"));
});
