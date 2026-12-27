import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

// #5895: a PC turn that takes minutes is the same turn. The screen keeps
// saying "working on your PC — elapsed" and the stored answer lands in the
// conversation that started it, also when the tab was closed and reopened.
//
// The evaluated bytes are the shipped static files: the recovery controller is
// imported as it ships, and the three resume helpers are sliced out of
// static/app.js and run against stubs for fetch, the note, the locale lookup
// and the conversation reopen. Nothing here re-runs a PC turn.
globalThis.window = globalThis;
await import(new URL("../static/chat-pc-result-recovery.js", import.meta.url));
const recoveryModule = globalThis.PadiemChatPcRecovery;

const STATIC = join(fileURLToPath(new URL(".", import.meta.url)), "..", "static");
const PC_RUN_MODULE = readFileSync(join(STATIC, "chat-pc-run-module.js"), "utf8");
const STRICT_DEPS = readFileSync(fileURLToPath(new URL("./_r5_strict_deps.js", import.meta.url)), "utf8");
const LIFECYCLE = readFileSync(join(STATIC, "message-lifecycle.js"), "utf8");
const LOCALE = readFileSync(fileURLToPath(new URL("./fixtures/locale_merged.js", import.meta.url)), "utf8");

const RUN_ID = "chat_pcq_" + "a".repeat(32);
const CONVERSATION_ID = "chat_" + "c".repeat(32);
const STARTED = Date.UTC(2026, 9, 27, 8, 0, 0);
const NOW = STARTED + 221_000;
const ELAPSED = "03:41";
// The composer's own resting line. app.js builds it from the attachment
// capabilities and the active project, so the harness hands in a fixed value.
const IDLE_NOTE = "idle";

function blockEnd(source, openIndex) {
  let depth = 0;
  for (let index = openIndex; index < source.length; index += 1) {
    if (source[index] === "{") depth += 1;
    else if (source[index] === "}") {
      depth -= 1;
      if (depth === 0) return index + 1;
    }
  }
  throw new Error("unbalanced block in the shipped bytes");
}

function shippedFn(source, name) {
  const match = new RegExp(`(async )?function ${name}\\(`).exec(source);
  assert.ok(match, `${name} is missing from the shipped bytes`);
  const open = source.indexOf("{", source.indexOf(")", match.index));
  return source.slice(match.index, blockEnd(source, open));
}

const CLOCK_BLOCK = shippedFn(LIFECYCLE, "elapsedClockText");

function localeText(key, variables = null) {
  const found = [...LOCALE.matchAll(new RegExp(`"${key}": "([^"]*)"`, "g"))];
  assert.ok(found.length >= 1, `${key} is missing from locale.js`);
  let value = found[0][1];
  Object.entries(variables || {}).forEach(([name, replacement]) => {
    value = value.replaceAll(`{${name}}`, String(replacement));
  });
  return value;
}

function pendingBody(status = "running") {
  return { ok: true, result: {
    run_id: RUN_ID, conversation_id: CONVERSATION_ID, status,
  } };
}

function completedBody(answer = "stored answer") {
  return { ok: true, result: {
    run_id: RUN_ID, conversation_id: CONVERSATION_ID, status: "completed",
    answer, answer_source: "pc_command_result",
  } };
}

function jsonResponse(body) {
  return { ok: true, status: 200, json: async () => body };
}

function runRow(overrides = {}) {
  return {
    run_id: RUN_ID, status: "running", channel: "pc", title: "PC 작업",
    created_at: new Date(STARTED).toISOString(),
    session: { conversation_id: CONVERSATION_ID },
    ...overrides,
  };
}

// The thread as the screen holds it: every bubble knows the one below it.
function fakeThread(kinds) {
  const bubbles = [];
  const add = (kind, text) => {
    const bubble = {
      kind, text,
      classList: { contains: (name) => name === kind + "-message" },
      get nextElementSibling() { return bubbles[bubbles.indexOf(bubble) + 1] || null; },
      after(other) {
        bubbles.splice(bubbles.indexOf(other), 1);
        bubbles.splice(bubbles.indexOf(bubble) + 1, 0, other);
      },
      querySelector: () => null,
    };
    bubbles.push(bubble);
  };
  kinds.forEach((kind) => add(kind, kind));
  return {
    list: {
      querySelectorAll: (selector) => bubbles.filter((bubble) => selector === "." + bubble.kind + "-message"),
      get lastElementChild() { return bubbles[bubbles.length - 1] || null; },
    },
    addAnswer: (text) => add("assistant", text),
    read: () => bubbles.map((bubble) => bubble.text),
  };
}

