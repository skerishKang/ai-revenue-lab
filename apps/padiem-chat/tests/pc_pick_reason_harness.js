// Headless checks for the fixed sentences the PC picker shows when a failure has a reason.
// Run by pytest against the shipped script and locale source.
const fs = require("node:fs");
const vm = require("node:vm");

const SOURCE = process.argv[2];
const LOCALE = process.argv[3];
const script = fs.readFileSync(SOURCE, "utf8");
const localeText = fs.readFileSync(LOCALE, "utf8");
const koBlock = localeText.split("\n    en: {")[0];
const enBlock = localeText.split("\n    en: {")[1];

function copyFrom(block, key) {
  const match = new RegExp(`"${key}": "([^"]*)"`).exec(block);
  return match ? match[1] : null;
}
function copyOf(key) {
  const value = copyFrom(koBlock, key);
  if (value === null) throw new Error(`${key} is missing from the Korean labels`);
  return value;
}

class El {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.children = [];
    this.attrs = {};
    this.dataset = {};
    this.raw = "";
    this.hidden = false;
    this.disabled = false;
    this.value = "";
    this.listeners = {};
    this.className = "";
    this.parentNode = null;
  }
  set textContent(value) { this.raw = String(value); this.children = []; }
  get textContent() { return this.raw; }
  set innerText(value) { this.raw = String(value); }
  append(...nodes) {
    for (const node of nodes) {
      if (!node) continue;
      node.parentNode = this;
      this.children.push(node);
    }
  }
  replaceChildren(...nodes) { this.children = []; this.raw = ""; this.append(...nodes); }
  removeChild(node) {
    this.children = this.children.filter((child) => child !== node);
    if (node && node.parentNode === this) node.parentNode = null;
    return node;
  }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return this.attrs[name]; }
  addEventListener(name, handler) { (this.listeners[name] ||= []).push(handler); }
  focus() { this.attrs.focused = "true"; }
  click() { for (const handler of this.listeners.click || []) handler({ preventDefault() {} }); }
  allText() { return [this.raw, ...this.children.map((child) => child.allText())].join(" "); }
  ids() { return [this, ...this.children.flatMap((child) => child.ids())]; }
  find(predicate) { return this.ids().find(predicate) || null; }
  byClass(name) { return this.find((node) => node.className === name); }
  allWithClass(name) { return this.ids().filter((node) => node.className === name); }
}

