import test from "node:test";
import assert from "node:assert/strict";

// 첫 질문이 실패해도 서버는 그 질문을 대화에 남기고 대화 번호를 알려 준다.
// 화면은 다시 시도와 다음 질문을 그 대화로 보내야 한다(새 대화로 갈라지지 않는다).
globalThis.window = globalThis;
await import(new URL("../static/chat-transport.js", import.meta.url));
await import(new URL("../static/conversation-state.js", import.meta.url));
await import(new URL("../static/chat-streaming-module.js", import.meta.url));

// 화면의 지연 안내 시계가 끝난 시험을 붙잡지 않게 한다.
const realSetTimeout = globalThis.setTimeout;
globalThis.setTimeout = (...args) => {
  const timer = realSetTimeout(...args);
  timer.unref?.();
  return timer;
};

const transport = globalThis.PadiemChatTransport;
const state = globalThis.PadiemChatConversationState;
const SAVED = "chat_" + "a".repeat(32);

globalThis.PadiemChatLifecycle = { set() {} };

function reply(status, type, body) {
  return new Response(body, { status, headers: { "Content-Type": type } });
}

function article() {
  const content = { querySelector: () => null, appendChild() {}, replaceChildren() {} };
  return {
    isConnected: true, dataset: {}, remove() {},
    querySelector: (selector) => (selector === ".assistant-content" ? content : null),
  };
}

function harness(answers, { ready = true } = {}) {
  state.reset();
  transport.invalidateOrchestrationReady();
  const posts = [];
  const failures = [];
  globalThis.fetch = async (url, options = {}) => {
    if (String(url).endsWith("/api/orchestration/status")) {
      return reply(200, "application/json", JSON.stringify({ orchestration_ready: ready, authenticated: ready }));
    }
    posts.push({ url: String(url), body: JSON.parse(options.body) });
    return answers.shift()();
  };
  const deps = {
    inFlight: false, conversationEpoch: 1, input: { focus() {} }, conversationProduct: "chat",
    chatTransport: transport, conversationState: state, MESSAGE_LIFECYCLE: { FAILED: "failed" },
    uiT: (key) => key, updateComposer() {}, renderTyping() {}, setNote() {},
    addAssistantShell: article, selectedProductTier: () => "free", attachmentPayload: (items) => (items.length ? items : null),
    handleCustomRequestFailure() {}, recoverStoredPcResult: async () => false, lifecycleForError: () => "failed",
    clawGeneralFailure: Object.assign(() => ({ message: "m" }), { retryableEngineFailure: () => ({ message: "m" }) }),
    renderStreamError: (...args) => failures.push(args), renderError: (...args) => failures.push(args),
    applyStreamDone() {},
  };
  const api = globalThis.PadiemChatStreamingModule.create(deps);
  deps.requestStreamingAnswer = api.requestStreamingAnswer;
  deps.requestCompletedAnswer = api.requestCompletedAnswer;
  return { api, deps, posts, failures };
}

const failedLine = () => reply(200, "application/x-ndjson",
  JSON.stringify({ type: "error", code: "model_first_failed", conversation_id: SAVED }) + "\n");
const failedJson = () => reply(502, "application/json",
  JSON.stringify({ ok: false, error: { code: "provider_error", message: "x" }, conversation_id: SAVED }));
const failedSse = () => reply(200, "text/event-stream",
  "event: error\ndata: " + JSON.stringify({ error: { code: "provider_error" }, conversation_id: SAVED }) + "\n\n");

const CASES = {
  "작업 길 스트림 오류": { answer: failedLine },
  "작업 길 시작 전 거절": { answer: failedJson },
  "채팅 길 스트림 오류": { answer: failedSse, ready: false },
  "채팅 길 시작 전 거절": { answer: failedJson, ready: false },
  "첨부 완성 답 거절": { answer: failedJson, attachment: [{ type: "file", name: "a.txt", text: "a" }] },
};

for (const product of ["chat", "claw"]) {
  for (const [name, { answer, ready, attachment = null }] of Object.entries(CASES)) {
    test(product + " · " + name + ": 다시 시도와 다음 질문이 실패를 남긴 대화로 간다", async () => {
      const run = harness([answer, answer], { ready });
      const context = { product, project: null, conversationId: null };
      const send = () => run.api.requestAnswer(
        [{ role: "user", content: "질문" }], "auto", attachment, context, product === "claw", true);
      assert.equal(await send(), false);
      assert.equal(run.posts[0].body.conversation_id, undefined);
      assert.equal(run.failures.length, 1);
      assert.equal(state.getConversationId(), SAVED);
      await send();
      assert.equal(run.posts[1].body.conversation_id, SAVED);
    });
  }
}

test("저장 못 한 실패는 대화를 만들지 않고 하던 대화도 바꾸지 않는다", async () => {
  const run = harness([() => reply(502, "application/json", JSON.stringify({ error: { code: "provider_error" } }))]);
  state.setConversationId("chat_" + "b".repeat(32));
  await run.api.requestAnswer([{ role: "user", content: "질문" }], "auto", null, { product: "chat" }, false, true);
  assert.equal(state.getConversationId(), "chat_" + "b".repeat(32));
});

test("기다리는 동안 대화를 바꾸면 늦게 온 실패가 새 화면의 대화를 바꾸지 않는다", async () => {
  const run = harness([() => { run.deps.conversationEpoch = 2; return failedJson(); }]);
  await run.api.requestAnswer([{ role: "user", content: "질문" }], "auto", null, { product: "chat" }, false, true);
  assert.equal(state.getConversationId(), null);
  assert.equal(run.failures.length, 0);
});