function appHarness(options) {
  const thread = fakeThread(options.thread || []);
  const notes = [];
  const reopened = [];
  const handles = [];
  const reads = [];
  const fetchImpl = options.fetchFailure
    ? async () => { throw new TypeError("offline"); }
    : async (url, init) => {
      reads.push({ url, ...(init || {}) });
      return jsonResponse({ ok: true, runs: options.runs || [] });
    };
  // R5 2부 B2: resolvedPcRuns 과 pcResultRecovery 는 모듈 create() 소유다.
  // The recovery controller is handed to the module through
  // window.PadiemChatPcRecovery.create at create time.
  const pcResultRecovery = {
    waitForResult: async (handle) => {
      handles.push(handle);
      return options.result || { kind: "pending", conversationId: CONVERSATION_ID };
    },
    recoverOnce: async () => options.recoverOnceResult || { kind: "completed" },
  };
  const context = vm.createContext({
    fetch: fetchImpl,
    pcResultRecovery,
    window: { fetch: fetchImpl },
    Date: { parse: (value) => Date.parse(value), now: () => NOW },
    Math,
    Number,
    Array,
    Proxy,
    Reflect,
    validRunIdRef: recoveryModule.validRunId,
  });
  vm.runInContext(
    `${STRICT_DEPS}\n${CLOCK_BLOCK}\n`
    + "window.PadiemChatLifecycle = { elapsedClockText };\n"
    + "window.PadiemChatPcRecovery = { validRunId: validRunIdRef, create: (recoveryDeps) => pcResultRecovery };\n"
    + `${PC_RUN_MODULE}\n`,
    context,
    { filename: "static/chat-pc-run-module.js" },
  );
  let mod = null;
  const deps = context.r5StrictDeps({
    get findUnfinishedPcRun() { return (...a) => mod.findUnfinishedPcRun(...a); },
    get pcWaitElapsed() { return (...a) => mod.pcWaitElapsed(...a); },
    get setNote() { return (text, state) => { notes.push({ text, state }); }; },
    get uiT() { return (key, variables) => localeText(key, variables); },
    get idleNote() { return () => IDLE_NOTE; },
    get openSavedConversation() { return async (id) => { reopened.push(id); return true; }; },
    // Whether another answer is being made on this screen right now.
    get inFlight() { return options.answering === true; },
    get messageList() { return thread.list; },
    get renderStoredAssistant() { return (text) => { thread.addAnswer(text); }; },
  }, "pcRunDeps");
  mod = context.window.PadiemChatPcRunModule.create(deps);
  return {
    resume: () => mod.resumeUnfinishedPcRun(CONVERSATION_ID),
    notes, reopened, handles, reads,
    pcResultRecovery,
    thread: thread.read,
  };
}

test("a PC answer that lands after minutes is a completed turn, never a failure", async () => {
  const lateReads = 180;
  const calls = [];
  const sleeps = [];
  const recovery = recoveryModule.create({
    fetchImpl: async (url, options) => {
      calls.push({ url, ...options });
      return jsonResponse(calls.length > lateReads
        ? completedBody()
        : pendingBody());
    },
    sleep: async (ms) => { sleeps.push(ms); },
  });
  const pendingStates = [];
  const result = await recovery.waitForResult({
    runId: RUN_ID,
    conversationId: CONVERSATION_ID,
    onPending: (state) => pendingStates.push(state),
  });
  assert.equal(result.kind, "completed");
  assert.equal(result.answer, "stored answer");
  assert.equal(calls.length, lateReads + 1);
  assert.ok(calls.every((call) => call.method === "GET"), "read-back is GET only");
  const expectedDelays = [];
  for (let delay = 2000, n = 0; n < lateReads; n += 1) {
    expectedDelays.push(delay);
    delay = Math.min(10000, Math.ceil(delay * 1.5));
  }
  assert.deepEqual(sleeps, expectedDelays, "2s start, bounded 10s backoff without giving up");
  assert.equal(pendingStates.length, lateReads);
  assert.ok(pendingStates.every((state) => state.kind === "pending"));
});

test("the read-back stops only when the answer lands or the caller moves on", async () => {
  const controller = new AbortController();
  let reads = 0;
  const recovery = recoveryModule.create({
    fetchImpl: async () => { reads += 1; return jsonResponse(pendingBody()); },
    sleep: async () => { if (reads >= 400) controller.abort(); },
  });
  await assert.rejects(
    recovery.waitForResult({
      runId: RUN_ID, conversationId: CONVERSATION_ID, signal: controller.signal,
    }),
    (error) => error.name === "AbortError",
  );
  assert.ok(reads >= 400, `the wait stopped after ${reads} reads`);
});

test("reopening the conversation keeps showing PC work in progress with elapsed time", async () => {
  const harness = appHarness({ runs: [runRow()] });
  await harness.resume();
  assert.equal(harness.reads.length, 1);
  assert.equal(harness.reads[0].url,
    "/api/claw/runs?conversation_id=" + CONVERSATION_ID + "&unfinished=1");
  assert.ok(!harness.reads[0].url.includes("limit="), "the server owns the page size");
  assert.ok(!("method" in harness.reads[0]), "nothing is submitted from the read");
  assert.equal(harness.notes.length, 1);
  assert.equal(harness.notes[0].state, "status");
  assert.match(harness.notes[0].text, /PC에서 작업 중/);
  assert.ok(harness.notes[0].text.includes(ELAPSED), harness.notes[0].text);
  assert.ok(!/실패|오류|retr|다시 시도/.test(harness.notes[0].text), harness.notes[0].text);
  assert.equal(harness.handles.length, 1);
  assert.equal(harness.handles[0].runId, RUN_ID);
  assert.equal(harness.handles[0].conversationId, CONVERSATION_ID);
  assert.equal(typeof harness.handles[0].onPending, "function");
  assert.ok(!("maxAttempts" in harness.handles[0]), "no client-side give-up is chosen");
  assert.deepEqual(harness.reopened, [], "an unfinished run inserts no answer");
  harness.handles[0].onPending({ kind: "pending", status: "running" });
  assert.equal(harness.notes.length, 2);
  assert.equal(harness.notes[1].text, harness.notes[0].text);
});

