// #5573 step 1 browser harness for pc-connect-flow.js, run by node from pytest.
// A minimal DOM and a scripted fetch: the one connect flow is exercised for
// real. The checks are the 2026-10-29 owner redesign's contract — a first-time
// account (zero PCs) gets one modal whose single press downloads the connect
// program and whose wait closes itself when the server sees the PC; an account
// that already has a PC never sees the modal, only one line; and the popover
// carries names, states and the one action into the device manager's drive
// list — never an identity, drive or folder field.
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const SOURCE = process.argv[2];
const script = fs.readFileSync(SOURCE, "utf8");
// #7962: the guide reads its 10-minute clock from the shared module index.html
// loads before it. The harness loads it too, and from the real static folder,
// so a temporary copy of the guide still has the same dependency behind it.
const dependency = fs.readFileSync(
  path.join(__dirname, "..", "static", "pc-install-deadline.js"), "utf8");
const displayDependency = fs.readFileSync(
  path.join(__dirname, "..", "static", "pc-connection-display.js"), "utf8");
const retryDependency = fs.readFileSync(
  path.join(__dirname, "..", "static", "pc-connect-retry.js"), "utf8");

class El {
  constructor(tag, className, text) {
    this.tagName = String(tag).toUpperCase();
    this.children = [];
    this.attrs = {};
    this.dataset = {};
    this.text = "";
    this.hidden = false;
    this.listeners = {};
    this.className = "";
    this.style = {};
    this.parent = null;
    this.isConnected = true;
    if (className) this.className = String(className);
    if (text !== undefined) this.textContent = text;
  }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map((c) => c.textContent).join(""); }
  set id(value) { this.attrs.id = String(value); }
  get id() { return this.attrs.id || ""; }
  append(...nodes) {
    for (const n of nodes) if (n) { n.parent = this; this.children.push(n); }
  }
  replaceChildren(...nodes) { this.children = []; this.text = ""; this.append(...nodes); }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return this.attrs[name] === undefined ? null : this.attrs[name]; }
  addEventListener(name, handler) { (this.listeners[name] ||= []).push(handler); }
  focus() {}
  getBoundingClientRect() {
    return { top: 8, left: 8, right: 200, bottom: 40, width: 192, height: 32 };
  }
  click() {
    // An anchor with a download attribute is the browser's own file hand-off:
    // the harness records what was handed over instead of navigating.
    if (this.download) (globalThis.downloads ||= []).push({ name: this.download, url: this.href });
    for (const h of this.listeners.click || []) h({});
  }
  matchesClass(cls) { return String(this.className || "").split(/\s+/).includes(cls); }
  matchesAttr(sel) {
    const bracket = sel.match(/^\[([a-zA-Z-]+)(?:="([^"]*)")?\]$/);
    if (!bracket) return false;
    const value = this.attrs[bracket[1]];
    if (bracket[2] === undefined) return value !== undefined;
    return String(value) === bracket[2];
  }
  matchesSelector(sel) {
    if (sel.startsWith("#")) return this.attrs.id === sel.slice(1);
    if (sel.startsWith(".")) return this.matchesClass(sel.slice(1));
    return this.matchesAttr(sel);
  }
  querySelectorAll(sel) { return this.ids().filter((n) => n.matchesSelector(sel)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  allText() { return [this.text, ...this.children.map((c) => c.allText())].join(" "); }
  ids() { return [this, ...this.children.flatMap((c) => c.ids())]; }
}

function makeDom(responses, options = {}) {
  const body = new El("body");
  const chip = new El("button");
  chip.id = "composerPcStatus";
  const face = new El("span", "composer-pc-status-face");
  const label = new El("span");
  face.append(label);
  chip.append(face);
  const starter = new El("button");
  starter.id = "pcConnectStarter";
  const strong = new El("strong", null, "컴퓨터 연결");
  const small = new El("small", null, "연결 상태를 확인하는 중…");
  small.setAttribute("data-pc-connect-state", "");
  const starterInner = new El("span");
  starterInner.append(strong, small);
  starter.append(starterInner);
  const managerToggle = new El("button");
  managerToggle.id = "clawDeviceManagerToggle";
  managerToggle.clicks = 0;
  managerToggle.addEventListener("click", () => { managerToggle.clicks += 1; });
  body.append(chip, starter, managerToggle);
  const root = new El("html");
  root.lang = options.lang || "ko";
  const calls = [];
  const downloads = [];
  const store = options.store || {};
  const events = [];
  const windowListeners = {};
  const documentObj = {
    documentElement: root,
    readyState: "complete",
    activeElement: null,
    body,
    createElement: (tag) => new El(tag),
    getElementById: (id) => body.ids().find((n) => n.attrs.id === id) || null,
    querySelector: (sel) => body.querySelectorAll(sel)[0] || null,
    addEventListener: () => {},
  };
  const fetchImpl = async (url, options2) => {
    calls.push({ url, method: options2?.method || "GET", body: options2?.body });
    const method = options2?.method || "GET";
    let reply = responses[`${method} ${url}`];
    if (reply === undefined) reply = responses[`${method} *`];
    if (reply === undefined) reply = { status: 404, body: {} };
    if (typeof reply === "function") reply = await reply(calls.length);
    // A scripted network failure: the module's own catch arm, not a status code.
    if (reply && reply.networkError) throw new TypeError("Failed to fetch");
    const payload = typeof reply.text === "string"
      ? reply.text : JSON.stringify(reply.body ?? {});
    const encoded = new TextEncoder().encode(typeof reply.bytes === "string" ? reply.bytes : payload);
    return {
      ok: reply.status >= 200 && reply.status < 300,
      status: reply.status,
      headers: {
        get: (name) => (reply.headers || {})[String(name).toLowerCase()] ?? null,
      },
      json: async () => {
        if (typeof reply.bytes === "string") throw new Error("not json");
        return reply.body ?? {};
      },
      arrayBuffer: async () => encoded.buffer.slice(encoded.byteOffset,
        encoded.byteOffset + encoded.byteLength),
      body: {
        getReader: () => {
          let sent = false;
          return {
            read: async () => (sent ? { done: true }
              : (sent = true, { done: false, value: encoded })),
            cancel: async () => {},
          };
        },
      },
    };
  };
  const windowObj = {
    addEventListener: (type, handler) => { (windowListeners[type] ||= []).push(handler); },
    dispatchEvent: (event) => {
      events.push(event);
      for (const handler of windowListeners[event.type] || []) handler(event);
      return true;
    },
    innerWidth: 1280,
    padiemPcConnectFlow: undefined,
    PADIEM_PC_CONNECT_POLL_MS: (options.fakeClock && options.pollMs) || 1,
    PADIEM_PC_CONNECT_CLOSE_MS: 5,
    localStorage: {
      getItem: (key) => (key in store ? store[key] : null),
      setItem: (key, value) => { store[key] = value; },
    },
  };
  let objectUrls = 0;
  /* #8028: a controllable clock for the deadline scenarios. Timers and
   * Date.now() inside the sandbox step only when advance() runs, so 3-minute
   * and 10-minute waits elapse without real waiting. */
  const clock = options.fakeClock ? { now: Date.now(), seq: 0, timers: [] } : null;
  const setTimeoutFake = (cb, ms) => {
    const id = ++clock.seq;
    clock.timers.push({ id, cb, ms: Math.max(0, Number(ms) || 0), repeat: false, due: clock.now + (Number(ms) || 0), active: true });
    return id;
  };
  const setIntervalFake = (cb, ms) => {
    const id = ++clock.seq;
    const period = Math.max(1, Number(ms) || 1);
    clock.timers.push({ id, cb, ms: period, repeat: true, due: clock.now + period, active: true });
    return id;
  };
  const clearTimer = (id) => {
    const timer = clock.timers.find((entry) => entry.id === id);
    if (timer) timer.active = false;
  };
  const advance = async (ms) => {
    if (!clock) return;
    clock.now += ms;
    let guard = 0;
    for (;;) {
      const due = clock.timers.filter((t) => t.active && t.due <= clock.now)
        .sort((a, b) => (a.due - b.due) || (a.id - b.id));
      if (!due.length) break;
      if (++guard > 100000) throw new Error("clock runaway");
      const timer = due[0];
      if (timer.repeat) { timer.due += timer.ms; } else { timer.active = false; }
      await timer.cb();
    }
    await new Promise((resolve) => setTimeout(resolve, 0));
  };
  const sandbox = {
    document: documentObj, window: windowObj, fetch: fetchImpl, calls,
    AbortController, TextDecoder, TextEncoder, CustomEvent,
    setTimeout: clock ? setTimeoutFake : setTimeout,
    clearTimeout: clock ? clearTimer : clearTimeout,
    setInterval: clock ? setIntervalFake : setInterval,
    clearInterval: clock ? clearTimer : clearInterval,
    Blob: class { constructor(parts) { this.parts = parts; } },
    URL: {
      createObjectURL: (blob) => { objectUrls += 1; (globalThis.blobs ||= {})[`blob:${objectUrls}`] = blob; return `blob:${objectUrls}`; },
      revokeObjectURL: () => {},
    },
    MutationObserver: class { observe() {} },
    console, JSON, Object, Array, Promise, String, Number, Math, Date, encodeURIComponent,
  };
  if (clock) {
    const RealDate = Date;
    sandbox.Date = class FakeDate extends RealDate { static now() { return clock.now; } };
  }
  globalThis.downloads = downloads;
  globalThis.blobs = {};
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(dependency, sandbox);
  vm.runInContext(displayDependency, sandbox);
  vm.runInContext(retryDependency, sandbox);
  vm.runInContext(script, sandbox);
  return { body, chip, starter, managerToggle, calls, downloads, store, events, sandbox,
    window: windowObj, blobs: globalThis.blobs, advance, clock };
}

const LINK = {
  link_id: "pclink_0123456789abcdef0123456789abcdef",
  mesh_node_id: "node/meshdomain/mesh-pc-09",
  label: "집 PC",
  state: "active",
  online: true,
  connection_state: "ready",
  last_seen_at: "2026-11-02T10:30:00Z",
  roots: [{ root_ref: "pcroot_0123456789abcdef", label: "견적", path: "C:/Users/me/견적",
            state: "active", approved_at: "2026-10-27T01:00:00Z" }],
};
const PAUSED_LINK = {
  link_id: "pclink_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  mesh_node_id: "node/meshdomain/mesh-pc-10",
  label: "회사 노트북",
  state: "paused",
  online: false,
  connection_state: "paused",
  last_seen_at: "2026-11-02T09:45:00Z",
  roots: [],
};

const OFFLINE_LINK = {
  link_id: "pclink_cccccccccccccccccccccccccccccccc",
  mesh_node_id: "node/meshdomain/mesh-pc-11",
  label: "사무실 PC",
  state: "active",
  online: false,
  connection_state: "offline",
  last_seen_at: "2026-11-02T09:00:00Z",
  roots: [],
};

const results = [];
const settle = async (rounds = 8) => {
  for (let index = 0; index < rounds; index += 1) {
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
};
const dwell = async (ms = 60) => { await new Promise((resolve) => setTimeout(resolve, ms)); };
function check(name, condition, detail) {
  results.push({ name, ok: Boolean(condition), detail: condition ? "" : String(detail ?? "") });
}

async function main() {
  const programBytes = "MZ\u0090\u0003!PE\u0000\u0000 PADIEM PC CONNECT\r\n"
    + "PADIEMTRAILER:PADIEM-PC-CONNECT-1\r\nPADIEMTAG:pd-1234abcd\r\n"
    + "PADIEMURL:https://mesh.example.net/meshagents?id=101\r\n";
  const scriptText = "# PADIEM PC 자동 연결\n$PairingTag = 'pd-1234abcd'\n";
  const installExpiry = new Date(Date.now() + 10 * 60 * 1000).toISOString();

  // -- the first-time account: zero PCs --------------------------------------
  let seen = [];
  const first = makeDom({
    "GET *": () => ({ status: 200, body: { ok: true, links: seen, codes: [] } }),
    "POST /api/pc/pairings/install-exe": { status: 200, bytes: programBytes,
      headers: { "x-pc-pairing-code-id": "pcpair_exe01",
        "x-pc-pairing-expires-at": installExpiry } },
    "POST /api/pc/pairings/install-file": { status: 200, text: scriptText,
      headers: { "x-pc-pairing-code-id": "pcpair_file01",
        "x-pc-pairing-expires-at": installExpiry } },
  });
  await settle();
  check("boot publishes the PC-list state (disconnected for an empty list)",
    first.events.some((event) => event.type === "padiem:pc-pairing-state"
      && event.detail && event.detail.state === "none" && event.detail.read === "ok"),
    JSON.stringify(first.events.map((event) => event.type)));
  const chipAction = first.chip.querySelector(".pc-connect-chip-action");
  check("the composer chip gains the connect affordance when no PC is connected",
    chipAction && chipAction.allText().includes("연결하기") && chipAction.hidden === false,
    chipAction ? JSON.stringify({ text: chipAction.allText(), hidden: chipAction.hidden }) : "no affordance");
  check("the starter card's status line is painted from the PC list",
    (first.starter.querySelector("[data-pc-connect-state]") || { allText: () => "" }).allText()
      .includes("연결 안 됨") === true,
    first.starter.allText());

  const openResult = await first.window.PadiemPcConnectFlow.open();
  const modal = first.body.querySelectorAll(".pc-connect-backdrop")[0] || null;
  check("open() with no PC shows the modal with the owner's three lines",
    openResult === "modal"
    && modal && modal.hidden === false
    && modal.allText().includes("이 컴퓨터를 연결할게요")
    && modal.allText().includes("처음 한 번만 작은 프로그램을 설치해요")
    && modal.allText().includes("설치하고 연결하기"),
    modal ? modal.allText() : "no modal");

  const installButton = modal.querySelector(".pc-connect-install");
  installButton.click();
  await settle();
  check("one press downloads the connect program with the account tag",
    first.downloads.length === 1
    && first.downloads[0].name === "padiem-pc-connect.exe"
    && new TextDecoder().decode(first.blobs[first.downloads[0].url]?.parts?.[0] ?? new ArrayBuffer(0))
      .includes("PADIEMTAG:pd-1234abcd"),
    JSON.stringify(first.downloads));
  const runLine = modal.querySelector(".pc-connect-run");
  const warnLine = modal.querySelector(".pc-connect-warn");
  const waitLine = modal.querySelector(".pc-connect-wait");
  check("the modal then tells the two remaining presses",
    runLine && runLine.hidden === false && runLine.allText().includes("[예]를 누르면 끝나요")
    && warnLine && warnLine.hidden === false && warnLine.allText().includes("[추가 정보] → [실행]"),
    modal.allText());
  check("the wait says the card re-checks by itself",
    waitLine && waitLine.hidden === false && waitLine.allText().includes("자동으로"),
    modal.allText());
  const deadlineLine = modal.querySelector(".pc-connect-deadline");
  check("the downloaded file shows the server's 10-minute window and the remaining time",
    deadlineLine && deadlineLine.hidden === false
    && deadlineLine.allText().includes("10분 안에 여세요")
    && deadlineLine.allText().includes("남은 시간"),
    deadlineLine ? deadlineLine.allText() : "no deadline");

  seen = [LINK];
  await dwell(80);
  const doneLine = modal.querySelector(".pc-connect-done");
  check("the wait turns into 연결됐어요 ✓ (이름) by itself when the server sees the PC",
    doneLine && doneLine.hidden === false && doneLine.allText().includes("연결됐어요 ✓")
      && doneLine.allText().includes("(집 PC)"),
    modal.allText());
  check("the flow leaves no browser persistence behind (the server list is the only memory)",
    (() => { try { return Object.keys(first.store).length === 0; } catch (_) { return false; } })(),
    JSON.stringify(first.store));
  check("the connected event fires for the request lane",
    first.events.some((event) => event.type === "padiem:pc-connected"
      && event.detail && event.detail.link && event.detail.link.link_id === LINK.link_id),
    JSON.stringify(first.events.map((event) => event.type)));
  await dwell(30);
  check("the modal closes itself without a click",
    modal.hidden === true, JSON.stringify({ hidden: modal.hidden }));

  // -- the install expired while the wait was running -------------------------
  const expiredCode = {
    code_id: "pcpair_expired01",
    state: "expired",
    install_token_state: "expired",
  };
  const expired = makeDom({
    "GET *": { status: 200, body: { ok: true, links: [], codes: [expiredCode] } },
    "POST /api/pc/pairings/install-exe": { status: 200, bytes: programBytes,
      headers: { "x-pc-pairing-code-id": "pcpair_expired01",
        "x-pc-pairing-expires-at": installExpiry } },
  });
  await settle();
  await expired.window.PadiemPcConnectFlow.open();
  const expiredModal = expired.body.querySelectorAll(".pc-connect-backdrop")[0];
  expiredModal.querySelector(".pc-connect-install").click();
  await dwell(80);
  const expiredBox = expiredModal.querySelector(".pc-connect-expired-copy");
  const redownload = expiredModal.querySelector(".pc-connect-redownload");
  check("an expired code replaces the wait with the recovery sentence and 다시 받기",
    expiredBox && expiredBox.hidden === false
    && expiredBox.allText().includes("설치 파일 시간이 지났어요")
    && expiredBox.allText().includes("10분 안에 다시 열어")
    && redownload && redownload.hidden === false,
    expiredModal.allText());
  const downloadsBeforeRetry = expired.downloads.length;
  redownload.click();
  await settle();
  check("다시 받기 downloads a fresh file instead of leaving the expired one in place",
    expired.downloads.length === downloadsBeforeRetry + 1,
    JSON.stringify(expired.downloads));

  // -- #8028: the deadline survives the poll cap ---------------------------------
  /* Polling stops after POLL_MAX_ROUNDS (4초 × 45 = 3분). Previously the
   * 만료 타이머까지 함께 꺼져서 10분 뒤 만료 화면에 도달하지 못했다.
   * 폴링 횟수 상한은 그대로(서버 부하 추가 없음)이면서 타이머는 만료까지
   * 살아 있어야 한다. 가짜 시계만으로 3분·10분을 서로 증명한다. */
  const waiting = makeDom({
    "GET *": () => ({ status: 200, body: { ok: true, links: [], codes: [] } }),
    "POST /api/pc/pairings/install-exe": { status: 200, bytes: programBytes,
      headers: { "x-pc-pairing-code-id": "pcpair_wait01",
        "x-pc-pairing-expires-at": new Date(Date.now() + 10 * 60 * 1000).toISOString() } },
  }, { fakeClock: true, pollMs: 4000 });
  await settle();
  await waiting.window.PadiemPcConnectFlow.open();
  const waitingModal = waiting.body.querySelectorAll(".pc-connect-backdrop")[0];
  waitingModal.querySelector(".pc-connect-install").click();
  await settle();
  await waiting.advance(180000);
  await settle();
  const waitingWaitLine = waitingModal.querySelector(".pc-connect-wait");
  const waitingDeadlineLine = waitingModal.querySelector(".pc-connect-deadline");
  const waitingExpired = waitingModal.querySelector(".pc-connect-expired-copy");
  check("fake clock: after 3 minutes the wait still shows the remaining time and no expiry",
    waitingWaitLine && waitingWaitLine.hidden === false
    && waitingDeadlineLine && waitingDeadlineLine.hidden === false
    && waitingDeadlineLine.allText().includes("10분 안에 여세요")
    && waitingDeadlineLine.allText().includes("남은 시간")
    && waitingExpired && waitingExpired.hidden === true,
    waitingModal.allText());
  const waitingGets = waiting.calls.filter((call) => call.method === "GET").length;
  await waiting.advance(60000);
  await settle();
  const waitingGetsLater = waiting.calls.filter((call) => call.method === "GET").length;
  check("fake clock: polling stops at the cap and never asks the server again after",
    waitingGetsLater === waitingGets,
    JSON.stringify({ waitingGets, waitingGetsLater }));
  await waiting.advance(601000);
  await settle();
  const waitingExpiredBox = waitingModal.querySelector(".pc-connect-expired-copy");
  const waitingRedownload = waitingModal.querySelector(".pc-connect-redownload");
  check("fake clock: at 10 minutes the wait becomes the expiry sentence and 다시 받기",
    waitingExpiredBox && waitingExpiredBox.hidden === false
    && waitingExpiredBox.allText().includes("설치 파일 시간이 지났어요")
    && waitingExpiredBox.allText().includes("10분 안에 다시 열어")
    && waitingRedownload && waitingRedownload.hidden === false,
    waitingModal.allText());

  // -- #8915: a deadline that is already past on arrival -----------------------
  /* The download answer itself can carry a stamp that is already history (a
   * very slow link, a long-open window). rememberInstall's paint routes it to
   * the expired notice; the wait phase must not paint over it. */
  const prepaid = makeDom({
    "GET *": { status: 200, body: { ok: true, links: [], codes: [] } },
    "POST /api/pc/pairings/install-exe": { status: 200, bytes: programBytes,
      headers: { "x-pc-pairing-code-id": "pcpair_prepaid01",
        "x-pc-pairing-expires-at": new Date(Date.now() - 60 * 1000).toISOString(),
        "date": new Date(Date.now() - 30 * 1000).toUTCString() } },
  });
  await settle();
  await prepaid.window.PadiemPcConnectFlow.open();
  const prepaidModal = prepaid.body.querySelectorAll(".pc-connect-backdrop")[0];
  prepaidModal.querySelector(".pc-connect-install").click();
  await dwell(80);
  const prepaidExpired = prepaidModal.querySelector(".pc-connect-expired-copy");
  const prepaidRedownload = prepaidModal.querySelector(".pc-connect-redownload");
  const prepaidRun = prepaidModal.querySelector(".pc-connect-run");
  check("an already-past deadline lands in the expired notice, never stuck on 설치 중",
    prepaidExpired && prepaidExpired.hidden === false
    && prepaidExpired.allText().includes("설치 파일 시간이 지났어요")
    && prepaidRedownload && prepaidRedownload.hidden === false
    && prepaidRun && prepaidRun.hidden === true,
    prepaidModal.allText());
  const prepaidGets = prepaid.calls.filter((call) => call.method === "GET").length;
  await dwell(60);
  check("the expired-on-arrival install starts no wait and no poll",
    prepaid.calls.filter((call) => call.method === "GET").length === prepaidGets
    && (prepaidModal.querySelector(".pc-connect-wait") || {}).hidden !== false,
    JSON.stringify(prepaid.calls));

  // -- #8915: a skewed PC clock judges the deadline in server time -------------
  /* The response's Date header is the server's clock; a PC clock 20 minutes
   * ahead must not kill a fresh file, and the countdown still completes. */
  const skewed = makeDom({
    "GET *": { status: 200, body: { ok: true, links: [], codes: [] } },
    "POST /api/pc/pairings/install-exe": { status: 200, bytes: programBytes,
      headers: { "x-pc-pairing-code-id": "pcpair_skew01",
        "x-pc-pairing-expires-at": new Date(Date.now() + 10 * 60 * 1000).toISOString(),
        "date": new Date().toUTCString() } },
  }, { fakeClock: true, pollMs: 4000 });
  skewed.clock.now += 20 * 60 * 1000;
  await settle();
  await skewed.window.PadiemPcConnectFlow.open();
  const skewedModal = skewed.body.querySelectorAll(".pc-connect-backdrop")[0];
  skewedModal.querySelector(".pc-connect-install").click();
  await settle();
  const skewedDeadline = skewedModal.querySelector(".pc-connect-deadline");
  const skewedExpired = skewedModal.querySelector(".pc-connect-expired-copy");
  const skewedRun = skewedModal.querySelector(".pc-connect-run");
  check("a PC clock 20 minutes ahead still sees the fresh file's remaining time",
    skewedRun && skewedRun.hidden === false
    && skewedDeadline && skewedDeadline.hidden === false
    && skewedDeadline.allText().includes("남은 시간")
    && skewedExpired && skewedExpired.hidden === true,
    skewedModal.allText());
  await skewed.advance(601000);
  await settle();
  const skewedExpiredLater = skewedModal.querySelector(".pc-connect-expired-copy");
  check("the skewed clock's countdown still completes into the expired notice",
    skewedExpiredLater && skewedExpiredLater.hidden === false
    && skewedExpiredLater.allText().includes("설치 파일 시간이 지났어요"),
    skewedModal.allText());

  // -- #8028: a connection stops the flow immediately ------------------------------
  let seen2 = [];
  const connected = makeDom({
    "GET *": () => ({ status: 200, body: { ok: true, links: seen2, codes: [] } }),
    "POST /api/pc/pairings/install-exe": { status: 200, bytes: programBytes,
      headers: { "x-pc-pairing-code-id": "pcpair_conn01",
        "x-pc-pairing-expires-at": new Date(Date.now() + 10 * 60 * 1000).toISOString() } },
  }, { fakeClock: true, pollMs: 4000 });
  await settle();
  await connected.window.PadiemPcConnectFlow.open();
  const connectedModal = connected.body.querySelectorAll(".pc-connect-backdrop")[0];
  connectedModal.querySelector(".pc-connect-install").click();
  await settle();
  seen2 = [LINK];
  await connected.advance(20000);
  await settle();
  const connectedDone = connectedModal.querySelector(".pc-connect-done");
  check("fake clock: a connection stops the flow immediately",
    connectedDone && connectedDone.hidden === false
    && connectedDone.allText().includes("연결됐어요 ✓"),
    connectedModal.allText());
  const connectedGets = connected.calls.filter((call) => call.method === "GET").length;
  await connected.advance(900000);
  await settle();
  const connectedExpired = connectedModal.querySelector(".pc-connect-expired-copy");
  const connectedGetsLater = connected.calls.filter((call) => call.method === "GET").length;
  check("fake clock: after connect the deadline timer never repaints the expiry",
    connectedExpired && connectedExpired.hidden === true
    && connectedGetsLater === connectedGets,
    JSON.stringify({ modal: connectedModal.allText(), connectedGets, connectedGetsLater }));

  // -- the account that already has a PC --------------------------------------
  const second = makeDom({
    "GET *": { status: 200, body: { ok: true, links: [LINK], codes: [] } },
    "POST /api/pc/pairings/install-exe": { status: 200, bytes: programBytes },
  });
  await settle();
  check("open() with a connected PC never opens the modal — one line instead",
    await second.window.PadiemPcConnectFlow.open() === "connected"
    && !second.body.querySelectorAll(".pc-connect-backdrop").some((n) => n.hidden === false)
    && second.downloads.length === 0
    && (second.body.querySelector(".pc-connect-note") || { allText: () => "" }).allText().includes("내 컴퓨터 연결됨 ✓"),
    JSON.stringify({ downloads: second.downloads, note: (second.body.querySelector(".pc-connect-note") || { allText: () => "" }).allText() }));
  check("the chip's connect affordance hides once a PC is connected",
    (second.chip.querySelector(".pc-connect-chip-action") || {}).hidden === true,
    JSON.stringify(second.chip.allText()));

  // -- refusals read as refusals ----------------------------------------------
  const noProgram = makeDom({
    "GET *": { status: 200, body: { ok: true, links: [], codes: [] } },
    "POST /api/pc/pairings/install-exe": { status: 503,
      body: { ok: false, error: { code: "pc_pairing_connect_exe_unavailable" } } },
    "POST /api/pc/pairings/install-file": { status: 200, text: scriptText },
  });
  await settle();
  await noProgram.window.PadiemPcConnectFlow.open();
  noProgram.body.querySelectorAll(".pc-connect-backdrop")[0].querySelector(".pc-connect-install").click();
  await settle();
  check("a missing program falls back to the .ps1 install file",
    noProgram.downloads.length === 1 && noProgram.downloads[0].name === "padiem-pc-connect.ps1"
    && noProgram.body.querySelectorAll(".pc-connect-backdrop")[0].allText().includes("[예]를 누르면 끝나요"),
    JSON.stringify(noProgram.downloads));

  const signedOut = makeDom({
    "GET *": { status: 200, body: { ok: true, links: [], codes: [] } },
    "POST /api/pc/pairings/install-exe": { status: 401,
      body: { ok: false, error: { code: "unauthorized" } } },
  });
  await settle();
  await signedOut.window.PadiemPcConnectFlow.open();
  signedOut.body.querySelectorAll(".pc-connect-backdrop")[0].querySelector(".pc-connect-install").click();
  await settle();
  check("a refused sign-in is said and downloads nothing",
    signedOut.downloads.length === 0
    && signedOut.body.querySelectorAll(".pc-connect-backdrop")[0].allText().includes("로그인"),
    JSON.stringify(signedOut.downloads));

  const notReady = makeDom({
    "GET *": { status: 200, body: { ok: true, links: [], codes: [] } },
    "POST /api/pc/pairings/install-exe": { status: 503,
      body: { ok: false, error: { code: "pc_pairing_not_ready" } } },
  });
  await settle();
  await notReady.window.PadiemPcConnectFlow.open();
  notReady.body.querySelectorAll(".pc-connect-backdrop")[0].querySelector(".pc-connect-install").click();
  await settle();
  const notReadyModal = notReady.body.querySelectorAll(".pc-connect-backdrop")[0];
  check("a not-ready server reads as 준비 중, never as 연결됐어요",
    notReadyModal.allText().includes("아직 준비 중")
    && !notReadyModal.allText().includes("연결됐어요"),
    notReadyModal.allText());

  // -- the card never calls a state it did not read "연결 안 됨" ----------------
  const cardLine = (dom) => (dom.starter.querySelector("[data-pc-connect-state]")
    || { allText: () => "<no line>" }).allText();

  const serverDown = makeDom({
    "GET *": { status: 500, body: { ok: false, error: { code: "internal_error" } } },
  });
  await settle();
  check("a 500 on the pairing list reads as 확인 실패, never as 연결 안 됨",
    cardLine(serverDown).includes("확인 실패") && !cardLine(serverDown).includes("연결 안 됨"),
    cardLine(serverDown));

  const networkDown = makeDom({ "GET *": { status: 0, networkError: true } });
  await settle();
  check("a network failure reads as 확인 실패, never as 연결 안 됨",
    cardLine(networkDown).includes("확인 실패") && !cardLine(networkDown).includes("연결 안 됨"),
    cardLine(networkDown));

  const preparing = makeDom({
    "GET *": { status: 503, body: { ok: false, error: { code: "pc_pairing_not_ready" } } },
  });
  await settle();
  check("a not-ready pairing surface is not painted as an absent PC",
    !cardLine(preparing).includes("연결 안 됨") && cardLine(preparing).includes("확인"),
    cardLine(preparing));

  const lostAfterGoodRead = makeDom({
    "GET *": (call) => (call === 1
      ? { status: 200, body: { ok: true, links: [LINK], codes: [] } }
      : { status: 500, body: { ok: false, error: { code: "internal_error" } } }),
  });
  await settle();
  check("while the list was readable the same card said 연결됨",
    cardLine(lostAfterGoodRead).includes("연결됨"), cardLine(lostAfterGoodRead));
  await lostAfterGoodRead.window.PadiemPcConnectFlow.refresh();
  await settle();
  check("after a good read a failure says 확인 실패 · 다시 시도 and drops no claim",
    cardLine(lostAfterGoodRead).includes("확인 실패")
    && !cardLine(lostAfterGoodRead).includes("연결 안 됨")
    && !cardLine(lostAfterGoodRead).includes("연결됨"),
    cardLine(lostAfterGoodRead));

  // -- the composer chip's connect affordance follows the same rule -----------
  const chipState = (dom) => {
    const action = dom.chip.querySelector(".pc-connect-chip-action") || { hidden: null, text: "" };
    return { hidden: action.hidden, text: action.allText(), display: dom.chip.dataset.pcConnectDisplay };
  };
  check("a 500 does not offer 연결하기 on the chip and shows the failure line",
    chipState(serverDown).hidden === true && chipState(serverDown).display === "check_failed",
    JSON.stringify(chipState(serverDown)));
  check("a network failure does not offer 연결하기 on the chip and shows the failure line",
    chipState(networkDown).hidden === true && chipState(networkDown).display === "check_failed",
    JSON.stringify(chipState(networkDown)));
  check("a not-ready pairing surface does not offer 연결하기 on the chip",
    chipState(preparing).hidden === true, JSON.stringify(chipState(preparing)));
  check("a chip that lost an earlier good read says failed, not connect",
    chipState(lostAfterGoodRead).hidden === true
    && chipState(lostAfterGoodRead).display === "check_failed",
    JSON.stringify(chipState(lostAfterGoodRead)));
  const emptyRead = makeDom({ "GET *": { status: 200, body: { ok: true, links: [], codes: [] } } });
  await settle();
  check("the read-empty chip still offers 연결하기 (unchanged path)",
    chipState(emptyRead).hidden === false && chipState(emptyRead).text.includes("연결하기")
    && chipState(emptyRead).display === "none",
    JSON.stringify(chipState(emptyRead)));
  const offlineRead = makeDom({ "GET *": { status: 200, body: {
    ok: true, links: [OFFLINE_LINK], codes: [] } } });
  await settle();
  check("an agent that is not connected does not offer 연결하기 on the chip",
    chipState(offlineRead).hidden === true && chipState(offlineRead).display === "offline",
    JSON.stringify(chipState(offlineRead)));

  // -- the popover: names and states, nothing else -----------------------------
  const listed = makeDom({
    "GET *": { status: 200, body: { ok: true, links: [LINK, PAUSED_LINK, OFFLINE_LINK], codes: [] } },
  });
  await settle();
  listed.window.PadiemPcConnectFlow.togglePopover(listed.chip);
  const popover = listed.body.querySelectorAll(".pc-connect-popover")[0];
  check("the popover lists the PCs with their states, offline and last seen",
    popover && popover.hidden === false
    && popover.allText().includes("집 PC") && popover.allText().includes("연결됨")
    && popover.allText().includes("회사 노트북") && popover.allText().includes("일시 중지")
    && popover.allText().includes("사무실 PC")
    && popover.allText().includes("현재 연결 끊김")
    && popover.allText().includes("마지막 접속"),
    popover ? popover.allText() : "no popover");
  const driveEntry = popover.querySelector(".pc-connect-popover-drives");
  check("the popover carries the one action into the drive list",
    driveEntry && driveEntry.hidden === false && driveEntry.allText().includes("드라이브 보기"),
    driveEntry ? JSON.stringify({ text: driveEntry.allText(), hidden: driveEntry.hidden }) : "no entry");
  if (driveEntry) driveEntry.click();
  check("that action opens the existing device manager and closes the popover",
    listed.managerToggle.clicks === 1 && popover.hidden === true,
    JSON.stringify({ clicks: listed.managerToggle.clicks, hidden: popover.hidden }));
  check("the popover carries no identity, drive or folder field",
    !popover.allText().includes("node/meshdomain")
    && !popover.allText().includes("C:/Users")
    && !popover.ids().some((n) => String(n.className || "").split(/\s+/).some((cls) => [
      "pc-pairing-roots", "pc-pairing-root", "pc-pairing-path",
      "pc-pairing-menu", "pc-pairing-node"].includes(cls))),
    JSON.stringify(popover.ids().map((n) => n.className)));

  // -- the standing security contracts -----------------------------------------
  check("every call is the pairing surface",
    first.calls.every((call) => call.url.startsWith("/api/pc/pairings")),
    JSON.stringify(first.calls));
  check("no pairing code ever reaches a URL",
    [...first.calls, ...listed.calls].every((call) => !call.url.includes("pd-1234abcd")
      && !call.url.includes("K7QM2XTR9F4B")),
    JSON.stringify([...first.calls, ...listed.calls]));

  await require("./pc_helper_direct_checks.js").modal(makeDom, check);
  const failures = results.filter((row) => !row.ok);
  for (const row of results) {
    console.log(`PC_CONNECT_FLOW_CHECK ${row.name} ${row.ok ? "PASS" : "FAIL " + row.detail}`);
  }
  console.log(failures.length ? "PC_CONNECT_FLOW=FAIL" : "PC_CONNECT_FLOW=PASS");
  process.exitCode = failures.length ? 1 : 0;
}

void main();
