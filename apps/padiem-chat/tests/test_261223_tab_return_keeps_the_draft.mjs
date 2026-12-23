/**
 * 탭에 돌아왔을 때 상태 확인이 실패해도 열린 대화와 쓰던 글이 남는지 본다(Node, 브라우저 없음).
 * 화면을 비우는 신호는 authState 가 로그인에서 손님으로 바뀌는 것 하나다. 서버가 분명히
 * 답한 만료·401 은 지금처럼 바로 적용된다(#7171).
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

async function signedInThenBack(answer) {
  const server = { answer: () => [200, SIGNED_IN] };
  const h = harness(server);
  h.auth.wireSessionRefresh();
  await h.auth.loadAuthStatus();
  server.answer = () => answer;
  await h.returnToTab();
  return { h, server };
}

const NO_ANSWER = [
  ["no connection", [0]],
  ["a 502", [502, null]],
  ["a server that is not ready", [200, { ready: false, authenticated: false }]],
  ["a profile the server could not read",
    [200, { ...SIGNED_IN, authenticated: false, user: null, session_state: "unavailable" }]],
];
for (const [name, answer] of NO_ANSWER) {
  test(`${name} on return keeps the member's screen, and the next look works again`, async () => {
    const { h, server } = await signedInThenBack(answer);
    assert.equal(h.deps.authState.authenticated, true);
    server.answer = () => [200, { ...SIGNED_IN, authenticated: false, user: null, session_state: "expired",
      shared_session_present: false }];
    await h.returnToTab();
    assert.equal(h.deps.authState.authenticated, false);
  });
}

for (const [name, answer] of [
  ["an expired session", [200, { ...SIGNED_IN, authenticated: false, user: null,
    session_state: "expired", shared_session_present: false }]],
  ["a 401", [401, null]],
]) {
  test(`${name} is still applied at once`, async () => {
    const { h } = await signedInThenBack(answer);
    assert.equal(h.deps.authState.authenticated, false);
  });
}

test("signing out while the server cannot answer still leaves a signed-out screen", async () => {
  const server = { answer: () => [200, SIGNED_IN] };
  const h = harness(server);
  await h.auth.loadAuthStatus();
  server.answer = () => [0];
  await h.auth.signOutCurrentAccount();
  assert.equal(h.deps.authState.authenticated, false);
});
