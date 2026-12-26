// #5573 browser harness for pc-pairing-card.js, run by node from pytest.
// A minimal DOM and a scripted fetch: the module is exercised for real. The
// checks are the 2026-10-29 owner redesign's contract — one offer, one run
// guide, a self-updating wait, a two-PC list with a per-row menu, and the
// identity/folder-approval UI that stays off the screen while its server
// features stay in the module.
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const SOURCE = process.argv[2];
const script = fs.readFileSync(SOURCE, "utf8");
// #7962: the card reads its 10-minute clock from the shared module index.html
// loads before it. The harness loads it too, and from the real static folder,
// so a temporary copy of the card still has the same dependency behind it.
const dependency = fs.readFileSync(
  path.join(__dirname, "..", "static", "pc-install-deadline.js"), "utf8");
const connectionDisplay = fs.readFileSync(
  path.join(__dirname, "..", "static", "pc-connection-display.js"), "utf8");
const shareApproval = fs.readFileSync(
  path.join(__dirname, "..", "static", "pc-pairing-share-approval.js"), "utf8");

class El {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.children = [];
    this.attrs = {};
    this.dataset = {};
    this.text = "";
    this.hidden = false;
    this.listeners = {};
    this.style = {};
    this.className = "";
    this.parent = null;
    this.isConnected = true;
  }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map((c) => c.textContent).join(""); }
  set id(value) { this.attrs.id = String(value); }
  get id() { return this.attrs.id || ""; }
  append(...nodes) {
    for (const n of nodes) if (n) { n.parent = this; this.children.push(n); }
  }
  replaceChildren(...nodes) { this.children = []; this.text = ""; this.append(...nodes); }
  // #8898: the reconnect module edits drawn rows with querySelector,
  // insertBefore and remove, so the stand-in DOM answers like one.
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  insertBefore(node, ref) {
    if (!ref) { this.append(node); return; }
    const at = this.children.indexOf(ref);
    if (at < 0) { this.append(node); return; }
    this.children.splice(at, 0, node); node.parent = this;
  }
  remove() {
    if (!this.parent) return;
    const at = this.parent.children.indexOf(this);
    if (at >= 0) this.parent.children.splice(at, 1);
    this.parent = null;
  }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  addEventListener(name, handler) { (this.listeners[name] ||= []).push(handler); }
  focus() {}
  click() {
    // An anchor with a download attribute is the browser's own file hand-off:
    // the harness records what was handed over instead of navigating.
    if (this.download) (globalThis.downloads ||= []).push({ name: this.download, url: this.href });
    for (const h of this.listeners.click || []) h({});
  }
  matchesClass(cls) { return String(this.className || "").split(/\s+/).includes(cls); }
  querySelectorAll(sel) {
    const cls = String(sel).replace(/^\./, "");
    return this.ids().filter((n) => n.matchesClass(cls));
  }
  closest(sel) {
    const cls = String(sel).replace(/^\./, "");
    let node = this;
    while (node) {
      if (node.matchesClass(cls)) return node;
      node = node.parent;
    }
    return null;
  }
  allText() { return [this.text, ...this.children.map((c) => c.allText())].join(" "); }
  ids() { return [this, ...this.children.flatMap((c) => c.ids())]; }
}

