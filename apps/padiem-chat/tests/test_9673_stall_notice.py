"""#9673 1단계: 첫 글자가 나온 뒤 새 글자가 끊기면 화면에 상태 문구가 뜬다.

#9632 운영 확인에서 스트림이 시작된 뒤 멈추면 화면에는 일부만 나온 채 아무
안내가 없었다. 첫 글자 전에는 #9652 안내와 15초 지연 문구가 있었지만, 첫 글자가
나오면 그 시계가 꺼져 이후의 멈춤을 알릴 곳이 없었다.

* 새 글자가 15초 오지 않으면 상태 카드에 "답이 잠시 멈춘 것 같아요" 줄이 뜬다.
* 다음 글자가 오면 그 줄이 지워지고, 끝·오류 프레임에서도 남지 않는다.
* 표시일 뿐이다. 오래 걸리는 답은 계속 기다린다(스트림을 끊지 않는다).
* 첫 글자 전의 기존 15초 지연 문구는 그대로다.

실제 chat-streaming-module.js 와 stage-timeline.js 를 Node 컨텍스트에서 돌리고,
시계와 SSE 프레임 공급만 가짜로 바꾼다(고정 시간 대기 없이 결정적으로 돈다).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"
STRICT = (Path(__file__).resolve().parent / "_r5_strict_deps.js").read_text(encoding="utf-8")

_HARNESS = r"""
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const STATIC_DIR = process.argv[2];
const SCENARIO = process.argv[3];

const clock = {
  now: 0, seq: 0, timers: new Map(),
  setTimeout(fn, ms) { const id = ++clock.seq; clock.timers.set(id, { at: clock.now + ms, fn }); return id; },
  clearTimeout(id) { clock.timers.delete(id); },
  advance(ms) {
    const target = clock.now + ms;
    for (;;) {
      let nextId = null;
      let next = null;
      for (const [id, timer] of clock.timers) {
        if (timer.at <= target && (next === null || timer.at < next.at)) { nextId = id; next = timer; }
      }
      if (next === null) break;
      clock.timers.delete(nextId);
      clock.now = next.at;
      next.fn();
    }
    clock.now = target;
  },
};

function makeNode(tag) {
  return {
    tagName: String(tag).toUpperCase(), children: [], dataset: {}, className: "",
    textContent: "", hidden: false, open: false, isConnected: true, removed: false, data: "",
    appendChild(child) { this.children.push(child); return child; },
    replaceChildren(...items) { this.children = items; },
    remove() { this.removed = true; },
    appendData(value) { this.data += value; },
    setAttribute() {},
    querySelector() { return null; },
  };
}

function makeArticle() {
  const article = makeNode("article");
  const content = makeNode("div");
  const typing = makeNode("span");
  const disclosure = makeNode("details");
  content.querySelector = (selector) => (selector === ".typing" ? typing : null);
  article.querySelector = (selector) => (
    selector === ".assistant-content" ? content
      : selector === ".capability-kit-disclosure" ? disclosure : null);
  article.dataset.lifecycle = "streaming";
  article._content = content;
  article._disclosure = disclosure;
  return article;
}

const log = [];
const lifecycle = {
  startTurnClock() {},
  recordTaskEvent(article, key) { log.push("record:" + key + "@" + clock.now); },
  clearTaskEvent(article, key) { log.push("clear:" + key + "@" + clock.now); return true; },
  set(article, state) { article.dataset.lifecycle = state; },
};

const window = {};
window.window = window;
window.PadiemChatLifecycle = lifecycle;
const document = {
  documentElement: { lang: "ko" },
  createElement: makeNode,
  createTextNode(value) { const node = makeNode("#text"); node.data = String(value || ""); return node; },
};
const ctx = {
  document, window, console, setImmediate, AbortController,
  setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout,
  PadiemChatLifecycle: lifecycle,
  Promise, Map, Set, WeakMap, Array, JSON, Date, Error, TypeError, Number, String,
  Boolean, Object, RegExp, Math,
};
vm.createContext(ctx);
for (const name of ["chat-streaming-module.js", "stage-timeline.js"]) {
  vm.runInContext(fs.readFileSync(path.join(STATIC_DIR, name), "utf8"), ctx, { filename: name });
}

