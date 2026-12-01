/**
 * #9124 - the Claw task card of a run that is waiting for its PC (Node, no browser).
 * The wording the owner approved, "대기 중 · 앞에 N개 · N초째", gets " · 예상 약 N분" only when the
 * server measured one; the button stops the run through the existing owner stop; a card that is
 * not waiting says nothing.
 */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const staticDir = path.join(__dirname, "..", "static");
const read = (name) => fs.readFileSync(path.join(staticDir, name), "utf8");

function load(fetchImpl) {
  const window = { fetch: fetchImpl || (async () => ({ ok: true, json: async () => ({ ok: true }) })) };
  window.window = window;
  const context = vm.createContext({ window, document: { documentElement: { lang: "ko" } }, Object, Number });
  vm.runInContext(read("claw-queue-line.js"), context, { filename: "static/claw-queue-line.js" });
  return window.PadiemClawQueueLine;
}

test("a waiting run reads: 대기 중 · 앞에 N개 · N초째", () => {
  const line = load();
  assert.equal(line.label({ state: "queued", ahead: 2, waited_seconds: 41, estimate_seconds: null }),
    "대기 중 · 앞에 2개 · 41초째");
  assert.equal(line.label({ state: "queued", ahead: 0, waited_seconds: 0 }), "대기 중 · 앞에 0개 · 0초째");
});

test("the estimate is added only when the server measured one, in whole minutes, at least one", () => {
  const line = load();
  assert.equal(line.label({ state: "queued", ahead: 1, waited_seconds: 5, estimate_seconds: 240 }),
    "대기 중 · 앞에 1개 · 5초째 · 예상 약 4분");
  assert.equal(line.label({ state: "queued", ahead: 1, waited_seconds: 5, estimate_seconds: 20 }),
    "대기 중 · 앞에 1개 · 5초째 · 예상 약 1분");
  for (const missing of [null, undefined, 0, -3, "4", 1.5, NaN]) {
    assert.doesNotMatch(
      line.label({ state: "queued", ahead: 1, waited_seconds: 5, estimate_seconds: missing }), /예상/);
  }
});

test("a number the server did not give is left out, never filled in", () => {
  const line = load();
  assert.equal(line.label({ state: "queued", ahead: null, waited_seconds: null, estimate_seconds: null }), "대기 중");
  assert.equal(line.label({ state: "queued", ahead: "2", waited_seconds: -1 }), "대기 중");
});

test("only a waiting run has a line; anything else is empty", () => {
  const line = load();
  for (const queue of [null, undefined, "x", [], {}, { state: "running", ahead: 1 }, { state: "failed" }]) {
    assert.equal(line.valid(queue), false);
    assert.equal(line.label(queue), "");
  }
});

test("english wording follows the page language", () => {
  const line = load();
  assert.equal(line.label({ state: "queued", ahead: 2, waited_seconds: 41, estimate_seconds: 130 }, "en"),
    "Waiting · 2 ahead · 41 s · est. about 2 min");
});

test("the button posts the existing owner stop for this run and says whether it was sent", async () => {
  const calls = [];
  const ok = load(async (url, init) => { calls.push({ url, init }); return { ok: true, json: async () => ({ ok: true }) }; });
  assert.equal(await ok.cancel("chat_pcq_" + "a".repeat(32)), true);
  assert.equal(calls[0].url, "/api/pc/cancel");
  assert.equal(calls[0].init.method, "POST");
  assert.deepEqual(JSON.parse(calls[0].init.body), { run_id: "chat_pcq_" + "a".repeat(32) });
  assert.equal(calls[0].init.credentials, "same-origin");
  const refused = load(async () => ({ ok: false, json: async () => ({}) }));
  assert.equal(await refused.cancel("run_x"), false);
  const broken = load(async () => { throw new TypeError("offline"); });
  assert.equal(await broken.cancel("run_x"), false);
  assert.equal(await load().cancel(""), false);
});

test("the card shows the line and the button, and takes both away when the run is no longer waiting", () => {
  const lifecycle = read("message-lifecycle.js");
  assert.match(lifecycle, /queueLineByArticle\.set\(article, \{ label: line\.label, cancel: line\.cancel \}\)/);
  assert.match(lifecycle, /capability-queue-cancel/);
  assert.match(lifecycle, /const leftTheLine = terminalCatalog\[state\] && queueLineByArticle\.delete\(article\)/);
  assert.match(lifecycle, /if \(leftTheLine\) refreshTaskStatus\(article\)/);
  assert.match(lifecycle, /recordQueueLine,/);
  const run = read("chat-pc-run-module.js");
  assert.match(run, /showQueueLine\(article, runId, result\.status === "pending" \|\| result\.status === "running"\s*\? result\.queue : null\)/);
  assert.match(run, /fetch|line\.cancel\(runId\)/);
  assert.match(run, /result\.status === "cancelled"/);
  const html = read("index.html");
  assert.match(html, /<script src="\.\/claw-queue-line\.js"><\/script>/);
  assert.match(html, /<link rel="stylesheet" href="\.\/claw-queue-line\.css" \/>/);
  assert.match(read("claw-queue-line.css"), /\.capability-queue-cancel \{[^}]*min-height: 44px/);
  assert.ok(html.indexOf("claw-queue-line.js") < html.indexOf("message-lifecycle.js"),
    "the line module is loaded before the card that uses it");
});