function makeDom(responses) {
  const body = new El("body");
  const document = {
    documentElement: { lang: "ko" },
    readyState: "complete",
    createElement: (tag) => new El(tag),
    getElementById: () => null,
    addEventListener: () => {},
    activeElement: null,
    body,
  };
  const calls = [];
  const fetchImpl = async (url, options) => {
    const method = (options && options.method) || "GET";
    calls.push({ url, method, body: options && options.body });
    const key = url.split("?")[0];
    const queue = responses[key];
    const chosen = Array.isArray(queue) ? (queue.length > 1 ? queue.shift() : queue[0]) : queue;
    const reply = (typeof chosen === "function" ? chosen({ url, method, body: options && options.body }) : chosen)
      || { status: 500, body: { ok: false } };
    return {
      ok: reply.status >= 200 && reply.status < 300,
      status: reply.status,
      json: async () => reply.body,
    };
  };
  const sandbox = {
    document,
    fetch: fetchImpl,
    setInterval: (run) => { run(); return 1; },
    clearInterval: () => {},
    setTimeout: (run) => { run(); return 1; },
    clearTimeout: () => {},
    Date: { now: () => 1_780_000_000_000 },
    URLSearchParams: class { constructor(init) { this.init = init; } toString() { return Object.entries(this.init).map(([k, v]) => `${k}=${v}`).join("&"); } },
    JSON, Object, Array, Promise, String, Number, Math, RegExp, Error, Boolean,
    console,
    __padiemLocale: { text: (key, variables) => copyOf(key).replace(/\{([a-z]+)\}/g, (_m, name) => String((variables || {})[name] ?? "")) },
    PadiemChatLifecycle: { elapsedClockText: (ms) => String(Math.floor(ms / 1000)) + "s" },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(script, sandbox);
  return { body, calls, sandbox, window: sandbox, El };
}

const results = [];
const settle = async (rounds = 30) => {
  for (let index = 0; index < rounds; index += 1) await new Promise((resolve) => setImmediate(resolve));
};
function check(name, condition, detail) {
  results.push({ name, ok: Boolean(condition), detail: condition ? "" : String(detail ?? "") });
}
let sequence = 0;
const nextDispatch = () => "dsp_" + (sequence += 1).toString(16).padStart(32, "0");
function staged() {
  const id = nextDispatch();
  return () => ({ status: 200, body: {
    ok: true, state: "working", dispatch_id: id, run_id: "chat_pcq_" + id.slice(4),
    conversation_id: "chat_" + "c".repeat(32), poll_seconds: 0.001,
  } });
}
const listed = () => ({ status: 200, body: { ok: true, state: "ready", items: [
  { name: "1분기.md", kind: "file", size_bytes: 2048, modified_at: "2026-10-02T00:00:00Z" },
] } });
const fetched = () => ({ status: 200, body: { ok: true, state: "ready",
  content_kind: "text", content: "본문입니다", file_id: "dsp_" + "a".repeat(32), size_bytes: 12 } });
const statusOf = (dom) => dom.body.find((node) => node.className === "pc-exchange-status" && !node.hidden);
const buttonOf = (dom, className) => dom.body.find((node) => node.className === className);

async function main() {
  const reasons = [
    ["pc_file_access_denied", "pc-exchange-file-locked", 422],
    ["pc_file_read_failed", "pc-exchange-file-locked", 422],
    ["pc_file_changed_during_read", "pc-exchange-file-changed", 422],
    ["pc_file_too_large", "pc-exchange-file-too-large", 422],
    ["pc_file_not_found", "pc-exchange-file-not-found", 422],
    ["pc_dispatch_failed", "pc-exchange-pc-unavailable", 422],
    ["pc_dispatch_expired", "pc-exchange-pc-unavailable", 410],
    ["pc_file_binary_not_supported", "pc-exchange-file-unsupported", 422],
    ["pc_file_format_unsupported", "pc-exchange-file-unsupported", 422],
  ];
  for (const [code, expected, statusCode] of reasons) {
    const dom = makeDom({
      "/api/pc/browse": [staged()],
      "/api/pc/fetch": [staged()],
      "/api/pc/result": [listed, { status: statusCode, body: {
        ok: false, error: { code, message: "C:/Users/qa/secret.txt HTTP 422 " + code },
      } }],
    });
    dom.window.PadiemPcFileExchange.open({ onSelect: () => {} });
    await settle();
    buttonOf(dom, "pc-exchange-entry").click();
    await settle();
    buttonOf(dom, "pc-exchange-pick").click();
    await settle();
    const shown = statusOf(dom);
    const text = shown ? shown.allText() : "";
    check(`${code} shows its fixed reason and action`,
      shown && text === copyOf(expected)
      && !text.includes(code) && !text.includes("C:/") && !/HTTP|secret|dispatch/i.test(text),
      text);
  }

  // An unknown failure and server-side 502/503 faults keep the old sentence and
  // never claim the PC is off; only the 422 PC-side failure says PC did not answer.
  for (const [code, statusCode] of [
    ["pc_unknown_failure", 503],
    ["pc_dispatch_failed", 502],
    ["chat_pc_store_unavailable", 503],
    ["oracle_mesh_unconfigured", 503],
    ["file_lane_unavailable", 503],
  ]) {
    const unknown = makeDom({
      "/api/pc/browse": [staged()],
      "/api/pc/fetch": [staged()],
      "/api/pc/result": [listed, { status: statusCode, body: {
        ok: false, error: { code, message: "C:/secret/error.txt HTTP " + statusCode },
      } }],
    });
    unknown.window.PadiemPcFileExchange.open({ onSelect: () => {} });
    await settle();
    buttonOf(unknown, "pc-exchange-entry").click();
    await settle();
    buttonOf(unknown, "pc-exchange-pick").click();
    await settle();
    const unknownShown = statusOf(unknown);
    const unknownText = unknownShown ? unknownShown.allText() : "";
    check(`${code} (${statusCode}) keeps the old no-answer sentence, not PC-off`,
      unknownShown && unknownText === copyOf("pc-exchange-no-answer")
      && unknownText !== copyOf("pc-exchange-pc-unavailable")
      && !unknownText.includes(code) && !/C:|HTTP|secret/i.test(unknownText),
      unknownText);
  }

  // Success is unchanged: the picked file reaches the menu and the dialog closes.
  const success = makeDom({
    "/api/pc/browse": [staged()],
    "/api/pc/fetch": [staged()],
    "/api/pc/result": [listed, fetched],
  });
  let picked = null;
  success.window.PadiemPcFileExchange.open({ onSelect: (file) => { picked = file; } });
  await settle();
  buttonOf(success, "pc-exchange-entry").click();
  await settle();
  buttonOf(success, "pc-exchange-pick").click();
  await settle();
  check("a successful fetch still hands the file to the menu and closes",
    picked && picked.name === "1분기.md" && picked.kind === "text"
    && picked.content === "본문입니다" && !success.body.byClass("pc-exchange-dialog"),
    JSON.stringify(picked));

  // Pressing the same file again after a failure asks the PC again.
  const retry = makeDom({
    "/api/pc/browse": [staged()],
    "/api/pc/fetch": [staged(), staged()],
    "/api/pc/result": [listed, { status: 422, body: { ok: false, error: { code: "pc_file_not_found" } } }, fetched],
  });
  let retried = null;
  retry.window.PadiemPcFileExchange.open({ onSelect: (file) => { retried = file; } });
  await settle();
  buttonOf(retry, "pc-exchange-entry").click();
  await settle();
  buttonOf(retry, "pc-exchange-pick").click();
  await settle();
  const afterFirst = statusOf(retry);
  const firstText = afterFirst ? afterFirst.allText() : "";
  buttonOf(retry, "pc-exchange-pick").click();
  await settle();
  const fetchCalls = retry.calls.filter((call) => call.url === "/api/pc/fetch");
  check("pressing the same file again retries and succeeds",
    firstText === copyOf("pc-exchange-file-not-found")
    && fetchCalls.length === 2 && retried && retried.content === "본문입니다",
    `${firstText} fetch=${fetchCalls.length} picked=${JSON.stringify(retried)}`);

  // A refused write with access_denied uses the same fixed reason; an unknown write reason keeps the old line.
  for (const [reason, expected] of [["access_denied", "pc-exchange-file-locked"], ["backup_failed", "pc-exchange-save-failed"]]) {
    const save = makeDom({
      "/api/pc/browse": [staged()],
      "/api/pc/save": [staged()],
      "/api/pc/result": [listed, { status: 200, body: { ok: false, state: "ready", saved: {
        ok: false, op: "write", reason, target: "C:/Users/qa/secret.txt", backup: null, bytes: 0,
      } } }],
    });
    save.window.PadiemPcFileExchange.open({ mode: "save", content: "본문입니다", fileName: "축사.txt", onSave: () => {} });
    await settle();
    buttonOf(save, "pc-exchange-save").click();
    await settle();
    const shown = statusOf(save);
    check(`a refused write (${reason}) shows the right sentence`,
      shown && shown.allText() === copyOf(expected) && !shown.allText().includes("C:/"),
      shown ? shown.allText() : "no status");
  }

  // Both languages carry the exact short wording the owner asked for.
  const expected = {
    "pc-exchange-file-locked": [
      "파일을 읽지 못했어요. 다른 프로그램에서 열려 있으면 닫고 다시 시도해 주세요.",
      "Could not read the file. If another program has it open, close it and try again.",
    ],
    "pc-exchange-file-changed": [
      "읽는 동안 파일이 바뀌었어요. 저장을 마친 뒤 다시 시도해 주세요.",
      "The file changed while it was being read. Try again after saving it.",
    ],
    "pc-exchange-file-too-large": [
      "20MB가 넘는 파일은 가져올 수 없어요. 파일을 나누거나 크기를 줄여 주세요.",
      "Files over 20 MB cannot be brought in. Split the file or make it smaller.",
    ],
    "pc-exchange-file-not-found": [
      "파일을 찾지 못했어요. 옮기거나 지웠는지 확인하고 다시 골라 주세요.",
      "Could not find the file. Check whether it was moved or deleted, then pick it again.",
    ],
    "pc-exchange-pc-unavailable": [
      "PC에서 답이 없어요. PC가 켜져 있고 인터넷에 연결돼 있는지 확인해 주세요.",
      "Your PC is not answering. Check that it is on and connected to the internet.",
    ],
    "pc-exchange-file-unsupported": [
      "이 형식의 파일은 가져올 수 없어요. 다른 형식으로 저장해서 다시 골라 주세요.",
      "This file format cannot be brought in. Save it in another format and pick it again.",
    ],
  };
  for (const key of Object.keys(expected)) {
    const ko = copyFrom(koBlock, key);
    const en = copyFrom(enBlock, key);
    check(`${key} carries the exact Korean and English wording`,
      ko === expected[key][0] && en === expected[key][1]
      && !/경로|HTTP|디스패치|라우트/.test(ko),
      `${ko} | ${en}`);
  }
  check("the size sentence names 20MB", copyOf("pc-exchange-file-too-large").includes("20MB"), copyOf("pc-exchange-file-too-large"));

  const failures = results.filter((row) => !row.ok);
  for (const row of results) {
    console.log(`PC_PICK_REASON_CHECK ${row.name} ${row.ok ? "PASS" : "FAIL " + row.detail}`);
  }
  console.log(failures.length ? "PC_PICK_REASON=FAIL" : "PC_PICK_REASON=PASS");
  process.exitCode = failures.length ? 1 : 0;
}

void main();
