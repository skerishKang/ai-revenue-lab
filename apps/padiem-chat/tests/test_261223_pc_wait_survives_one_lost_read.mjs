/**
 * PC 작업이 도는 동안 화면이 결과 기다리기를 멈추지 않는지 본다(Node, 브라우저 없음).
 * 탭에 돌아오면 로그인 상태를 다시 읽어 회원 정보가 새 객체로 바뀐다. 결과 읽기 한 번이
 * 5xx나 끊긴 연결로 끝나는 일도 있다. 둘 다 PC 작업이 끝났다는 뜻이 아니다.
 */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const HERE = path.dirname(fileURLToPath(import.meta.url));

const STATIC = path.join(HERE, "..", "static");
const CONVERSATION = "chat_" + "a".repeat(32);
const RUN = "chat_pcq_" + "c".repeat(32);
const member = (email) => ({ name: "회원", email });

/** ``answers`` is what each read of the run gets, in order: a status word, a number or "lost". */
function harness(answers) {
  const state = { reads: 0, shown: null, sleepers: [] };
  const body = (status) => ({ ok: true, status: 200, json: async () => ({ ok: true, result: {
    run_id: RUN, conversation_id: CONVERSATION, status, answer: "PC 결과",
    answer_source: "pc_command_result" } }) });
  const fetchImpl = async () => {
    const answer = answers[Math.min(state.reads, answers.length - 1)];
    state.reads += 1;
    if (answer === "lost") throw new TypeError("Failed to fetch");
    return typeof answer === "number" ? { ok: false, status: answer, json: async () => ({}) } : body(answer);
  };
  const window = { fetch: fetchImpl, clearTimeout() {},
    setTimeout: (wake) => { state.sleepers.push(wake); return state.sleepers.length; },
    PadiemChatLifecycle: { set: (_article, lifecycle) => { state.shown = lifecycle; } } };
  window.window = window;
  const element = () => ({ replaceChildren() {}, appendChild() {} });
  const context = vm.createContext({ window, fetch: fetchImpl, PadiemChatLifecycle: window.PadiemChatLifecycle,
    document: { documentElement: { lang: "ko" }, createElement: element } });
  for (const name of ["chat-pc-result-recovery.js", "chat-pc-run-module.js"]) {
    vm.runInContext(fs.readFileSync(path.join(STATIC, name), "utf8"), context, { filename: name });
  }
  const deps = {
    authState: { authenticated: true, user: member("a@example.test") },
    conversationState: { getConversationId: () => CONVERSATION, commitAssistant() {} },
    conversationProduct: "chat", showPcRuntimeStatus() {}, loadRecentConversations() {},
    MESSAGE_LIFECYCLE: { COMPLETED: "completed", FAILED: "failed", CANCELLED: "cancelled" },
  };
  const article = { isConnected: true, querySelector: element };
  const run = window.PadiemChatPcRunModule.create(deps);
  const waiting = run.waitForAcceptedPcRun(
    article, { run_id: RUN, conversation_id: CONVERSATION }, [], new AbortController().signal, "chat");
  const settle = () => new Promise((resolve) => setImmediate(resolve));
  const nextRead = async () => { state.sleepers.splice(0).forEach((wake) => wake()); await settle(); await settle(); };
  return { state, deps, waiting, nextRead, recovery: window.PadiemChatPcRecovery, fetchImpl };
}

test("coming back to the tab does not end the wait for the same member", async () => {
  const h = harness(["running", "running", "completed"]);
  await h.nextRead();
  h.deps.authState = { authenticated: true, user: member("a@example.test") };
  await h.nextRead();
  await h.nextRead();
  await h.waiting;
  assert.equal(h.state.shown, "completed");
});

test("another account in the same browser ends the wait", async () => {
  const h = harness(["running", "completed"]);
  await h.nextRead();
  h.deps.authState = { authenticated: true, user: member("b@example.test") };
  await h.nextRead();
  await h.waiting;
  assert.equal(h.state.reads, 1);
  assert.equal(h.state.shown, null);
});

for (const [name, answer] of [["a 502", 502], ["a lost connection", "lost"]]) {
  test(`one read that ends in ${name} is asked again`, async () => {
    const h = harness(["running", answer, "completed"]);
    for (let reads = 0; reads < 3; reads += 1) await h.nextRead();
    await h.waiting;
    assert.equal(h.state.reads, 3);
    assert.equal(h.state.shown, "completed");
  });

  test(`the wait of a reopened conversation also outlives ${name}`, async () => {
    const h = harness([answer, "completed"]);
    const recovery = h.recovery.create({ fetchImpl: h.fetchImpl, sleep: async () => {} });
    const result = await recovery.waitForResult({ runId: RUN, conversationId: CONVERSATION });
    assert.equal(result.kind, "completed");
  });
}

test("a refusal still ends the wait at once", async () => {
  const h = harness([403, "completed"]);
  const recovery = h.recovery.create({ fetchImpl: h.fetchImpl, sleep: async () => {} });
  const result = await recovery.waitForResult({ runId: RUN, conversationId: CONVERSATION });
  assert.equal(result.kind, "rejected");
  assert.equal(h.state.reads, 1);
});
