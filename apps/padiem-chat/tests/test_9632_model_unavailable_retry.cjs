/**
 * #9632 (client): a turn that fails with model_unavailable (the resolved
 * model is no longer served, after the server's own next-candidate retry)
 * clears the saved tier back to this account's grade default and resends
 * the turn exactly once. The custom (own-key) lane never auto-retries, and
 * an explicit retry never loops.
 */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

global.window = globalThis;

const moduleCode = fs.readFileSync(
  path.join(__dirname, "..", "static", "chat-streaming-module.js"), "utf8",
);
// eslint-disable-next-line no-eval
eval(moduleCode);

function makeHarness({ streamImpl, tierInitial = "free" }) {
  let tier = tierInitial;
  const tierSets = [];
  const streamTiers = [];
  const shells = [];
  const notes = [];
  let renderErrorCalls = 0;

  window.PadiemTierSelection = {
    ready: async () => {},
    get: () => tier,
    set: (next) => { tierSets.push(next); tier = next; return true; },
    available: () => ["free", "plus", "max"],
    isAdministrator: () => false,
  };
  delete window.PadiemCustomSelection;

  const deps = {
    inFlight: false,
    conversationEpoch: 1,
    activeRequestController: null,
    activeRequestArticle: null,
    activeRequestCancelReason: null,
    activeClawRunId: null,
    updateComposer: () => {},
    input: { focus: () => {} },
    uiT: (key) => key,
    addAssistantShell: () => {
      const shell = { removed: false, remove() { this.removed = true; } };
      shells.push(shell);
      return shell;
    },
    renderTyping: () => {},
    selectedProductTier: () => tier,
    chatTransport: {
      createCalendarTurnId: () => "cal-1",
      createChatPcRunId: () => "pc-run-1",
    },
    attachmentPayload: () => null,
    requestStreamingAnswer: async (article, payload) => {
      streamTiers.push(payload.tier || null);
      return streamImpl(streamTiers.length);
    },
    requestCompletedAnswer: async () => true,
    handleCustomRequestFailure: () => {},
    recoverStoredPcResult: async () => false,
    renderCancelled: () => {},
    renderError: () => { renderErrorCalls += 1; },
    clawGeneralFailure: Object.assign(() => null, {
      retryableEngineFailure: () => Object.freeze({ message: null, hint: null, retryable: true }),
    }),
    lifecycleForError: () => null,
    setNote: (message, kind) => notes.push([message, kind]),
  };
  const api = window.PadiemChatStreamingModule.create(deps);
  return {
    api, deps, shells, streamTiers, tierSets, notes,
    get renderErrorCalls() { return renderErrorCalls; },
    get tier() { return tier; },
  };
}

function modelUnavailableError() {
  return Object.assign(new Error("선택한 AI 모델을 지금 사용할 수 없습니다."), {
    code: "model_unavailable",
  });
}

test("model_unavailable clears the saved tier to the grade default and retries once", async () => {
  const harness = makeHarness({
    streamImpl: (call) => {
      if (call === 1) throw modelUnavailableError();
      return true;
    },
  });
  const ok = await harness.api.requestAnswer(
    [{ role: "user", content: "질문" }], null, null, { product: "chat" }, false,
  );

  assert.equal(ok, true);
  assert.deepEqual(harness.streamTiers, ["free", "max"]);
  assert.deepEqual(harness.tierSets, ["max"]);
  assert.equal(harness.shells.length, 2);
  assert.equal(harness.shells[0].removed, true);
  assert.equal(harness.renderErrorCalls, 0);
  assert.deepEqual(harness.notes, [["model-unavailable-retrying", "status"]]);
  assert.equal(harness.deps.inFlight, false);
});

test("model_unavailable on an explicit retry does not loop", async () => {
  const harness = makeHarness({
    streamImpl: () => { throw modelUnavailableError(); },
  });
  const ok = await harness.api.requestAnswer(
    [{ role: "user", content: "질문" }], null, null, { product: "chat" }, false, true,
  );

  assert.equal(ok, false);
  assert.equal(harness.streamTiers.length, 1);
  assert.deepEqual(harness.tierSets, []);
  assert.equal(harness.renderErrorCalls, 1);
});

test("model_unavailable never auto-retries the custom own-key lane", async () => {
  window.PadiemCustomSelection = { get: () => ({ provider: "custom", model: "custom-model" }) };
  try {
    const harness = makeHarness({
      streamImpl: () => { throw modelUnavailableError(); },
    });
    // makeHarness clears the custom selection; restore it for this lane.
    window.PadiemCustomSelection = { get: () => ({ provider: "custom", model: "custom-model" }) };
    const ok = await harness.api.requestAnswer(
      [{ role: "user", content: "질문" }], null, null, { product: "chat" }, false,
    );

    assert.equal(ok, false);
    assert.equal(harness.streamTiers.length, 1);
    assert.deepEqual(harness.tierSets, []);
    assert.equal(harness.renderErrorCalls, 1);
  } finally {
    delete window.PadiemCustomSelection;
  }
});
