/**
 * 지난 대화를 잇달아 누르거나, 여는 중에 새 질문을 보내면 마지막에 한 일이 화면에 남는지
 * 본다. 먼저 누른 대화의 답이 늦게 와도 화면과 다음 질문이 갈 곳을 바꾸지 않는다(Node).
 */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const HERE = path.dirname(fileURLToPath(import.meta.url));

const SOURCE = fs.readFileSync(path.join(HERE, "..", "static", "chat-entry-module.js"), "utf8");
const A = "chat_" + "a".repeat(32);
const B = "chat_" + "b".repeat(32);

function harness() {
  const waiting = new Map();
  const state = { open: null, notes: [], sent: [] };
  const fetchImpl = (url) => new Promise((resolve, reject) => {
    waiting.set(decodeURIComponent(url.split("/").pop()), { resolve, reject });
  });
  const window = {};
  window.window = window;
  vm.runInContext(SOURCE, vm.createContext({ window, globalThis: window, fetch: fetchImpl, document: {}, Set, Error }));
  const known = {
    authState: { authenticated: true }, authViewEpoch: 1, inFlight: false,
    clawConversationIds: new Set(), PRODUCT_CHAT: "chat", PRODUCT_CLAW: "claw",
    messageList: { replaceChildren() {}, hidden: false }, input: { focus() {}, value: "" },
    shell: { dataset: { state: "chat" } }, selectedAttachments: [],
    uiT: (key) => key, setNote: (text) => state.notes.push(text),
    requireSessionForModelUse: () => true,
    requestAnswer: async (outbound) => { state.sent.push(outbound); return false; },
    conversationState: {
      setConversationId: (id) => { state.open = id; }, getConversationId: () => state.open,
      outboundWithUser: (text) => text, getSkill: () => "auto", appendMessage() {},
    },
  };
  const deps = new Proxy(known, {
    get: (target, key) => (key in target ? target[key] : () => undefined),
  });
  const entry = window.PadiemChatEntryModule.create(deps);
  const answer = (id) => waiting.get(id).resolve({ ok: true, json: async () => ({
    conversation: { id, project_id: null, messages: [{ role: "user", content: id }] } }) });
  const fail = (id) => waiting.get(id).reject(new Error("offline"));
  return { state, entry, answer, fail };
}

test("the conversation clicked last stays open when the first one answers late", async () => {
  const h = harness();
  const first = h.entry.openSavedConversation(A);
  const second = h.entry.openSavedConversation(B);
  h.answer(B);
  assert.equal(await second, true);
  h.answer(A);
  assert.equal(await first, false);
  assert.equal(h.state.open, B);
});

test("a message sent while a conversation is loading keeps its own screen", async () => {
  const h = harness();
  const opening = h.entry.openSavedConversation(A);
  await h.entry.submitPrompt("새 질문");
  h.answer(A);
  assert.equal(await opening, false);
  assert.equal(h.state.open, null);
  assert.deepEqual(h.state.sent, ["새 질문"]);
});

test("an open that was replaced stays silent when it fails", async () => {
  const h = harness();
  const first = h.entry.openSavedConversation(A);
  const second = h.entry.openSavedConversation(B);
  h.answer(B);
  await second;
  h.fail(A);
  assert.equal(await first, false);
  assert.deepEqual(h.state.notes, []);
});

test("one conversation still opens as before", async () => {
  const h = harness();
  const opening = h.entry.openSavedConversation(A);
  h.answer(A);
  assert.equal(await opening, true);
  assert.equal(h.state.open, A);
});