const flush = () => new Promise((resolve) => setImmediate(resolve));
const delta = (text) => ({ frame: { event: "delta", data: JSON.stringify({ delta: text }) } });
const done = () => ({ frame: { event: "done", data: JSON.stringify({ done: true }) } });
const failure = () => ({
  frame: { event: "error", data: JSON.stringify({ error: { code: "upstream_timeout", message: "x" } }) },
});
const wait = (ms) => ({ wait: ms });
const probe = (name) => ({ probe: name });

const SCENARIOS = {
  stall_after_first_character: [
    delta("안녕"), probe("start"), wait(14900), probe("t14900"), wait(100), probe("t15000"),
    wait(20000), probe("t35000"), delta("하세요"), probe("resumed"), done(),
  ],
  steady_stream: [
    delta("a"), wait(10000), delta("b"), wait(10000), delta("c"), wait(10000), delta("d"),
    probe("steady"), done(),
  ],
  long_silence_is_waited_for: [
    delta("첫"), wait(600000), probe("after_ten_minutes"), delta("끝"), done(),
  ],
  error_after_stall_clears_notice: [
    delta("첫"), wait(15000), probe("stalled"), failure(),
  ],
  before_first_character: [
    wait(15000), probe("t15000"), delta("첫"), probe("first"), wait(15000), probe("t30000"),
    done(),
  ],
};

const results = { probes: {}, renderErrors: 0, applied: 0, aborted: false };

function snapshot(article) {
  const paragraph = article._content.children.find((child) => child.tagName === "P");
  const textNode = paragraph ? paragraph.children[0] : null;
  return {
    now: clock.now, events: log.slice(), timers: clock.timers.size,
    disclosureOpen: article._disclosure.open, lifecycle: article.dataset.lifecycle,
    text: textNode ? textNode.data : null,
  };
}

async function runStream(steps) {
  const article = makeArticle();
  const live = {
    MESSAGE_LIFECYCLE: {
      STREAMING: "streaming", COMPLETED: "completed", FAILED: "failed",
      CANCELLED: "cancelled", WAITING_APPROVAL: "waiting_for_approval",
    },
    activeClawRunId: null,
    uiT: (key) => key,
    clawGeneralFailure: () => ({ message: "claw", hint: "hint" }),
    lifecycleForError: () => "failed",
    revealErrorState: () => {},
    waitForAcceptedPcRun: async () => {},
    conversationState: { setConversationId() {} },
    renderStreamError() { results.renderErrors += 1; },
    applyStreamDone(target) { results.applied += 1; target.dataset.lifecycle = "completed"; },
  };
  const transport = {
    requestStreaming: async () => ({ headers: { get: () => null } }),
    streamErrorMessage: (data) => (data && data.error && data.error.message) || "error",
    errorFor: (data, message) => Object.assign(new Error(message), { code: data && data.error && data.error.code }),
    isStreamLoss: () => false,
    async readSseEvents(response, onFrame) {
      for (const step of steps) {
        if (step.wait !== undefined) { clock.advance(step.wait); await flush(); continue; }
        if (step.probe) { results.probes[step.probe] = snapshot(article); continue; }
        const stop = await onFrame(step.frame);
        await flush();
        if (stop) return;
      }
    },
  };
  const deps = {};
  for (const key of Object.keys(live)) {
    Object.defineProperty(deps, key, { get() { return live[key]; }, set(value) { live[key] = value; } });
  }
  Object.defineProperty(deps, "chatTransport", { get() { return transport; } });
  const api = ctx.window.PadiemChatStreamingModule.create(r5StrictDeps(deps, "stall.deps"));
  const payload = { messages: [{ role: "user", content: "질문" }] };
  results.ok = await api.requestStreamingAnswer(
    article, payload, payload.messages, "auto", { product: "chat", project: null },
    new AbortController().signal, null,
  );
  results.final = snapshot(article);
}

async function runCatalog() {
  const ST = ctx.window.PadiemStageTimeline;
  const state = { events: [], timeline: [] };
  const env = {
    limit: 50,
    events: () => state.events.slice(),
    append: (entry) => state.timeline.push(entry),
    setEvents: (list) => { state.events = list; },
    refresh() {},
    timeline: () => state.timeline.slice(),
    setTimeline: (list) => { state.timeline = list; },
  };
  const article = {};
  ST.recordTaskEvent(article, "stalled", env);
  const recorded = state.events.slice();
  ST.clearTaskEvent(article, "stalled", env);
  results.catalog = {
    entry: ST.taskEventCatalog.stalled || null,
    recorded, afterClear: state.events.slice(), timelineAfterClear: state.timeline.length,
    delayedEntry: ST.taskEventCatalog.delayed || null,
  };
}