function makeDom(responses, options = {}) {
  const observers = [];
  const card = new El("div");
  card.attrs.id = "connectorComputerCard";
  const root = new El("html");
  root.lang = options.lang || "ko";
  const calls = [];
  const downloads = [];
  const confirmState = { value: false };
  const byId = { connectorComputerCard: card };
  const document = {
    documentElement: root,
    readyState: "complete",
    createElement: (tag) => new El(tag),
    getElementById: (id) => byId[id] || card.ids().find((n) => n.attrs.id === id) || null,
    addEventListener: () => {},
  };
  const fetchImpl = async (url, options) => {
    calls.push({ url, method: options?.method || "GET", body: options?.body });
    const method = options?.method || "GET";
    let reply = responses[`${method} ${url}`];
    if (reply === undefined) reply = responses[`${method} *`];
    if (reply === undefined) reply = { status: 500, body: {} };
    // A key may carry a function of the call count: the pairing poll re-reads
    // the same URL until the server "sees" the new PC, so the fixture has to
    // be able to change its answer between reads.
    if (typeof reply === "function") reply = await reply(calls.length);
    // A reply may carry `text` instead of a JSON body: the install file is a
    // file, and the card must treat it as one. `bytes` is the connect program -
    // the card must hand those exact bytes over, not a text decoding of them.
    const payload = typeof reply.text === "string"
      ? reply.text : JSON.stringify(reply.body ?? {});
    const encoded = new TextEncoder().encode(typeof reply.bytes === "string" ? reply.bytes : payload);
    return {
      ok: reply.status >= 200 && reply.status < 300,
      status: reply.status,
      // A real Response always carries headers; the install download names the
      // code it minted in one, so the stand-in has to answer like one.
      headers: {
        get: (name) => (reply.headers || {})[String(name).toLowerCase()] ?? null,
      },
      arrayBuffer: async () => encoded.buffer.slice(encoded.byteOffset,
        encoded.byteOffset + encoded.byteLength),
      json: async () => {
        if (typeof reply.bytes === "string") throw new Error("not json");
        return reply.body ?? {};
      },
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
  const window = {
    addEventListener: () => {},
    padiemPcPairing: undefined,
    ...(options.window || {}),
    // The poll cadence is a test seam in the module; one millisecond makes the
    // wait run on node's own timers within a settle window.
    PADIEM_PC_PAIRING_POLL_MS: 1,
    PadiemConfirmDialog: { confirm: async () => confirmState.value },
  };
  let objectUrls = 0;
  const { URL: NodeURL } = require("node:url");
  const sandbox = {
    document, window, fetch: fetchImpl, calls,
    AbortController, TextDecoder, TextEncoder,
    setTimeout, clearTimeout, setInterval, clearInterval,
    ...options.clock,
    Blob: class { constructor(parts) { this.parts = parts; } },
    URL: Object.assign(NodeURL, {
      createObjectURL: (blob) => { objectUrls += 1; (globalThis.blobs ||= {})[`blob:${objectUrls}`] = blob; return `blob:${objectUrls}`; },
      revokeObjectURL: () => {},
    }),
    // #8898: observers are recorded per makeDom and fired by hand, so the
    // reconnect module's row repaint runs like it does after a real draw.
    MutationObserver: class { constructor(cb) { observers.push(cb); } observe() {} },
    console, JSON, Object, Array, Promise, String, Number, Math, encodeURIComponent,
  };
  globalThis.downloads = downloads;
  globalThis.blobs = {};
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(dependency, sandbox);
  vm.runInContext(shareApproval, sandbox);
  vm.runInContext(connectionDisplay, sandbox);
  vm.runInContext(script, sandbox);
  // The directory detail module draws the row's smaller information line;
  // like the page, the harness loads it after the card itself.
  const detailSource = fs.readFileSync(
    path.join(__dirname, "..", "static", "pc-pairing-detail.js"), "utf8");
  vm.runInContext(detailSource, sandbox);
  // #8898: the reconnect module loads after the card, like index.html does.
  const reconnectSource = fs.readFileSync(
    path.join(__dirname, "..", "static", "pc-pairing-reconnect.js"), "utf8");
  vm.runInContext(reconnectSource, sandbox);
  return { card, calls, downloads, blobs: globalThis.blobs, sandbox, document, confirmState, observers };
}

const NODE_ID = "node/meshdomain/mesh-pc-09";
// User-copy contract: the owner card uses the same consent sentence the server
// validates and the admin screen shows. The check compares rendered copy, not
// source text.
const SHARE_CONSENT = "이 공유 폴더 안만 열린다";
// #9563: the button is the action, the consent sentence stays the server
// contract and renders as the small note beside the button.
const SHARE_OPEN_LABEL = "이 폴더 열기";
const SHARE_NOTE = "이 공유 폴더 안만 열립니다";
const SHARE_OPENED_LABEL = "열린 폴더";
const SHARE_CLOSE_LABEL = "닫기";
const SHARE_ROOT_REF = "pcroot_1111111111111111";
const SHARE_LABEL = "공유 이름";
const SHARE_PATH = "//fileserver/sharename";
const SHARE_CANDIDATE = {
  root_ref: SHARE_ROOT_REF, label: SHARE_LABEL, path: SHARE_PATH,
  mapped_drive: "Z:",
};
const LINK = {
  link_id: "pclink_0123456789abcdef0123456789abcdef",
  mesh_node_id: NODE_ID,
  label: "집 PC",
  state: "active",
  online: true,
  last_seen_at: "2026-11-02T10:30:00Z",
  roots: [{ root_ref: "pcroot_0123456789abcdef", label: "견적", path: "C:/Users/me/견적",
             state: "active", approved_at: "2026-10-27T01:00:00Z" }],
  share_candidates: [SHARE_CANDIDATE],
};
const PAUSED_LINK = {
  link_id: "pclink_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  mesh_node_id: "node/meshdomain/mesh-pc-10",
  label: "회사 노트북",
  state: "paused",
  online: false,
  last_seen_at: "2026-11-02T09:45:00Z",
  roots: [],
};

const OFFLINE_LINK = {
  link_id: "pclink_cccccccccccccccccccccccccccccccc",
  mesh_node_id: "node/meshdomain/mesh-pc-11",
  label: "사무실 PC",
  state: "active",
  online: false,
  last_seen_at: "2026-11-02T09:00:00Z",
  drivesStatus: "ready",
  drivesUpdatedAt: "2026-11-02T09:00:00Z",
  drives: [
    { path: "C:", name: "Windows", kind: "fixed", free_bytes: 100, total_bytes: 200 },
    { path: "D:", name: "Data", kind: "fixed", free_bytes: null, total_bytes: null },
  ],
  roots: [],
};

// #10484: a label carries the machine name and the owner's alias.
const ALIAS_LINK = {
  link_id: "pclink_eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
  mesh_node_id: "node/meshdomain/mesh-pc-13",
  label: "작업실-9 · 출장용",
  state: "active",
  online: true,
  last_seen_at: "2026-11-02T08:30:00Z",
  roots: [],
};

// #6694 (C): the older record of a computer that was re-paired under a new
// node. It stays in the server's list; the card shows the one live line.
const REPLACED_LINK = {
  link_id: "pclink_dddddddddddddddddddddddddddddddd",
  mesh_node_id: "node/meshdomain/mesh-pc-12",
  label: "교체된 PC",
  state: "replaced",
  superseded_at: "2026-11-02T08:00:00Z",
  superseded_by: "pclink_0123456789abcdef0123456789abcdef",
  roots: [],
};

const results = [];
const settle = async (rounds = 8) => {
  for (let index = 0; index < rounds; index += 1) {
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
};
const dwell = async (ms = 60) => { await new Promise((resolve) => setTimeout(resolve, ms)); };
const fireObservers = (observers) => {
  for (const cb of observers || []) cb([], null);
};
function check(name, condition, detail) {
  results.push({ name, ok: Boolean(condition), detail: condition ? "" : String(detail ?? "") });
}

async function main() {
  const scriptText = "# PADIEM PC 자동 연결\n$PairingTag = 'pd-1234abcd'\n";
  const installExpiry = new Date(Date.now() + 10 * 60 * 1000).toISOString();
  // The shape the route really hands back: program bytes, then the account's tag
  // and the deployment's own installer link written behind them.
  const programBytes = "MZ\u0090\u0003!PE\u0000\u0000 PADIEM PC CONNECT\r\n"
    + "PADIEMTRAILER:PADIEM-PC-CONNECT-1\r\nPADIEMTAG:pd-1234abcd\r\n"
    + "PADIEMURL:https://mesh.example.net/meshagents?id=101\r\n";

  // -- the empty card: one line, one button, one self-updating wait ----------
  let seen = [];
  const first = makeDom({
    "GET *": () => ({ status: 200, body: { ok: true, links: seen, codes: [] } }),
    "POST /api/pc/pairings": { status: 201, body: { ok: true, pairing: {
      code_id: "pcpair_abc", code: "K7QM2XTR9F4B", install_tag: "pd-1234abcd",
      expires_at: "2026-10-27T01:10:00Z" } } },
    "POST /api/pc/pairings/install-file": { status: 200, text: scriptText,
      headers: { "x-pc-pairing-code-id": "pcpair_file01",
        "x-pc-pairing-expires-at": installExpiry } },
    "POST /api/pc/pairings/install-exe": { status: 200, bytes: programBytes,
      headers: { "x-pc-pairing-code-id": "pcpair_exe01",
        "x-pc-pairing-expires-at": installExpiry } },
  });
  await settle();
  const section = first.card.ids().find((n) => n.attrs.id === "pcPairingSection");
  check("section mounted inside the existing computer card", section);
  check("the primary offer is one big connect-this-PC button",
    section.ids().some((n) => String(n.className || "").includes("pc-pairing-connect")
      && n.allText() === "이 PC 연결하기")
    && section.allText().includes("Windows"),
    section.allText());
  check("no macOS or Linux copy", !/macOS|Mac\b|Linux/i.test(section.allText()), section.allText());
  const paired = await first.sandbox.window.padiemPcPairing.issue();
  check("the code path still works as a function",
    paired && paired.code === "K7QM2XTR9F4B", JSON.stringify(paired));
  check("the code is never rendered", !section.allText().includes("K7QM2XTR9F4B"),
    section.allText());
  check("the code button is kept and hidden",
    section.ids().some((n) => (n.className || "") === "pc-pairing-issue" && n.hidden === true),
    JSON.stringify(section.ids().map((n) => n.className)));
  check("one click hands the connect program to the browser",
    await first.sandbox.window.padiemPcPairing.connect() === true
    && first.downloads.length === 1
    && first.downloads[0].name === "padiem-pc-connect.exe"
    && new TextDecoder().decode(first.blobs[first.downloads[0].url]?.parts?.[0] ?? new ArrayBuffer(0))
      .includes("PADIEMTAG:pd-1234abcd"),
    JSON.stringify(first.downloads));
  const stepsBox = section.ids().find((n) => (n.className || "") === "pc-pairing-steps");
  check("the run guide appears after the download and names the three presses",
    stepsBox && stepsBox.hidden === false
    && stepsBox.allText().includes("알 수 없는 게시자")
    && stepsBox.allText().includes("[추가 정보]") && stepsBox.allText().includes("[실행]")
    && stepsBox.allText().includes("[예]"),
    stepsBox ? stepsBox.allText() : "no steps");
  const waitLine = section.ids().find((n) => (n.className || "") === "pc-pairing-wait");
  check("the wait line says the card re-checks by itself",
    waitLine && waitLine.hidden === false && waitLine.allText().includes("자동으로"),
    waitLine ? waitLine.allText() : "no wait line");
  const deadlineLine = section.ids().find((n) => n.matchesClass("pc-pairing-deadline"));
  check("the downloaded file shows the server's 10-minute window and the remaining time",
    deadlineLine && deadlineLine.hidden === false
    && deadlineLine.allText().includes("10분 안에 여세요")
    && deadlineLine.allText().includes("남은 시간"),
    deadlineLine ? deadlineLine.allText() : "no deadline");
  check("the download is said, not the code",
    section.ids().find((n) => (n.className || "") === "pc-pairing-status")
      .allText().includes("설치 파일을 내려받았습니다")
    && !section.allText().includes("K7QM2XTR9F4B"),
    section.allText());

  // The server now sees the PC the person just installed: the wait turns into
  // the connected line by itself, without a reload or a second click.
  seen = [LINK];
  await dwell(80);
  check("the wait turns into 연결됨 ✓ by itself when the server sees the PC",
    section.ids().find((n) => (n.className || "") === "pc-pairing-status")
      .allText().includes("연결됨 ✓")
    && section.allText().includes("(집 PC)"),
    section.allText());
  check("the fresh PC is drawn into the list",
    section.allText().includes("집 PC") && section.allText().includes("연결됨"),
    section.allText());

  // -- the install expired while the card was waiting -------------------------
  let expiredInstallCalls = 0;
  const RETRY_TOKEN = "pt_" + "b".repeat(32);
  const expiredCard = makeDom({
    "GET *": { status: 200, body: { ok: true, links: [], codes: [{
      code_id: "pcpair_expired01", state: "expired", install_token_state: "expired",
    }] } },
    "POST /api/pc/pairings/install-exe": () => {
      expiredInstallCalls += 1;
      return { status: 200, bytes: programBytes, headers: {
        "x-pc-pairing-code-id": expiredInstallCalls === 1
          ? "pcpair_expired01" : "pcpair_fresh01",
        "x-pc-pairing-expires-at": installExpiry,
      } };
    },
    "POST /api/pc/pairings/pcpair_expired01/token/reissue": { status: 201,
      body: { ok: true, pairing: { code_id: "pcpair_fresh01", code: "K7QM2XTR9F6D",
        install_tag: "pd-1234abcd",
        install_url: "https://mesh.example.net/meshagents?id=101"
          + "&padiem_install_token=" + RETRY_TOKEN,
        expires_at: installExpiry } } },
  });
  await settle();
  const expiredSection = expiredCard.card.ids().find((n) => n.attrs.id === "pcPairingSection");
  await expiredCard.sandbox.window.padiemPcPairing.connect();
  await dwell(80);
  const expiredBox = expiredSection.ids().find(
    (n) => n.matchesClass("pc-pairing-expired-copy"));
  const redownload = expiredSection.ids().find(
    (n) => n.matchesClass("pc-pairing-redownload"));
  check("an expired code stops the wait with the recovery sentence and 다시 받기",
    expiredBox && expiredBox.hidden === false
    && expiredBox.allText().includes("설치 파일 시간이 지났어요")
    && expiredBox.allText().includes("10분 안에 다시 열어")
    && redownload && redownload.hidden === false,
    expiredSection.allText());
  // CTO review: the expired card must not keep the green "downloaded" line beside
  // the red refusal, and only 다시 받기 stays of the three install buttons - the
  // same shape as the 내 컴퓨터 modal's expired screen.
  const expiredStatus = expiredSection.ids().find(
    (n) => (n.className || "") === "pc-pairing-status");
  const installToolsOnExpired = expiredSection.ids().find(
    (n) => (n.className || "") === "pc-pairing-install-tools");
  const shownThroughParents = (node) => {
    let at = node;
    while (at) { if (at.hidden) return false; at = at.parent; }
    return true;
  };
  const visibleText = (node) => node.hidden ? "" : [node.text,
    ...node.children.map(visibleText)].join(" ");
  const installButtons = ["pc-pairing-redownload", "pc-pairing-install-cancel",
    "pc-pairing-install-reprepare"].map((cls) => expiredSection.ids()
      .find((n) => n.matchesClass(cls)));
  check("the expired card drops the green downloaded line",
    expiredStatus && expiredStatus.hidden === true
    && !visibleText(expiredSection).includes("설치 파일을 내려받았습니다"),
    visibleText(expiredSection));
  check("the expired card shows only 다시 받기 of the install buttons",
    installButtons.every(Boolean) && installToolsOnExpired
    && installToolsOnExpired.hidden === true
    && installButtons.filter(shownThroughParents).length === 1
    && installButtons.filter(shownThroughParents)[0] === redownload,
    JSON.stringify(installButtons.map((n) => n && [n.allText(), shownThroughParents(n)])));
  const expiredDownloads = expiredCard.downloads.length;
  redownload.click();
  await settle();
  check("다시 받기 reissues the install and downloads a fresh file",
    expiredCard.calls.some((call) => call.method === "POST"
      && call.url === "/api/pc/pairings/pcpair_expired01/token/reissue")
    && expiredCard.downloads.length === expiredDownloads + 1,
    JSON.stringify(expiredCard.calls));
  const freshDeadline = expiredSection.ids().find(
    (n) => n.matchesClass("pc-pairing-deadline"));
  check("다시 받기 brings back the received line and the remaining time",
    expiredStatus.hidden === false
    && expiredStatus.allText().includes("설치 파일")
    && /준비했습니다|내려받았습니다/.test(expiredStatus.allText())
    && installToolsOnExpired.hidden === false
    && freshDeadline && freshDeadline.hidden === false
    && freshDeadline.allText().includes("남은 시간"),
    expiredSection.allText());

  // -- #6695 PR-4: cancel or replace exactly the install just handed out -----
  const TOKEN = "pt_" + "a".repeat(32);
  const managed = makeDom({
    "GET *": { status: 200, body: { ok: true, links: [], codes: [] } },
    "POST /api/pc/pairings/install-file": { status: 200, text: scriptText,
      headers: { "x-pc-pairing-code-id": "pcpair_file01" } },
    "POST /api/pc/pairings/install-exe": { status: 200, bytes: programBytes,
      headers: { "x-pc-pairing-code-id": "pcpair_exe01" } },
    "POST /api/pc/pairings/pcpair_exe01/token/revoke": { status: 200,
      body: { ok: true, install: { code_id: "pcpair_exe01",
        revoked_at: "2026-11-03T00:00:00Z", code_state: "cancelled" } } },
    "POST /api/pc/pairings/pcpair_exe01/token/reissue": { status: 201,
      body: { ok: true, pairing: { code_id: "pcpair_new02", code: "K7QM2XTR9F5C",
        install_tag: "pd-1234abcd",
        install_url: "https://mesh.example.net/meshagents?id=101"
          + "&padiem_install_token=" + TOKEN,
        // #8915: a live stamp — the old frozen 2026-11-03 date is already past
        // and the corrected flow rightly refuses to paint over it.
        expires_at: installExpiry } } },
  });
  await settle();
  const managedSection = managed.card.ids().find((n) => n.attrs.id === "pcPairingSection");
  const installTools = managedSection.ids().find(
    (n) => (n.className || "") === "pc-pairing-install-tools");
  const cancelInstall = managedSection.ids().find(
    (n) => n.matchesClass("pc-pairing-install-cancel"));
  const reprepareInstall = managedSection.ids().find(
    (n) => n.matchesClass("pc-pairing-install-reprepare"));
  check("the install controls appear only after a download",
    installTools.hidden === true && await managed.sandbox.window.padiemPcPairing.connect() === true
    && installTools.hidden === false,
    JSON.stringify({ hidden: installTools.hidden }));

  cancelInstall.click();
  await settle();
  check("cancel posts the token revoke route and says the file is dead",
    managed.calls.some((call) => call.method === "POST"
      && call.url === "/api/pc/pairings/pcpair_exe01/token/revoke")
    && installTools.hidden === true
    && managedSection.ids().find((n) => (n.className || "") === "pc-pairing-status")
      .allText().includes("취소했습니다"),
    JSON.stringify(managed.calls));

  await managed.sandbox.window.padiemPcPairing.connect();
  const downloadsBefore = managed.downloads.length;
  reprepareInstall.click();
  await settle();
  check("reprepare reissues, re-downloads and names that install again",
    managed.calls.some((call) => call.method === "POST"
      && call.url === "/api/pc/pairings/pcpair_exe01/token/reissue")
    && managed.calls.some((call) => call.method === "POST"
      && call.url === "/api/pc/pairings/install-exe"
      && JSON.parse(call.body).install_token === TOKEN)
    && managed.downloads.length === downloadsBefore + 1
    && managedSection.ids().find((n) => (n.className || "") === "pc-pairing-status")
      .allText().includes("새 설치 파일을 준비했습니다"),
    JSON.stringify(managed.calls));

  // -- #8915: a deadline already past on arrival goes to the expired notice ---
  /* The download answer itself can carry an already-past stamp (slow link,
   * long-open window). rememberInstall's paint routes it to the expired
   * notice; the downloaded line and the wait must not paint over it. */
  const prepaid = makeDom({
    "GET *": { status: 200, body: { ok: true, links: [], codes: [] } },
    "POST /api/pc/pairings/install-exe": { status: 200, bytes: programBytes,
      headers: { "x-pc-pairing-code-id": "pcpair_prepaid01",
        "x-pc-pairing-expires-at": new Date(Date.now() - 60 * 1000).toISOString(),
        "date": new Date(Date.now() - 30 * 1000).toUTCString() } },
  });
  await settle();
  await prepaid.sandbox.window.padiemPcPairing.connect();
  await dwell(80);
  const prepaidSection = prepaid.card.ids().find((n) => n.attrs.id === "pcPairingSection");
  const prepaidExpired = prepaidSection.ids().find((n) => n.matchesClass("pc-pairing-expired-copy"));
  const prepaidRedownload = prepaidSection.ids().find((n) => n.matchesClass("pc-pairing-redownload"));
  const prepaidStatus = prepaidSection.ids().find((n) => (n.className || "") === "pc-pairing-status");
  check("an already-past deadline shows the expired notice and 다시 받기, not the downloaded line",
    prepaidExpired && prepaidExpired.hidden === false
    && prepaidExpired.allText().includes("설치 파일 시간이 지났어요")
    && prepaidRedownload && prepaidRedownload.hidden === false
    && prepaidStatus && prepaidStatus.hidden === true,
    prepaidSection.allText());

  // -- the list: two PCs, one row menu each, and what stays off the screen ---
  const listed = makeDom({
    "GET *": { status: 200, body: { ok: true,
      links: [LINK, PAUSED_LINK, OFFLINE_LINK, REPLACED_LINK, ALIAS_LINK], codes: [] } },
    [`DELETE /api/pc/pairings/${LINK.link_id}`]: { status: 200, body: { ok: true, revoked: true } },
    [`POST /api/pc/pairings/${LINK.link_id}/pause`]: { status: 200,
      body: { ok: true, link: { ...LINK, paused: true } } },
    [`POST /api/pc/pairings/${PAUSED_LINK.link_id}/resume`]: { status: 200,
      body: { ok: true, link: { ...PAUSED_LINK, paused: false, paused_at: null } } },
    [`POST /api/pc/pairings/${LINK.link_id}/label`]: { status: 200, body: { ok: true,
      link: { ...LINK, label: "직장 PC" } } },
    [`POST /api/pc/pairings/${ALIAS_LINK.link_id}/label`]: { status: 200, body: { ok: true,
      link: { ...ALIAS_LINK, label: "작업실-9" } } },
    [`POST /api/pc/pairings/install-file`]: { status: 200, text: scriptText },
    [`POST /api/pc/pairings/install-exe`]: { status: 200, bytes: programBytes },
  });
  await settle();
  const shown = listed.card.ids().find((n) => n.attrs.id === "pcPairingSection");
  check("the PCs are listed with their states; a replaced record stays hidden",
    shown.allText().includes("집 PC") && shown.allText().includes("연결됨")
    && shown.allText().includes("회사 노트북") && shown.allText().includes("일시 중지")
    && shown.allText().includes("사무실 PC") && shown.allText().includes("현재 연결 끊김")
    && shown.allText().includes("마지막 접속")
    && !shown.allText().includes("교체된 PC"),
    shown.allText());
  check("the mesh node identity never reaches the screen",
    !shown.allText().includes("node/meshdomain")
    && !shown.ids().some((n) => String(n.className || "").includes("pc-pairing-node")),
    shown.allText());
  check("drive lists stay off the screen while share candidates are allowed",
    !shown.ids().some((n) => String(n.className || "").split(/\s+/).some((cls) => [
      "pc-pairing-roots", "pc-pairing-root", "pc-pairing-path",
      "pc-pairing-root-add", "pc-pairing-root-revoke"].includes(cls))),
    JSON.stringify(shown.ids().map((n) => n.className)));
  const ownerShareRows = shown.ids().filter((n) => (n.className || "") === "pc-pairing-share");
  const ownerApproveButtons = shown.ids().filter(
    (n) => (n.className || "") === "pc-pairing-share-approve");
  check("the owner card shows a reported share and the consent action",
    ownerShareRows.length === 1 && ownerApproveButtons.length === 1
    && ownerShareRows[0].allText().includes(SHARE_LABEL)
    && ownerApproveButtons[0].textContent === SHARE_OPEN_LABEL
    && ownerShareRows[0].allText().includes(SHARE_NOTE)
    && String(ownerApproveButtons[0].attrs["aria-label"] || "").includes(SHARE_NOTE),
    JSON.stringify(ownerShareRows.map((n) => n.allText())));
  check("the script lane stays one disclosure away",
    shown.ids().some((n) => (n.className || "") === "pc-pairing-alternate")
    && await listed.sandbox.window.padiemPcPairing.connectScript() === true
    && listed.downloads.some((d) => d.name === "padiem-pc-connect.ps1"),
    JSON.stringify(listed.downloads));

  const activeRow = shown.ids().find((n) => (n.className || "") === "pc-pairing-link"
    && n.allText().includes("집 PC"));
  check("the row's second line is the cached drive state and the last-seen mark",
    activeRow.allText().includes("드라이브 확인 중")
    && activeRow.allText().includes("마지막 사용"), activeRow.allText());
  const toggle = activeRow.ids().find((n) => (n.className || "") === "pc-pairing-menu-toggle");
  const panel = activeRow.ids().find((n) => (n.className || "") === "pc-pairing-menu-panel");
  toggle.click();
  check("the row menu opens from its ⋯ toggle",
    panel.hidden === false && toggle.attrs["aria-expanded"] === "true",
    JSON.stringify({ hidden: panel.hidden, expanded: toggle.attrs["aria-expanded"] }));

  const nameField = activeRow.ids().find((n) => (n.className || "") === "pc-pairing-name-input");
  const nameSave = activeRow.ids().find((n) => n.matchesClass("pc-pairing-name-save"));
  activeRow.ids().find((n) => (n.className || "") === "pc-pairing-menu-rename").click();
  check("rename opens the inline editor",
    activeRow.ids().find((n) => (n.className || "") === "pc-pairing-rename-editor").hidden === false);
  check("a PC with no alias opens the rename field empty",
    nameField.value === "", JSON.stringify(nameField.value));
  nameField.value = "직장 PC";
  nameSave.click();
  await settle();
  check("rename posts the label route",
    listed.calls.some((call) => call.method === "POST"
      && call.url === "/api/pc/pairings/" + LINK.link_id + "/label"
      && JSON.parse(call.body).label === "직장 PC"),
    JSON.stringify(listed.calls));

  const aliasRow = shown.ids().find((n) => (n.className || "") === "pc-pairing-link"
    && n.allText().includes("작업실-9"));
  const aliasField = aliasRow.ids().find((n) => (n.className || "") === "pc-pairing-name-input");
  check("the rename field holds only the alias, never the machine name",
    aliasField.value === "출장용", JSON.stringify(aliasField.value));
  aliasField.value = "다른이름";
  aliasRow.ids().find((n) => n.matchesClass("pc-pairing-name-cancel")).click();
  check("cancel puts the alias field back to the alias it opened with",
    aliasField.value === "출장용", JSON.stringify(aliasField.value));
  aliasRow.ids().find((n) => (n.className || "") === "pc-pairing-menu-rename").click();
  aliasField.value = "";
  aliasRow.ids().find((n) => n.matchesClass("pc-pairing-name-save")).click();
  await settle();
  check("saving an empty rename field posts an empty alias",
    listed.calls.some((call) => call.method === "POST"
      && call.url === "/api/pc/pairings/" + ALIAS_LINK.link_id + "/label"
      && JSON.parse(call.body).label === ""),
    JSON.stringify(listed.calls));

  const pauseButton = shown.ids().find((n) => (n.className || "") === "pc-pairing-menu-pause");
  pauseButton.click();
  await settle();
  check("pause posts to that link's pause route",
    listed.calls.some((call) => call.method === "POST"
      && call.url === "/api/pc/pairings/" + LINK.link_id + "/pause"),
    JSON.stringify(listed.calls));
  const resumeButton = shown.ids().find((n) => (n.className || "") === "pc-pairing-menu-resume");
  resumeButton.click();
  await settle();
  check("the paused PC's menu offers 다시 시작 and posts the resume route",
    listed.calls.some((call) => call.method === "POST"
      && call.url === "/api/pc/pairings/" + PAUSED_LINK.link_id + "/resume"),
    JSON.stringify(listed.calls));

  // #8898: the offline row carries its own 다시 연결 action on the row itself,
  // not inside the menu; the online and paused rows do not. Clicking it calls
  // the card's public connect flow (program download), and the server
  // supersedes the stale row by machine name when the new link lands.
  fireObservers(listed.observers);
  const offlineRow = shown.ids().find((n) => (n.className || "") === "pc-pairing-link"
    && n.allText().includes("사무실 PC"));
  check("a reported drive list is drawn small under the PC name",
    offlineRow.ids().some((n) => (n.className || "") === "pc-pairing-detail"
      && n.allText().includes("드라이브 C: · D:") && n.allText().includes("마지막 사용")),
    offlineRow.allText());
  const reconnectButton = offlineRow.ids().find((n) => n.matchesClass("pc-pairing-reconnect"));
  check("the offline row shows 다시 연결 on the row itself, outside the menu",
    reconnectButton && reconnectButton.textContent === "다시 연결"
    && reconnectButton.hidden !== true
    && reconnectButton.parent !== offlineRow.ids().find(
      (n) => (n.className || "") === "pc-pairing-menu-panel"),
    JSON.stringify(offlineRow.ids().map((n) => n.className)));
  check("the reconnect button names the PC and explains without promising a remote wake",
    String(reconnectButton.attrs["aria-label"] || "").includes("사무실 PC")
    && String(reconnectButton.title || "").includes("그 PC에서")
    && !String(reconnectButton.title || "").includes("원격"),
    JSON.stringify({ label: reconnectButton.attrs["aria-label"], title: reconnectButton.title }));
  check("exactly the offline row carries the reconnect button",
    shown.ids().filter((n) => n.matchesClass("pc-pairing-reconnect")).length === 1,
    JSON.stringify(shown.ids().map((n) => n.className)));
  const downloadsBeforeReconnect = listed.downloads.length;
  reconnectButton.click();
  await settle();
  check("다시 연결 reuses the existing connect flow (program download, no new route)",
    listed.calls.some((call) => call.method === "POST"
      && call.url === "/api/pc/pairings/install-exe")
    && listed.downloads.length > downloadsBeforeReconnect
    && listed.downloads[listed.downloads.length - 1].name === "padiem-pc-connect.exe",
    JSON.stringify(listed.calls));

  listed.confirmState.value = false;
  shown.ids().find((n) => (n.className || "") === "pc-pairing-menu-revoke").click();
  await settle();
  check("a declined disconnect deletes nothing",
    !listed.calls.some((call) => call.method === "DELETE"), JSON.stringify(listed.calls));
  listed.confirmState.value = true;
  shown.ids().find((n) => (n.className || "") === "pc-pairing-menu-revoke").click();
  await settle();
  check("a confirmed disconnect deletes the link",
    listed.calls.some((call) => call.method === "DELETE"
      && call.url === "/api/pc/pairings/" + LINK.link_id), JSON.stringify(listed.calls));

  // -- the refusals read as refusals ----------------------------------------
  const notReady = makeDom({
    "GET *": { status: 503, body: { ok: false, error: { code: "pc_pairing_not_ready" } } },
  });
  await settle();
  const waiting = notReady.card.ids().find((n) => n.attrs.id === "pcPairingSection");
  check("an unapplied migration reads as 준비 중",
    waiting.allText().includes("아직 준비 중"), waiting.allText());
  check("nothing is drawn as connected", !waiting.allText().includes("연결됨"), waiting.allText());

  const refused = makeDom({
    "GET *": { status: 200, body: { ok: true, links: [LINK], codes: [] } },
    [`DELETE /api/pc/pairings/${LINK.link_id}`]: { status: 403,
      body: { ok: false, error: { code: "pc_pairing_link_not_found" } } },
  });
  await settle();
  refused.confirmState.value = true;
  const refusedSection = refused.card.ids().find((n) => n.attrs.id === "pcPairingSection");
  refusedSection.ids().find((n) => (n.className || "") === "pc-pairing-menu-revoke").click();
  await settle();
  check("a server refusal is said as a refusal",
    (refusedSection.status || refusedSection).ids()
      .find((n) => (n.className || "") === "pc-pairing-status").allText().length > 0
    && refused.calls.some((call) => call.method === "DELETE"),
    JSON.stringify(refused.calls));

  const down = makeDom({
    "GET *": { status: 503,
               body: { ok: false, error: { code: "pc_pairing_unavailable" } } },
  });
  await settle();
  const downSection = down.card.ids().find((n) => n.attrs.id === "pcPairingSection");
  check("an unreachable store asks without blaming the owner",
    downSection.allText().includes("확인하는 중이에요")
    && !downSection.allText().includes("실패"), downSection.allText());

  const noFile = makeDom({
    "GET *": { status: 200, body: { ok: true, links: [], codes: [] } },
    "POST /api/pc/pairings/install-file": { status: 503,
      body: { ok: false, error: { code: "pc_pairing_install_url_missing" } } },
    "POST /api/pc/pairings/install-exe": { status: 503,
      body: { ok: false, error: { code: "pc_pairing_install_url_missing" } } },
  });
  await settle();
  const waitingFile = noFile.card.ids().find((n) => n.attrs.id === "pcPairingSection");
  check("an unconfigured install link reads as 준비 중",
    await noFile.sandbox.window.padiemPcPairing.connect() === false
    && waitingFile.allText().includes("아직 준비 중")
    && noFile.downloads.length === 0, waitingFile.allText());

  // A build that carries no reviewed program still connects a PC: the script lane
  // is the same pairing, and the card switches without asking.
  const noProgram = makeDom({
    "GET *": { status: 200, body: { ok: true, links: [], codes: [] } },
    "POST /api/pc/pairings/install-file": { status: 200, text: scriptText },
    "POST /api/pc/pairings/install-exe": { status: 503,
      body: { ok: false, error: { code: "pc_pairing_connect_exe_unavailable" } } },
  });
  await settle();
  check("a missing program falls back to the install file",
    await noProgram.sandbox.window.padiemPcPairing.connect() === true
    && noProgram.downloads.length === 1
    && noProgram.downloads[0].name === "padiem-pc-connect.ps1",
    JSON.stringify(noProgram.downloads));

  // Only that one refusal is worth falling back on. A session that is not valid
  // must not quietly hand over a different file.
  const signedOut = makeDom({
    "GET *": { status: 200, body: { ok: true, links: [], codes: [] } },
    "POST /api/pc/pairings/install-file": { status: 200, text: scriptText },
    "POST /api/pc/pairings/install-exe": { status: 401,
      body: { ok: false, error: { code: "unauthorized" } } },
  });
  await settle();
  check("a refused sign-in is said and downloads nothing",
    await signedOut.sandbox.window.padiemPcPairing.connect() === false
    && signedOut.downloads.length === 0
    && signedOut.card.ids().find((n) => (n.className || "") === "pc-pairing-status")
      .allText().includes("로그인"),
    JSON.stringify(signedOut.downloads));

  // -- the owner approves one reported share through the existing endpoint ---
  const approvedRoot = { ...SHARE_CANDIDATE, state: "active", approved_at: "2026-11-19T04:00:00Z" };
  const shared = makeDom({
    "GET *": (count) => ({
      status: 200,
      body: {
        ok: true, codes: [],
        links: [count <= 1 ? LINK : { ...LINK, share_candidates: [], roots: [approvedRoot] }],
      },
    }),
    [`POST /api/pc/pairings/${LINK.link_id}/roots`]: {
      status: 200, body: { ok: true, root: approvedRoot },
    },
  });
  await settle();
  const shareButton = shared.card.ids().find(
    (n) => (n.className || "") === "pc-pairing-share-approve");
  shareButton.listeners.click[0]({});
  await settle();
  const approved = await shared.sandbox.window.PadiemPcShareApproval.approve(
    LINK, SHARE_CANDIDATE, () => {});
  const approvalCall = shared.calls.find((call) => call.method === "POST"
    && call.url.endsWith(`/${LINK.link_id}/roots`));
  const approvalBody = approvalCall ? JSON.parse(approvalCall.body) : {};
  check("approving a share posts only its reference and the consent sentence",
    approvalBody.root_ref === SHARE_ROOT_REF && approvalBody.consent === SHARE_CONSENT
    && Object.keys(approvalBody).length === 2,
    JSON.stringify(approvalBody));
  check("after approval the candidate action is gone from the owner card",
    approved === true && shared.card.allText().includes("집 PC")
    && !shared.card.ids().some((n) => (n.className || "") === "pc-pairing-share-approve"),
    shared.card.allText());
  // #9563 (2)(3): the approved folder stays on the card under its PC with its
  // own close action, and the row itself carries the read-out confirmation.
  const openedRow = shared.card.ids().find(
    (n) => (n.className || "") === "pc-pairing-shares-opened");
  const openedChip = shared.card.ids().find(
    (n) => (n.className || "") === "pc-pairing-share-opened");
  const rowNotice = shared.card.ids().find(
    (n) => (n.className || "") === "pc-pairing-share-notice");
  const openedClose = shared.card.ids().find(
    (n) => (n.className || "") === "pc-pairing-share-close");
  check("after approval the opened folder stays visible with its own close action",
    Boolean(openedRow) && openedRow.allText().includes(SHARE_OPENED_LABEL)
    && Boolean(openedChip) && openedChip.allText().includes(SHARE_LABEL)
    && Boolean(openedClose) && openedClose.textContent === SHARE_CLOSE_LABEL
    && Boolean(rowNotice) && rowNotice.attrs["role"] === "status"
    && rowNotice.attrs["aria-live"] === "polite"
    && shared.card.allText().includes("사용할 폴더에 추가했습니다."),
    JSON.stringify((openedRow || {allText: () => ""}).allText()));

  // A guest page never asks the pairing API at all.
  const guest = makeDom({
    "GET *": { status: 401, body: { ok: false, error: { code: "unauthorized" } } },
  }, { window: { PadiemAuthGate: { authenticated: () => false } } });
  await settle();
  check("a guest makes no pairing API calls", guest.calls.length === 0,
    JSON.stringify(guest.calls));

  const indexHtml = fs.readFileSync(
    path.join(__dirname, "..", "static", "index.html"), "utf8");
  check("the page loads the share module before the card",
    indexHtml.indexOf("./pc-pairing-share-approval.js") >= 0
    && indexHtml.indexOf("./pc-pairing-share-approval.js")
       < indexHtml.indexOf("./pc-pairing-card.js"),
    "script order");

  // -- the standing security contracts --------------------------------------
  check("the code never reaches a URL",
    first.calls.every((call) => !call.url.includes("K7QM2XTR9F4B")),
    JSON.stringify(first.calls));
  check("every call is the pairing surface",
    first.calls.every((call) => call.url.startsWith("/api/pc/pairings")),
    JSON.stringify(first.calls));

  await require("./pc_helper_direct_checks.js").card(makeDom, check);
  const failures = results.filter((row) => !row.ok);
  for (const row of results) {
    console.log(`PC_PAIRING_CARD_CHECK ${row.name} ${row.ok ? "PASS" : "FAIL " + row.detail}`);
  }
  console.log(failures.length ? "PC_PAIRING_CARD=FAIL" : "PC_PAIRING_CARD=PASS");
  process.exitCode = failures.length ? 1 : 0;
}

void main();
