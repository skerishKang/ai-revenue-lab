/**
 * PC 작업이 끝나기를 기다리는 대화를 떠나 다른 대화에서 글을 쓰는 동안, 끝난 작업이
 * 화면을 앞 대화로 되돌리지 않는지 본다(Node, 브라우저 없음).
 */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const HERE = path.dirname(fileURLToPath(import.meta.url));

const STATIC = path.join(HERE, "..", "static");
const A = "chat_" + "a".repeat(32);
const B = "chat_" + "b".repeat(32);
const RUN = "chat_pcq_" + "c".repeat(32);

function harness() {
  const state = { open: A, status: "running", reads: 0, opened: [], notes: [], sleepers: [] };
  const answer = (body) => ({ ok: true, status: 200, json: async () => body });
  const fetchImpl = async (url) => {
    if (url.startsWith("/api/claw/runs?")) {
      return answer({ ok: true, runs: [{ run_id: RUN, status: "running",
        created_at: "2026-12-23T00:00:00Z", session: { conversation_id: A } }] });
    }
    state.reads += 1;
    return answer({ ok: true, result: { run_id: RUN, conversation_id: A, status: state.status,
      answer: "결과", answer_source: "pc_command_result" } });
  };
  const window = { fetch: fetchImpl, clearTimeout() {},
    setTimeout: (wake) => { state.sleepers.push(wake); return state.sleepers.length; },
    PadiemChatConversationState: { getConversationId: () => state.open } };
  window.window = window;
  const context = vm.createContext({ window, fetch: fetchImpl, document: { documentElement: { lang: "ko" } } });
  for (const name of ["chat-pc-result-recovery.js", "chat-pc-run-module.js"]) {
    vm.runInContext(fs.readFileSync(path.join(STATIC, name), "utf8"), context, { filename: name });
  }
  const deps = { uiT: (key) => key, idleNote: () => "idle",
    setNote: (text) => state.notes.push(text),
    openSavedConversation: async (id) => { state.opened.push(id); } };
  const run = window.PadiemChatPcRunModule.create(deps);
  deps.findUnfinishedPcRun = run.findUnfinishedPcRun;
  deps.pcWaitElapsed = run.pcWaitElapsed;
  const settle = () => new Promise((resolve) => setImmediate(resolve));
  const nextRead = async () => { state.sleepers.splice(0).forEach((wake) => wake()); await settle(); };
  return { state, run, settle, nextRead };
}

test("a finished run does not pull the member out of another conversation", async () => {
  const h = harness();
  void h.run.resumeUnfinishedPcRun(A);
  await h.settle();
  h.state.open = B;
  h.state.notes.length = 0;
  await h.nextRead();
  h.state.status = "completed";
  await h.nextRead();
  assert.deepEqual(h.state.opened, []);
  assert.deepEqual(h.state.notes, [], "the other conversation's note line is not touched");
});

test("the result still lands when its conversation is the open one", async () => {
  const h = harness();
  void h.run.resumeUnfinishedPcRun(A);
  await h.settle();
  h.state.open = B;
  await h.nextRead();
  h.state.open = A;
  h.state.status = "completed";
  await h.nextRead();
  assert.deepEqual(h.state.opened, [A]);
});

test("opening the same conversation again joins the one wait", async () => {
  const h = harness();
  for (let opens = 0; opens < 4; opens += 1) {
    void h.run.resumeUnfinishedPcRun(A);
    await h.settle();
  }
  const before = h.state.reads;
  await h.nextRead();
  assert.equal(h.state.reads - before, 1);
});
