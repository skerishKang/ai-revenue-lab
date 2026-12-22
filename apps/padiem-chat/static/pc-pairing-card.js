// #5573 PR-3 — the owner's own PC pairing card, inside the EXISTING computer card.
//
// What this is, after the 2026-10-29 owner redesign: one surface that makes the
// one real action unmistakable — download the connect program, run it, and the
// PC joins this account by itself. While the person runs the installer the card
// polls its own pairing list every few seconds. A ticketed install waits for
// its own direct receipt instead of treating a new PC row as completion.
//
// What the screen no longer shows, by owner decision (2026-10-29): the mesh
// node identity, the per-PC drive/path lists, and the folder approve/revoke
// controls. The server features stay — the routes, the store and the actions
// below are untouched — the screen simply stops carrying them; the card is a
// connect-and-name surface now, and the drive scope work keeps its own lane.
//
// What this is NOT: an authority. Every answer here is a server answer, the
// session cookie is the only credential the browser sends, and no state this
// card renders makes a PC executable — the server's link directory and the
// dispatch lane decide that. When the server says it is not ready (migration
// 072 not applied) the card says so instead of showing an empty success.
//
// The install affordance is one button: "이 PC 연결하기" hands the signed-in
// account's own connect program to the browser, with that account's tag already
// inside it, and the person double-clicks it. The PowerShell file stays one
// disclosure away ("다른 설치 방법") for a PC where an unsigned program cannot
// run. Nothing here shows or asks for a pairing code. The card watches the
// public id of the download, not the credentials carried by the file.
(() => {
  "use strict";

  const PAIRINGS = "/api/pc/pairings";
  const INSTALL_FILE = "/api/pc/pairings/install-file";
  const INSTALL_FILENAME = "padiem-pc-connect.ps1";
  const INSTALL_EXE = "/api/pc/pairings/install-exe";
  const INSTALL_EXE_FILENAME = "padiem-pc-connect.exe";
  const LABEL_SUFFIX = "/label";

  // #7962: the 10-minute clock and the code states that end a wait live in one
  // shared module so this card and the 내 컴퓨터 guide cannot drift apart.
  const deadlineApi = () => window.PadiemPcInstallDeadline;
  const MAX_RESPONSE_BYTES = 32768;
  // Twelve seconds is right for a server answer and wrong for a 20-kilobyte program
  // a person may be pulling over an office connection.
  const PROGRAM_TIMEOUT_MS = 60000;
  const MAX_PROGRAM_BYTES = 262144;
  const REQUEST_TIMEOUT_MS = 12000;
  // While the person runs the installer, the card re-reads its own pairing
  // list on this cadence. The window key is a test seam: the browser cadence
  // is the four-second default.
  const POLL_INTERVAL_DEFAULT_MS = 4000;
  const POLL_MAX_ROUNDS = 45;
  const CARD_ID = "connectorComputerCard";
  const SECTION_ID = "pcPairingSection";
  const COPY = Object.freeze({
    ko: {
      heading: "이 계정과 연결된 PC",
      help: "지금 쓰는 윈도우 컴퓨터에서 설치 파일을 한 번 열면 이 계정에 저절로 연결됩니다.",
      connect: "이 PC 연결하기",
      connecting: "PC 연결 파일을 준비하고 있습니다.",
      connected: "설치 파일을 내려받았습니다. 아래 여는 방법대로 해 주세요.",
      connectedDone: "연결됨 ✓",
      stepsTitle: "이렇게 여세요",
      step1: "받은 파일을 여세요.",
      step2: "Windows가 '알 수 없는 게시자' 창을 보여 주면 [추가 정보]를 누른 뒤 [실행]을 누르세요.",
      step3: "사용자 계정 컨트롤에서 [예]를 누르면 설치와 서버 연결이 한 번에 끝납니다.",
      wait: "연결을 확인하고 있습니다 — 몇 초마다 자동으로 확인합니다.",
      deadline: "이 파일은 받은 뒤 10분 안에 여세요.",
      remaining: "남은 시간 {time}",
      expired: "설치 파일 시간이 지났어요 — 새 파일을 받아 10분 안에 다시 열어 주세요",
      redownload: "다시 받기",
      connectScript: "설치 파일로 받기 (.ps1)",
      connectingScript: "PowerShell 설치 파일을 준비하고 있습니다.",
      alternateSummary: "다른 설치 방법",
      alternateHelp: "회사 보안 프로그램이 프로그램 열기를 막으면 이 파일을 받아 여세요.",
      issue: "새 연결 코드",
      issuing: "코드를 발급하고 있습니다.",
      empty: "연결된 PC가 없습니다.",
      unnamed: "이름 없는 PC",
      offline: "오프라인",
      offlineLastSeen: "마지막 접속",
      loading: "서버에서 연결 목록을 확인하고 있습니다.",
      failed: "연결 목록을 확인하지 못했습니다. 다시 시도해 주세요.",
      login: "로그인한 뒤 PC를 연결할 수 있습니다.",
      notReady: "PC 연결 기능은 아직 준비 중입니다. 잠시 후 다시 시도해 주세요.",
      unavailable: "PC 연결 서비스를 확인하는 중이에요 · 다시 시도",
      revokedLink: "연결을 끊었습니다. 이 PC의 폴더 범위도 함께 사라집니다.",
      pausedLink: "이 PC를 잠시 멈췄습니다. 다시 시작할 때까지 작업이 전달되지 않습니다.",
      resumedLink: "이 PC를 다시 시작했습니다.",
      menuLabel: "더 보기",
      rename: "이름 바꾸기",
      nameSave: "저장",
      cancel: "취소",
      namePlaceholder: "PC 이름",
      pause: "잠시 멈춤",
      resume: "다시 시작",
      revoke: "연결 끊기",
      disconnectConfirm: "이 PC와의 연결을 끊을까요? 이 PC의 폴더 범위도 함께 사라집니다.",
      revokedRoot: "사용할 폴더에서 뺐습니다.",
      approved: "사용할 폴더에 추가했습니다.",
      refused: "서버가 이 요청을 받아들이지 않았습니다.",
      linkState: {
        active: "연결됨",
        offline: "오프라인",
        pending_verification: "확인 대기 중",
        revoked: "연결 끊기",
        paused: "멈춤",
      },
      name: "PC 이름",
      renamed: "PC 이름을 저장했습니다.",
      installCancel: "설치 취소",
      installReprepare: "설치 다시 준비",
      installCancelled: "이 설치를 취소했습니다. 이미 내려받은 파일로는 연결되지 않습니다.",
      installReprepared: "새 설치 파일을 준비했습니다. 내려받은 파일을 열어 주세요.",
    },
    en: {
      heading: "PCs connected to this account",
      help: "Run the installer once on this Windows PC and the PC joins this account by itself.",
      connect: "Connect this PC",
      connecting: "Preparing the PC connect file.",
      connected: "Install file downloaded. Follow the run steps below.",
      connectedDone: "Connected ✓",
      stepsTitle: "How to run it",
      step1: "Run the downloaded file.",
      step2: "If Windows warns about an unknown publisher, choose More info, then Run.",
      step3: "Choose Yes on the user-account prompt and the install and pairing finish together.",
      wait: "Checking the connection — re-checked automatically every few seconds.",
      deadline: "Run this file within 10 minutes of downloading it.",
      remaining: "Time left {time}",
      expired: "The install file has expired — download a new file and run it within 10 minutes.",
      redownload: "Download again",
      connectScript: "Download the PowerShell file (.ps1)",
      connectingScript: "Preparing the PowerShell install file.",
      alternateSummary: "Other install methods",
      alternateHelp: "If company security blocks running programs, download and run this file.",
      issue: "New pairing code",
      issuing: "Issuing a code.",
      empty: "No connected PC yet.",
      unnamed: "Unnamed PC",
      offline: "Offline",
      offlineLastSeen: "Last seen",
      loading: "Checking your links with the server.",
      failed: "Could not read your links. Please retry.",
      login: "Sign in to connect a PC.",
      notReady: "PC pairing is not ready yet. Please try again shortly.",
      unavailable: "Checking the PC connection service · try again",
      revokedLink: "Disconnected. Its folder scope is gone with it.",
      pausedLink: "PC paused. No work is sent to it until you resume it.",
      resumedLink: "PC resumed.",
      menuLabel: "More",
      rename: "Rename",
      nameSave: "Save",
      cancel: "Cancel",
      namePlaceholder: "PC name",
      pause: "Pause",
      resume: "Resume",
      revoke: "Disconnect",
      disconnectConfirm: "Disconnect this PC? Its folder scope is removed with it.",
      revokedRoot: "Removed from the folders in use.",
      approved: "Added to the folders in use.",
      refused: "The server refused this request.",
      linkState: {
        active: "Connected",
        offline: "Offline",
        pending_verification: "Waiting for confirmation",
        revoked: "Revoked",
        paused: "Paused",
      },
      name: "PC name",
      renamed: "PC name saved.",
      installCancel: "Cancel install",
      installReprepare: "Prepare new install",
      installCancelled: "This install was cancelled. A file already downloaded will not connect.",
      installReprepared: "A new install file is ready. Please run the downloaded file.",
    },
  });
  // #6695 PR-4: the install-management strings are owned by locale.js, so the
  // page's language switch reaches them like every other shared string. The
  // local COPY stays the fallback for a page that loads this card alone.
  const SHARED_KEYS = Object.freeze({
    installCancel: "pc-pairing-install-cancel",
    installReprepare: "pc-pairing-install-reprepare",
    installCancelled: "pc-pairing-install-cancelled",
    installReprepared: "pc-pairing-install-reprepared",
  });
  let localeCache = { signature: "", copy: null };

  function locale() {
    const lang = (document.documentElement.lang || "ko").toLowerCase();
    const code = lang.startsWith("en") ? "en" : "ko";
    const base = COPY[code];
    const shared = window.__padiemLocale;
    const overrides = {};
    let signature = code;
    const sharedLang = typeof shared?.getCurrent === "function" ? shared.getCurrent() : code;
    if (sharedLang === code && typeof shared?.text === "function") {
      for (const [name, key] of Object.entries(SHARED_KEYS)) {
        const value = shared.text(key);
        if (typeof value === "string" && value && value !== key) {
          overrides[name] = value;
          signature += "|" + value;
        }
      }
    }
    if (localeCache.signature === signature && localeCache.copy) return localeCache.copy;
    const copy = Object.keys(overrides).length ? { ...base, ...overrides } : base;
    localeCache = { signature, copy };
    return copy;
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    // Every server value reaches the DOM as text, never as markup.
    if (text !== undefined) node.textContent = String(text);
    return node;
  }
  async function request(url, options) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
    try {
      const response = await fetch(url, {
        credentials: "same-origin",
        signal: controller.signal,
        headers: { Accept: "application/json" },
        ...options,
      });
      if (url === INSTALL_FILE && response.ok && deadlineApi().hasHelperTicket(response.headers)) {
        return await deadlineApi().readInstaller(response, MAX_PROGRAM_BYTES);
      }
      const reader = response.body?.getReader?.();
      let raw = "";
      if (reader) {
        while (true) {
          const done = await reader.read();
          if (done.done) break;
          raw += new TextDecoder().decode(done.value, { stream: true });
          if (raw.length > MAX_RESPONSE_BYTES) {
            await reader.cancel();
            return { ok: false, code: "pc_pairing_too_large", status: 0, body: null, codeId: null };
          }
        }
      }
      let body = null;
      try {
        body = raw ? JSON.parse(raw) : null;
      } catch (notJson) {
        body = null;
      }
      const code = body?.error?.code;
      return {
        ok: response.ok,
        status: response.status,
        code: typeof code === "string" ? code : null,
        body,
        // The install file is not JSON: the text is what the owner downloads,
        // so it is carried as-is rather than dropped by the parse above.
        text: raw,
        ...(url === INSTALL_FILE ? deadlineApi().downloadInfo(response.headers) : {}),
      };
    } catch (networkError) {
      return { ok: false, code: null, status: 0, body: null, text: "", codeId: null };
    } finally {
      clearTimeout(timer);
    }
  }

  function messageFor(result, t) {
    if (result.status === 401) return t.login;
    if (result.code === "pc_pairing_not_ready") return t.notReady;
    if (result.code === "pc_pairing_install_url_missing") return t.notReady;
    if (result.code === "pc_pairing_unavailable") return t.unavailable;
    if (result.code === "pc_pairing_aborted") return t.loading;
    return t.failed;
  }

  function saveFile(name, content, type = "text/plain;charset=utf-8") {
    // The file is handed over as a download the browser owns; nothing about the
    // pairing travels in a URL, a query string or a page navigation.
    const url = URL.createObjectURL(new Blob([content], { type }));
    const link = element("a", "pc-pairing-download");
    link.href = url;
    link.download = name;
    link.click();
    URL.revokeObjectURL(url);
  }

  async function downloadProgram(payload) {
    // The program is bytes, not text. Reading it through the text path above would
    // rewrite every byte that is not valid UTF-8, and the PC would be handed a file
    // that does not run - so the download the person double-clicks has its own
    // reader here, with the same origin and the same session cookie.
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), PROGRAM_TIMEOUT_MS);
    try {
      const response = await fetch(INSTALL_EXE, {
        method: "POST",
        credentials: "same-origin",
        signal: controller.signal,
        headers: { "Content-Type": "application/json", Accept: "application/octet-stream" },
        body: JSON.stringify(payload || {}),
      });
      if (!response.ok) {
        let code = null;
        try {
          const refused = await response.json();
          code = typeof refused?.error?.code === "string" ? refused.error.code : null;
        } catch (notJson) {
          code = null;
        }
        return { ok: false, status: response.status, code };
      }
      return await deadlineApi().readInstaller(response, MAX_PROGRAM_BYTES);
    } catch (networkError) {
      return { ok: false, status: 0, code: null, codeId: null };
    } finally {
      clearTimeout(timer);
    }
  }

  function install(card, t) {
    const section = element("div", "pc-pairing");
    section.id = SECTION_ID;
    const heading = element("h4", "pc-pairing-heading", t.heading);
    const help = element("p", "pc-pairing-help", t.help);
    const connectButton = element("button", "pc-pairing-connect connector-retry", t.connect);
    connectButton.type = "button";
    // The one run guide: hidden until a download actually landed, so the empty
    // card is one line and one button, exactly what the redesign asks for.
    const steps = element("div", "pc-pairing-steps");
    steps.hidden = true;
    const stepsTitle = element("p", "pc-pairing-steps-title", t.stepsTitle);
    const stepsList = element("ol", "pc-pairing-steps-list");
    const step1 = element("li", "pc-pairing-step", t.step1);
    const step2 = element("li", "pc-pairing-step", t.step2);
    const step3 = element("li", "pc-pairing-step", t.step3);
    stepsList.append(step1, step2, step3);
    const wait = element("p", "pc-pairing-wait", t.wait);
    wait.hidden = true;
    // The countdown and the recovery sentence ride the classes the card already
    // has, so the sheet gains no rule for them; the extra name is only a hook.
    const deadline = element("p", "pc-pairing-wait pc-pairing-deadline");
    deadline.hidden = true;
    const expiredText = element("p", "pc-pairing-status pc-pairing-expired-copy", t.expired);
    expiredText.dataset.state = "error";
    expiredText.hidden = true;
    const redownload = element(
      "button", "pc-pairing-redownload connector-retry", t.redownload);
    redownload.type = "button";
    redownload.hidden = true;
    // #6695 PR-4: an install this account handed out can still be cancelled or
    // replaced. The two controls appear only after a download landed, and the
    // token they act on never appears here - it lives inside the file itself.
    const installTools = element("div", "pc-pairing-install-tools");
    installTools.hidden = true;
    const cancelInstallButton = element(
      "button", "pc-pairing-install-cancel connector-retry", t.installCancel);
    cancelInstallButton.type = "button";
    const reprepareInstallButton = element(
      "button", "pc-pairing-install-reprepare connector-retry", t.installReprepare);
    reprepareInstallButton.type = "button";
    installTools.append(cancelInstallButton, reprepareInstallButton);
    steps.append(stepsTitle, stepsList, wait, deadline, expiredText, redownload,
      installTools);
    // The script lane is the same pairing for a PC where policy blocks the
    // program; it is one disclosure away instead of a second offer.
    const alternate = element("details", "pc-pairing-alternate");
    const alternateSummary = element("summary", "pc-pairing-alternate-summary", t.alternateSummary);
    const alternateHelp = element("p", "pc-pairing-alternate-help", t.alternateHelp);
    const scriptButton = element("button", "pc-pairing-connect-script connector-retry", t.connectScript);
    scriptButton.type = "button";
    alternate.append(alternateSummary, alternateHelp, scriptButton);
    const status = element("p", "pc-pairing-status");
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    const list = element("ul", "pc-pairing-list");
    // Kept, not deleted: the code path is still the way a PC pairs when nobody
    // can run the install file. It is simply no longer this card's offer.
    const issueButton = element("button", "pc-pairing-issue", t.issue);
    issueButton.type = "button";
    issueButton.hidden = true;
    section.append(heading, help, connectButton, steps, alternate, status, list, issueButton);
    card.append(section);
    return {
      section, heading, help, connectButton, steps, stepsTitle, deadline, wait,
      expiredText, redownload, status, list,
      scriptButton, issueButton, alternate, installTools,
      cancelInstallButton, reprepareInstallButton,
    };
  }

  function linkRow(link, t, actions, closeMenus) {
    const row = element("li", "pc-pairing-link");
    // The mesh node identity stays off the screen: the owner names the PC, and
    // the name is what a chat request addresses.
    const name = element("span", "pc-pairing-name", link.label || t.unnamed);
    name.title = name.textContent;
    // The second line is rendered by the post-card detail module, keeping this
    // card within its reviewed size cap without changing its name/menu contract.
    // #8873: the identity column stays in the detail module's CSS sheet.
    const identity = element("span", "pc-pairing-identity");
    identity.append(name, element("small", "pc-pairing-detail",
      window.PadiemPcPairingRowDetail?.text(link) || ""));
    // #6694 (A): an active link whose MeshCentral agent is not connected is a
    // PC that is offline right now - the pairing record is not the connection.
    // The badge says so, with the moment the node was last actually connected.
    // The badge word is the server connection_state mapped by the shared table.
    const api = window.PadiemPcConnectionDisplay;
    const stateKey = typeof link.connection_state === "string" ? link.connection_state
      : (link.state === "active" && link.online !== true ? "offline" : link.state);
    let stateText = api && api.STATES.includes(stateKey) ? api.label(stateKey)
      : (t.linkState[stateKey] || link.state || "");
    if (stateKey === "offline") {
      const stamp = window.PadiemPcPairingRowDetail?.timestamp(link.last_seen_at);
      if (stamp) stateText += " · " + t.offlineLastSeen + " " + stamp;
    }
    const state = element("span", "pc-pairing-state", stateText);
    state.dataset.state = String(stateKey);
    const menu = element("div", "pc-pairing-menu");
    const toggle = element("button", "pc-pairing-menu-toggle", "⋯");
    toggle.type = "button";
    toggle.setAttribute("aria-haspopup", "true");
    toggle.setAttribute("aria-expanded", "false");
    toggle.setAttribute("aria-label", `${t.menuLabel}: ${name.textContent}`);
    const panel = element("div", "pc-pairing-menu-panel");
    panel.hidden = true;
    const renameButton = element("button", "pc-pairing-menu-rename", t.rename);
    renameButton.type = "button";
    const pauseResumeButton = element(
      "button",
      link.state === "paused" ? "pc-pairing-menu-resume" : "pc-pairing-menu-pause",
      link.state === "paused" ? t.resume : t.pause,
    );
    pauseResumeButton.type = "button";
    const dropLink = element("button", "pc-pairing-menu-revoke", t.revoke);
    dropLink.type = "button";
    panel.append(renameButton, pauseResumeButton, dropLink);
    menu.append(toggle, panel);
    // The rename editor replaces the menu: one input, save and cancel, and the
    // row's name repaints from the server answer.
    const editor = element("div", "pc-pairing-rename-editor");
    editor.hidden = true;
    const nameField = element("input", "pc-pairing-name-input");
    nameField.type = "text";
    nameField.value = link.label || "";
    nameField.maxLength = 128;
    nameField.placeholder = t.namePlaceholder;
    nameField.setAttribute("aria-label", t.name);
    const nameSave = element("button", "pc-pairing-name-save connector-retry", t.nameSave);
    nameSave.type = "button";
    const nameCancel = element("button", "pc-pairing-name-cancel connector-retry", t.cancel);
    nameCancel.type = "button";
    editor.append(nameField, nameSave, nameCancel);
    row.append(identity, state, menu, editor);
    window.PadiemPcShareApproval?.mount(row, link, actions.shareApproved, actions.revokeRoot);

    toggle.addEventListener("click", () => {
      const opening = panel.hidden;
      closeMenus();
      panel.hidden = !opening;
      toggle.setAttribute("aria-expanded", String(opening));
    });
    renameButton.addEventListener("click", () => {
      closeMenus();
      editor.hidden = false;
      nameField.focus();
    });
    nameCancel.addEventListener("click", () => {
      nameField.value = link.label || "";
      editor.hidden = true;
    });
    nameSave.addEventListener("click", async () => {
      const saved = await actions.renameLink(link, nameField.value);
      if (saved) editor.hidden = true;
    });
    pauseResumeButton.addEventListener("click", async () => {
      closeMenus();
      if (link.state === "paused") await actions.resumeLink(link);
      else await actions.pauseLink(link);
    });
    dropLink.addEventListener("click", async () => {
      // Reuse the app's accessible confirmation dialog. If it is unavailable,
      // fail closed: never fall back to the browser's native confirm().
      const dialog = window.PadiemConfirmDialog;
      if (!dialog || typeof dialog.confirm !== "function") return;
      const confirmed = await dialog.confirm({
        title: t.revoke,
        message: t.disconnectConfirm,
        confirmLabel: t.revoke,
        cancelLabel: t.cancel,
      });
      if (!confirmed) return;
      closeMenus();
      await actions.revokeLink(link);
    });
    return row;
  }

  function start() {
    const card = document.getElementById(CARD_ID);
    if (!card || document.getElementById(SECTION_ID)) return;
    let t = locale();
    const view = install(card, t);
    let lastLinks = [];
    let lastCodes = [];
    let poll = null;

    // The install this card handed out most recently: a code id, the lane it
    // was downloaded through (program or script), and the server's deadline.
    // The token itself is inside the file and never held or rendered here.
    let activeInstall = null;
    let directConfirmed = false;
    let attempt = 0;
    let readVersion = 0;

    // The recovery sentence and its 다시 받기 button ride the card's own classes,
    // so they are shown and hidden as a pair instead of through a new rule.
    function setExpired(on) {
      view.expiredText.hidden = !on;
      view.redownload.hidden = !on;
    }

    function finishInstall(reason) {
      stopPoll();
      if (reason === "confirmed") {
        forgetInstall();
        say(true, deadlineApi().directText().confirmed);
        directConfirmed = true;
        return;
      }
      view.steps.hidden = false;
      view.wait.hidden = true;
      setExpired(true);
      // #7962: the green "downloaded" line and the cancel/re-prepare controls
      // contradict a dead file; only 다시 받기 stays, as in the modal, until a
      // fresh file in rememberInstall() brings them back.
      view.status.hidden = true;
      view.installTools.hidden = true;
      view.redownload.textContent = t.redownload;
      view.redownload.disabled = false;
    }

    async function rememberInstall(result, lane, message, fallbackExpiry) {
      stopPoll();
      forgetInstall();
      const install = deadlineApi().watchInstall({
        codeId: result.codeId,
        expiresAt: result.expiresAt || fallbackExpiry,
        serverSkew: result.serverSkew,
        helperTicket: result.helperTicket,
      }, view, locale, finishInstall);
      install.lane = lane;
      const started = attempt;
      activeInstall = install;
      view.steps.hidden = false;
      view.installTools.hidden = !install.codeId;
      view.reprepareInstallButton.hidden = false;
      view.status.hidden = false;
      view.wait.textContent = t.wait;
      if (install.helperTicket) {
        say(true, message);
        view.wait.hidden = false;
      }
      if (install.codeId || install.helperTicket) install.start();
      await load(true);
      // The initial list can already hold the receipt or a dead install.
      if (activeInstall !== install || !view.expiredText.hidden) return;
      if (!install.helperTicket && started !== attempt) return;
      if (!install.helperTicket) say(true, message);
      startPoll();
    }

    function forgetInstall() {
      activeInstall?.clear();
      activeInstall = null;
      view.installTools.hidden = true;
      setExpired(false);
    }

    const say = (ok, text, code) => {
      directConfirmed = false;
      view.status.textContent = text || "";
      view.status.dataset.state = ok ? "ok" : "error";
      if (code) view.status.dataset.code = code;
      else delete view.status.dataset.code;
    };
    view.redownload.addEventListener("click", () => { void actions.reprepareInstall(); });

    function closeMenus() {
      for (const panel of view.section.querySelectorAll(".pc-pairing-menu-panel")) {
        panel.hidden = true;
      }
      for (const toggle of view.section.querySelectorAll(".pc-pairing-menu-toggle")) {
        toggle.setAttribute("aria-expanded", "false");
      }
    }
    // One click outside any open menu closes it; Escape does the same.
    view.section.addEventListener("click", (event) => {
      const target = event && event.target;
      if (target && typeof target.closest === "function"
          && target.closest(".pc-pairing-menu")) return;
      closeMenus();
    });
    view.section.addEventListener("keydown", (event) => {
      if (event && event.key === "Escape") closeMenus();
    });
    function stopPoll() {
      if (poll) clearInterval(poll.id);
      poll = null;
      view.wait.hidden = true;
    }

    // Only unmarked downloads use a new link as their completion signal.
    function startPoll() {
      stopPoll();
      const baseline = new Set(lastLinks.map((link) => link.link_id));
      const handle = { id: 0, rounds: 0 };
      const tick = async (atDeadline = false) => {
        if (poll !== handle || handle.busy) return;
        if (!view.section.isConnected) {
          stopPoll();
          if (activeInstall?.helperTicket) activeInstall.clear();
          return;
        }
        if (!surfaceOpen() || document.visibilityState === "hidden") return;
        handle.busy = true;
        handle.rounds += 1;
        if (atDeadline) activeInstall.beginFinalRead();
        await load(true, handle);
        handle.busy = false;
        if (poll !== handle || atDeadline) return;
        const fresh = !activeInstall?.helperTicket && lastLinks.find((link) =>
          !baseline.has(link.link_id) && link.state !== "revoked"
          && link.state !== "replaced");
        if (fresh) {
          stopPoll();
          // The install has done its job, so its cancel/replace controls go
          // away with it: the link is now unlinked through the row menu.
          forgetInstall();
          const label = fresh.label || "";
          say(true, label ? `${t.connectedDone} (${label})` : t.connectedDone);
          return;
        }
        if (!activeInstall?.helperTicket) activeInstall?.inspect(lastCodes);
        if (handle.rounds >= POLL_MAX_ROUNDS) {
          stopPoll();
          // A ticket without a stamped deadline can still receive a manual refresh.
          if (activeInstall?.helperTicket) view.wait.hidden = false;
          else activeInstall?.clear();
        }
      };
      const scheduled = activeInstall.schedulePoll(tick, handle, POLL_MAX_ROUNDS);
      handle.id = setInterval(scheduled, Number(window.PADIEM_PC_PAIRING_POLL_MS) || POLL_INTERVAL_DEFAULT_MS);
      poll = handle;
      view.wait.hidden = false;
    }

    async function load(silent, watching) {
      const version = ++readVersion;
      if (window.PadiemAuthGate?.authenticated() === false) {
        activeInstall?.unanswered();
        lastLinks = []; lastCodes = [];
        view.list.replaceChildren(); say(false, t.login); return;
      }
      if (!silent) say(true, t.loading);
      // A person's look may read the PC; the install poll only watches.
      const headers = { Accept: "application/json" };
      if (!watching) headers["X-Padiem-Look"] = "1";
      // Read through the one shared PadiemPcConnectFlow snapshot instead of
      // opening a second pairing read of our own.
      const flow = window.PadiemPcConnectFlow;
      const result = flow && typeof flow.refresh === "function"
        ? await flow.refresh()
        : await request(PAIRINGS, { method: "GET", headers });
      if (version !== readVersion || (watching && watching !== poll)) return;
      if (result.code === "pc_pairing_aborted") {
        // The page stopped its own read (its deadline): keep the list and say
        // the list is still being checked; a self-cancelled read is no failure.
        say(false, t.loading);
        return;
      }
      if (!result.ok || result.body?.ok === false) {
        view.list.replaceChildren();
        say(false, messageFor(result, t), result.code || undefined);
        activeInstall?.unanswered();
        return;
      }
      lastLinks = Array.isArray(result.body?.links) ? result.body.links : [];
      lastCodes = Array.isArray(result.body?.codes) ? result.body.codes : [];
      draw();
      if (!silent) say(true, "");
      if (activeInstall?.helperTicket) activeInstall.inspect(lastCodes);
      if (activeInstall?.claimed) view.reprepareInstallButton.hidden = true;
    }

    function draw() {
      view.list.replaceChildren();
      // A replaced row is the older record of a computer whose newer link took
      // over (#6694 C): it stays in the server's list, the card shows one line.
      const shown = lastLinks.filter(
        (link) => link.state !== "revoked" && link.state !== "replaced");
      view.section.dataset.empty = shown.length ? "false" : "true";
      view.help.hidden = shown.length > 0;
      if (!shown.length) {
        view.list.append(element("li", "pc-pairing-none", t.empty));
        return;
      }
      for (const link of shown) {
        view.list.append(linkRow(link, t, actions, closeMenus));
      }
    }

    function beginChange(message) {
      // A request is not a replacement. Keep the issued ticket's read, clock
      // and remaining poll budget until a new file or cancellation succeeds.
      if (activeInstall?.helperTicket) {
        view.status.hidden = false;
      } else {
        stopPoll();
        readVersion += 1;
      }
      say(true, message);
      return ++attempt;
    }

    function changeFailed(result) {
      if (!directConfirmed) say(false, messageFor(result, t), result.code || undefined);
    }

    async function download(lane, payload, fallbackExpiry) {
      const script = lane === "script";
      closeMenus();
      const current = beginChange(script && !payload ? t.connectingScript : t.connecting);
      const result = script
        ? await request(INSTALL_FILE, {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "text/plain" },
          body: JSON.stringify(payload || {}),
        })
        : await downloadProgram(payload);
      if (current !== attempt) return false;
      if (!result.ok || (script && !result.bytes && !result.text)) {
        // Only a missing program can switch a new download to the script.
        if (!script && !payload && result.code === "pc_pairing_connect_exe_unavailable") {
          return actions.connectScript();
        }
        changeFailed(result);
        return false;
      }
      if (script) saveFile(INSTALL_FILENAME, result.bytes ?? result.text);
      else saveFile(INSTALL_EXE_FILENAME, result.bytes, "application/octet-stream");
      await rememberInstall(result, lane, payload ? t.installReprepared : t.connected, fallbackExpiry);
      return true;
    }

    const actions = {
      async shareApproved() { await load(true); },
      connect: () => download("exe"),
      connectScript: () => download("script"),
      // Cancel one install this account handed out: the token is stamped and
      // its still-pending code is cancelled, so a file already downloaded no
      // longer pairs a PC. An install that already built a link only retires
      // the token; the PC itself is unlinked from its row menu.
      async cancelInstall() {
        if (!activeInstall?.codeId) return;
        const current = beginChange(t.connecting);
        const result = await request(
          `${PAIRINGS}/${encodeURIComponent(activeInstall.codeId)}/token/revoke`,
          { method: "POST" },
        );
        if (current !== attempt) return;
        if (!result.ok) {
          changeFailed(result);
          return;
        }
        stopPoll();
        forgetInstall();
        view.steps.hidden = true;
        await load(true);
        if (current === attempt) say(true, t.installCancelled);
      },
      // Replace the install with a fresh code and token, then re-download
      // through the same lane so exactly one pending install exists and the
      // owner once again holds a file that works.
      async reprepareInstall() {
        if (!activeInstall) return;
        // The server cannot reissue an already claimed code.
        if (!activeInstall.codeId || activeInstall.claimed) {
          return activeInstall.lane === "script" ? actions.connectScript() : actions.connect();
        }
        const current = beginChange(t.connecting);
        const reused = activeInstall.lane;
        const result = await request(
          `${PAIRINGS}/${encodeURIComponent(activeInstall.codeId)}/token/reissue`,
          { method: "POST" },
        );
        if (current !== attempt) return;
        if (!result.ok) {
          changeFailed(result);
          return;
        }
        const pairing = result.body?.pairing;
        const code = pairing && typeof pairing.code === "string" ? pairing.code : null;
        let token = null;
        try {
          token = new URL(String(pairing?.install_url), window.location?.origin)
            .searchParams.get("padiem_install_token");
        } catch (badUrl) {
          token = null;
        }
        if (!code || !token) {
          if (!directConfirmed) say(false, t.failed);
          return;
        }
        const payload = { code, install_token: token };
        await download(reused, payload, pairing.expires_at);
      },
      async issue() {
        say(true, t.issuing);
        const result = await request(PAIRINGS, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: "{}",
        });
        if (!result.ok) {
          say(false, messageFor(result, t), result.code || undefined);
          return null;
        }
        // The code is the PC's possession proof. It is returned to whoever
        // called this function and is never written into the page.
        const pairing = result.body?.pairing;
        await load(true);
        return pairing && typeof pairing.code === "string" ? pairing : null;
      },
      async renameLink(link, name) {
        if (typeof name !== "string" || !name.trim()) {
          say(false, t.refused);
          return false;
        }
        const result = await request(
          `${PAIRINGS}/${encodeURIComponent(link.link_id)}${LABEL_SUFFIX}`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ label: name.trim() }),
          },
        );
        if (!result.ok) {
          say(false, messageFor(result, t), result.code || undefined);
          return false;
        }
        await load(true);
        say(true, t.renamed);
        return true;
      },
      async revokeLink(link) {
        const result = await request(`${PAIRINGS}/${encodeURIComponent(link.link_id)}`, {
          method: "DELETE",
        });
        if (!result.ok) {
          say(false, messageFor(result, t), result.code || undefined);
          return;
        }
        await load(true);
        say(true, t.revokedLink);
      },
      async pauseLink(link) {
        const result = await request(
          `${PAIRINGS}/${encodeURIComponent(link.link_id)}/pause`,
          { method: "POST" },
        );
        if (!result.ok) {
          say(false, messageFor(result, t), result.code || undefined);
          return;
        }
        await load(true);
        say(true, t.pausedLink);
      },
      async resumeLink(link) {
        const result = await request(
          `${PAIRINGS}/${encodeURIComponent(link.link_id)}/resume`,
          { method: "POST" },
        );
        if (!result.ok) {
          say(false, messageFor(result, t), result.code || undefined);
          return;
        }
        await load(true);
        say(true, t.resumedLink);
      },
      // Kept without a screen (owner decision 2026-10-29): the drive-scope
      // features stay server-side and callable, but this card is a connect-
      // and-name surface now, so no control renders for them.
      async revokeRoot(link, root) {
        const result = await request(
          `${PAIRINGS}/${encodeURIComponent(link.link_id)}/roots/${encodeURIComponent(root.root_ref)}`,
          { method: "DELETE" },
        );
        if (!result.ok) {
          say(false, messageFor(result, t), result.code || undefined);
          return;
        }
        await load(true);
        say(true, t.revokedRoot);
      },
      async approveRoot(link, path) {
        if (typeof path !== "string" || !path.trim()) {
          say(false, t.refused);
          return;
        }
        const result = await request(
          `${PAIRINGS}/${encodeURIComponent(link.link_id)}/roots`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ path }),
          },
        );
        if (!result.ok) {
          say(false, `${t.refused} ${t.linkState[link.state] || ""}`.trim(),
            result.code || undefined);
          return;
        }
        await load(true);
        say(true, t.approved);
      },
    };

    view.connectButton.addEventListener("click", () => { void actions.connect(); });
    view.scriptButton.addEventListener("click", () => { void actions.connectScript(); });
    view.cancelInstallButton.addEventListener("click", () => { void actions.cancelInstall(); });
    view.reprepareInstallButton.addEventListener("click", () => { void actions.reprepareInstall(); });
    view.issueButton.addEventListener("click", () => { void actions.issue(); });
    // This card is not first-screen content: it sits inside the Connectors
    // dialog (and is moved into the Connectors view on first open). Reading the
    // pairing list on boot and again on every auth event was one of the
    // duplicate first-screen round trips. Load when the surface is actually
    // shown, and keep the usual refresh paths for it while it is.
    const surfaceOpen = () => {
      const host = card.closest("dialog");
      return !host || host.open === true;
    };
    const hostDialog = card.closest("dialog");
    if (hostDialog) {
      hostDialog.addEventListener("toggle", () => {
        if (hostDialog.open) void load(true);
      });
    }
    window.addEventListener("padiem:auth-state", () => {
      // A download or receipt belonging to a previous session cannot carry over.
      attempt += 1;
      readVersion += 1;
      if (activeInstall?.helperTicket || directConfirmed) {
        stopPoll();
        forgetInstall();
        view.steps.hidden = true;
        view.status.hidden = false;
        say(true, "");
      }
      if (surfaceOpen()) void load(true);
    });
    window.addEventListener("pageshow", () => { if (surfaceOpen()) void load(); });
    document.addEventListener("visibilitychange", () => {
      if (surfaceOpen() && document.visibilityState === "visible") void load(true);
    });
    new MutationObserver(() => {
      const next = locale();
      if (next === t) return;
      t = next;
      view.heading.textContent = t.heading;
      view.help.textContent = t.help;
      view.connectButton.textContent = t.connect;
      view.stepsTitle.textContent = t.stepsTitle;
      view.wait.textContent = t.wait;
      view.expiredText.textContent = t.expired;
      view.redownload.textContent = t.redownload;
      activeInstall?.repaint();
      if (directConfirmed) view.status.textContent = deadlineApi().directText().confirmed;
      view.scriptButton.textContent = t.connectScript;
      view.issueButton.textContent = t.issue;
      view.cancelInstallButton.textContent = t.installCancel;
      view.reprepareInstallButton.textContent = t.installReprepare;
      draw();
    }).observe(document.documentElement, {
      attributes: true, attributeFilter: ["lang"],
    });
    // The pairing list is the visible form of the shared pairing snapshot.
    // A retry from another surface (the card's status button or the detail
    // page's 다시 확인) can bring the answer back after a failed read or an
    // aborted one; redraw from that settled snapshot instead of leaving an
    // empty list under a "connected" head.
    window.addEventListener("padiem:pc-pairing-state", (event) => {
      const detail = event && event.detail;
      if (!detail || detail.read !== "ok" || !Array.isArray(detail.links)) return;
      if (lastLinks.length > 0) return;
      lastLinks = detail.links.slice();
      lastCodes = Array.isArray(detail.codes) ? detail.codes.slice() : [];
      draw();
      say(true, "");
    });
    if (surfaceOpen()) void load();
    return Object.assign(actions, { reload: () => { if (surfaceOpen()) void load(true); } });
  }

  if (typeof window === "undefined" || typeof document === "undefined") return;
  const boot = () => { window.padiemPcPairing = start() || null; };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot, { once: true });
  } else {
    boot();
  }
})();