(async () => {
  if (SCENARIO === "catalog") await runCatalog();
  else await runStream(SCENARIOS[SCENARIO]);
  process.stdout.write(JSON.stringify(results));
})().catch((err) => {
  process.stderr.write(String((err && err.stack) || err));
  process.exit(1);
});
"""


def _run(scenario: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available for the stall-notice harness")
    with tempfile.TemporaryDirectory() as tmp:
        harness = Path(tmp) / "harness.js"
        harness.write_text(STRICT + "\n" + _HARNESS, encoding="utf-8", newline="\n")
        completed = subprocess.run(
            [node, str(harness), str(STATIC), scenario],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def _stalled(events: list[str], kind: str = "record") -> list[str]:
    return [item for item in events if item.startswith(f"{kind}:stalled@")]


def test_notice_appears_after_fifteen_quiet_seconds_and_clears_on_next_character():
    result = _run("stall_after_first_character")
    probes = result["probes"]

    assert _stalled(probes["start"]["events"]) == []
    assert _stalled(probes["t14900"]["events"]) == []
    assert _stalled(probes["t15000"]["events"]) == ["record:stalled@15000"]
    assert probes["t15000"]["disclosureOpen"] is True
    # 계속 기다린다: 20초 더 지나도 끊기지 않고 줄은 한 번만 쓰인다.
    assert _stalled(probes["t35000"]["events"]) == ["record:stalled@15000"]
    assert result["renderErrors"] == 0
    assert probes["t35000"]["lifecycle"] == "streaming"
    # 다음 글자가 오면 지워지고, 새 시계가 다시 돈다.
    assert _stalled(probes["resumed"]["events"], "clear") == ["clear:stalled@35000"]
    assert probes["resumed"]["timers"] == 1
    # 끝나면 시계도 줄도 남지 않는다.
    assert result["final"]["timers"] == 0
    assert result["final"]["lifecycle"] == "completed"
    assert result["final"]["text"] == "안녕하세요"
    assert result["ok"] is True


def test_steady_stream_never_shows_the_notice():
    result = _run("steady_stream")
    for name, snapshot in result["probes"].items():
        assert _stalled(snapshot["events"]) == [], name
    assert result["final"]["timers"] == 0
    assert result["final"]["text"] == "abcd"


def test_a_very_long_silence_is_waited_for_not_cut():
    result = _run("long_silence_is_waited_for")
    probes = result["probes"]

    assert _stalled(probes["after_ten_minutes"]["events"]) == ["record:stalled@15000"]
    assert probes["after_ten_minutes"]["lifecycle"] == "streaming"
    assert result["renderErrors"] == 0
    assert result["ok"] is True
    assert result["final"]["text"] == "첫끝"


def test_error_frame_after_the_notice_clears_it_and_leaves_no_timer():
    result = _run("error_after_stall_clears_notice")
    probes = result["probes"]

    assert _stalled(probes["stalled"]["events"]) == ["record:stalled@15000"]
    assert _stalled(result["final"]["events"], "clear") == ["clear:stalled@15000"]
    assert result["final"]["timers"] == 0
    assert result["renderErrors"] == 1


def test_delay_notice_before_the_first_character_is_unchanged():
    result = _run("before_first_character")
    probes = result["probes"]

    assert "record:delayed@15000" in probes["t15000"]["events"]
    assert _stalled(probes["t15000"]["events"]) == []
    assert "clear:delayed@15000" in probes["first"]["events"]
    assert _stalled(probes["first"]["events"]) == []
    # 첫 글자부터 새 15초가 시작된다.
    assert _stalled(probes["t30000"]["events"]) == ["record:stalled@30000"]
    assert result["final"]["timers"] == 0


def test_status_card_catalog_records_and_clears_the_stalled_row():
    result = _run("catalog")
    catalog = result["catalog"]

    assert catalog["entry"] and catalog["entry"]["ko"] and catalog["entry"]["en"]
    assert catalog["recorded"] == ["stalled"]
    assert catalog["afterClear"] == []
    assert catalog["timelineAfterClear"] == 0
    assert catalog["delayedEntry"]["ko"] == "응답이 평소보다 오래 걸리고 있어요"