test("the stored answer lands in the same conversation and is not waited on twice", async () => {
  const harness = appHarness({ runs: [runRow()], result: {
    kind: "completed", conversationId: CONVERSATION_ID, answer: "stored answer",
  } });
  await harness.resume();
  assert.deepEqual(harness.reopened, [CONVERSATION_ID]);
  // The waiting line is released with the wait: the answer is in the thread.
  assert.deepEqual(harness.notes.map((note) => note.text), [localeText("pc-elapsed-note", { elapsed: ELAPSED }), IDLE_NOTE]);

  // R5 2부 B2: the resolved-run set is module-internal. The "not waited on
  // twice" contract is proven behaviorally — a second resume inside the same
  // module instance is deduped (no second wait handle).
  await harness.resume();
  assert.equal(harness.handles.length, 1);
  assert.deepEqual(harness.reopened, [CONVERSATION_ID]);
});

// A conversation is never redrawn under an answer that is still being made, so the reopen
// did nothing then and the stored result stayed off the screen until the next reopen.
test("a result read while another answer is being made goes under its question", async () => {
  const harness = appHarness({
    runs: [runRow()], answering: true, thread: ["user", "user", "assistant"],
    result: { kind: "completed", conversationId: CONVERSATION_ID, answer: "stored answer" },
  });
  await harness.resume();
  assert.deepEqual(harness.reopened, [], "nothing is redrawn under the running answer");
  assert.deepEqual(harness.thread(), ["user", "stored answer", "user", "assistant"]);
  assert.equal(harness.notes.at(-1).text, IDLE_NOTE);
});

test("with no unanswered question, or more than one, the place is not guessed", async () => {
  for (const thread of [
    ["user", "assistant", "user", "assistant"],
    ["user", "user", "user", "assistant"],
  ]) {
    const harness = appHarness({
      runs: [runRow()], answering: true, thread,
      result: { kind: "completed", conversationId: CONVERSATION_ID, answer: "stored answer" },
    });
    await harness.resume();
    assert.deepEqual(harness.reopened, []);
    assert.deepEqual(harness.thread(), thread, "reopening the conversation shows the stored order");
  }
});

test("work that ended without an answer is read again where its own words are", async () => {
  const harness = appHarness({
    runs: [runRow()], result: { kind: "failed", conversationId: CONVERSATION_ID, status: "failed" },
  });
  await harness.resume();
  await harness.resume();
  assert.deepEqual(harness.reopened, [CONVERSATION_ID]);
  assert.equal(harness.handles.length, 1);
});

test("a terminal verdict that is not an answer stops claiming work is running", async () => {
  for (const verdict of [
    { kind: "failed", conversationId: "chat_" + "e".repeat(32), status: "failed" },
    { kind: "rejected" },
    { kind: "unavailable", status: 503 },
  ]) {
    const harness = appHarness({ runs: [runRow()], result: verdict });
    await harness.resume();
    assert.deepEqual(harness.notes.map((note) => note.text), [localeText("pc-elapsed-note", { elapsed: ELAPSED }), IDLE_NOTE], verdict.kind);
    assert.deepEqual(harness.reopened, [], verdict.kind);
    // R5 2부 B2: the terminal verdict marks the run resolved — proven
    // behaviorally (a second resume is deduped, no second wait handle).
    await harness.resume();
    assert.equal(harness.handles.length, 1, verdict.kind);
    assert.deepEqual(harness.reopened, [], verdict.kind);
  }
});

test("a finished, foreign or non-PC run continues nothing", async () => {
  for (const row of [
    runRow({ status: "completed" }),
    runRow({ session: { conversation_id: "chat_" + "d".repeat(32) } }),
    runRow({ run_id: "chat_" + "a".repeat(32) }),
    runRow({ session: null }),
  ]) {
    const harness = appHarness({ runs: [row] });
    await harness.resume();
    assert.deepEqual(harness.notes, []);
    assert.deepEqual(harness.handles, []);
    assert.deepEqual(harness.reopened, []);
    assert.equal(harness.reads.length, 1);
  }
});

test("an unreadable history adds no verdict and replays nothing", async () => {
  const harness = appHarness({ runs: [runRow()], fetchFailure: true });
  await harness.resume();
  assert.deepEqual(harness.reads, []);
  assert.deepEqual(harness.notes, []);
  assert.deepEqual(harness.handles, []);
  assert.deepEqual(harness.reopened, []);
});
