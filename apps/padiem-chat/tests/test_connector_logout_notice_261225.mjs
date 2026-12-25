/**
 * 로그아웃할 때 "연결한 AI는 계속 쓸 수 있어요"를 누구에게 보이는지 본다(Node, 브라우저 없음).
 * 배포되는 화면 코드의 함수를 그대로 떼어 돌린다.
 */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const STATIC = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "static");
const read = (name) => fs.readFileSync(path.join(STATIC, name), "utf8");
const NOTICE = "연결한 AI는 계속 쓸 수 있어요. 끊으려면 연결 관리에서 끊어 주세요.";
const reply = (body, status = 200) => ({ ok: status < 400, status, json: async () => body, clone: () => reply(body, status) });

function take(source, from, until) {
  const start = source.indexOf(from), end = source.indexOf(until, start);
  assert.ok(start >= 0 && end > start, from);
  return source.slice(start, end);
}

async function chatSignOut(tokens, { logout = 200, stillSignedIn = false } = {}) {
  const calls = [], notes = [];
  const deps = {
    authState: { authenticated: true }, uiT: (key) => (key === "logout-connected-ai" ? NOTICE : key),
    setNote: (text) => notes.push(text), resetConversationView() {}, clearProjectsUI() {},
    loadAuthStatus: async () => { deps.authState = { authenticated: stillSignedIn }; },
  };
  const context = vm.createContext({ deps, window: {}, AbortSignal, fetch: async (url) => {
    calls.push(url);
    if (url === "/api/account/mcp/tokens") return tokens();
    return logout === 200 ? reply({ ok: true })
      : reply({ error: { code: "session_revocation_failed", message: "실패 안내" } }, logout);
  } });
  vm.runInContext(take(read("chat-auth-module.js"), "  async function logoutRevocationFailureMessage",
    "  function invalidateClawApprovalSession"), context);
  await vm.runInContext("signOutCurrentAccount()", context);
  return { calls, notes };
}

test("a member with a working AI is told once, after the sign-out", async () => {
  const { calls, notes } = await chatSignOut(async () => reply({ works_after_logout: true }));
  assert.deepEqual(notes, [NOTICE]);
  assert.deepEqual(calls, ["/api/account/mcp/tokens", "/api/auth/logout"]);
});

test("no AI, the switch off, an error and a timeout all sign out without the notice", async () => {
  for (const tokens of [
    async () => reply({ works_after_logout: false }), async () => reply({ ok: true, tokens: [] }),
    async () => reply({}, 503), async () => { throw new Error("timeout"); },
  ]) {
    const { calls, notes } = await chatSignOut(tokens);
    assert.deepEqual(notes, []);
    assert.ok(calls.includes("/api/auth/logout"));
  }
});

test("a sign-out that did not finish shows its own message, not the notice", async () => {
  const yes = async () => reply({ works_after_logout: true });
  assert.deepEqual((await chatSignOut(yes, { logout: 503 })).notes, ["실패 안내"]);
  assert.deepEqual((await chatSignOut(yes, { stillSignedIn: true })).notes, []);
});

async function homeSignOut(tokens, { logout = 200, kind = "gate" } = {}) {
  const refs = { status: { textContent: "" }, signOut: { disabled: false } };
  const context = vm.createContext({ refs, AbortSignal, LOGOUT_ENDPOINT: "/api/auth/logout",
    fetch: async (url) => (url === "/api/auth/logout" ? reply({}, logout) : tokens()) });
  vm.runInContext("let signingOut = false, view = null; const invalidatePending = () => {}, clearPrivate = () => {};"
    + "const locale = () => ({ signingOut: '…', signOutRefused: 'refused', signOutConnectedAi: '" + NOTICE + "' });"
    + "const load = async () => { view = { kind: '" + kind + "' }; refs.status.textContent = ''; };"
    + take(read("padiem-home.js"), "  async function connectedAiKeepsWorking", "  refs.signOut.addEventListener"), context);
  await vm.runInContext("signOut()", context);
  return refs.status.textContent;
}

test("Padiem Home follows the same rule", async () => {
  const yes = async () => reply({ works_after_logout: true });
  assert.equal(await homeSignOut(yes), NOTICE);
  assert.equal(await homeSignOut(async () => reply({ ok: true })), "");
  assert.equal(await homeSignOut(async () => { throw new Error("timeout"); }), "");
  assert.equal(await homeSignOut(yes, { logout: 503, kind: "services" }), "refused");
});

test("both screens carry the exact sentence", () => {
  for (const name of ["locale-chat.js", "padiem-home.js"]) assert.ok(read(name).includes(NOTICE), name);
});
