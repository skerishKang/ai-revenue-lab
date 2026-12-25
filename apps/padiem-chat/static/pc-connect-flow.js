// #5573 step 1 — the ONE "connect this computer" flow (2026-10-29 redesign).
//
// The owner's call: connecting a PC must finish on the first screen, not after
// finding the Connectors dialog. So every entry — the composer chip, the
// first-screen computer card, later the PC-request guidance — lands here:
//
//   no PC yet  -> a small modal: one title, one sentence, one button. Pressing
//                 it downloads the account's own connect program at once, the
//                 modal tells the two presses that remain ([file] -> [예]), and
//                 it re-reads the pairing list every few seconds. A ticketed
//                 install waits for its own direct receipt; other downloads
//                 finish on a new link as before.
//   PC present -> no modal at all. One line: "내 PC 연결됨 ✓".
//
// The flow persists nothing in the browser: no storage entry, no cookie. The
// server's pairing list is the only memory, and every surface re-reads it.
//
// What this is NOT: an authority. Every answer is a server answer from
// /api/pc/pairings, the session cookie is the only credential sent, no state
// here makes a PC executable, and no pairing code is shown. The modal watches
// the download's public id without inspecting any file credentials.
(() => {
  "use strict";

  const PAIRINGS = "/api/pc/pairings";
  const INSTALL_FILE = "/api/pc/pairings/install-file";
  const INSTALL_FILENAME = "padiem-pc-connect.ps1";
  const INSTALL_EXE = "/api/pc/pairings/install-exe";
  const INSTALL_EXE_FILENAME = "padiem-pc-connect.exe";
  const MAX_RESPONSE_BYTES = 32768;
  const PROGRAM_TIMEOUT_MS = 60000;
  const MAX_PROGRAM_BYTES = 262144;
  const REQUEST_TIMEOUT_MS = 12000;
  // The modal re-reads its own pairing list while the person runs the installer.
  // The window keys are test seams; the browser cadence is the four-second
  // default and the self-close is the two-second beat the owner asked for.
  const POLL_INTERVAL_DEFAULT_MS = 4000;
  const POLL_MAX_ROUNDS = 45;
  const CLOSE_DELAY_DEFAULT_MS = 2000;
  const STATE_EVENT = "padiem:pc-pairing-state";
  const CONNECTED_EVENT = "padiem:pc-connected";
  const STARTER_ID = "pcConnectStarter";
  const CHIP_ID = "composerPcStatus";

  // #7962: the 10-minute clock and the code states that end a wait live in one
  // shared module so this guide and the Connectors PC card cannot drift apart.
  const deadlineApi = () => window.PadiemPcInstallDeadline;

  // The shared connector vocabulary owns the four state lines and the name;
  // this module only decides when a state is true.
  function vocabStatus(key, fallback) {
    const v = window.PadiemConnectorVocabulary;
    return v && typeof v.status === "function" ? (v.status(key) || fallback) : fallback;
  }
  function vocabName(key, fallback) {
    const v = window.PadiemConnectorVocabulary;
    return v && typeof v.name === "function" ? (v.name(key) || fallback) : fallback;
  }
  // The server's connection_state is the only PC state word; this module only
  // reads that field and maps it through the one shared display table.
  function connectionDisplay() {
    return window.PadiemPcConnectionDisplay || null;
  }
  const COPY = Object.freeze({
    ko: {
      title: "이 컴퓨터를 연결할게요",
      desc: "처음 한 번만 작은 프로그램을 설치해요.",
      updateIncluded: "PC 연결 프로그램과 도우미의 자동 갱신 포함(설정에서 끌 수 있음)",
      install: "설치하고 연결하기",
      installing: "설치 파일을 준비하고 있습니다.",
      running: "받은 파일을 눌러 주세요 → [예]를 누르면 끝나요",
      warn: "경고가 뜨면 [추가 정보] → [실행]",
      wait: "연결을 확인하고 있습니다 — 몇 초마다 자동으로 확인합니다.",
      deadline: "이 파일은 받은 뒤 10분 안에 여세요.",
      remaining: "남은 시간 {time}",
      expired: "설치 파일 시간이 지났어요 — 새 파일을 받아 10분 안에 다시 열어 주세요",
      redownload: "다시 받기",
      done: "연결됐어요 ✓",
      login: "로그인한 뒤 다시 시도해 주세요.",
      notReady: "PC 연결 기능은 아직 준비 중입니다. 잠시 후 다시 시도해 주세요.",
      failed: "연결 파일을 준비하지 못했습니다. 다시 시도해 주세요.",
      close: "닫기",
      toast: "내 컴퓨터 연결됨 ✓",
      popoverTitle: "내 컴퓨터",
      popoverEmpty: "연결된 PC가 없습니다.",
      popoverDrives: "드라이브 보기",
      unnamed: "이름 없는 PC",
      connectedChip: "내 PC 연결됨",
      connectChip: "연결하기",
      starterConnected: "● 내 PC 연결됨",
      starterOffline: "○ 현재 연결 끊김",
      starterDisconnected: "○ 연결 안 됨",
      starterGuest: "로그인하면 쓸 수 있어요",
      // Fallbacks only. The shared connector vocabulary owns these four lines;
      // these exist for the moment before it loads, and say the same words.
      starterChecking: "확인 중…",
      starterFailed: "확인 실패 · 다시 시도",
    },
    en: {
      title: "Let's connect this computer",
      desc: "A small install runs once, the first time only.",
      updateIncluded: "Automatic updates of the PC connection program and its helper included (can be turned off in settings)",
      install: "Install and connect",
      installing: "Preparing the install file.",
      running: "Open the downloaded file → choose Yes, and you're done",
      warn: "If a warning appears, choose More info → Run",
      wait: "Checking the connection — re-checked automatically every few seconds.",
      deadline: "Run this file within 10 minutes of downloading it.",
      remaining: "Time left {time}",
      expired: "The install file has expired — download a new file and run it within 10 minutes.",
      redownload: "Download again",
      done: "Connected ✓",
      login: "Sign in and try again.",
      notReady: "PC pairing is not ready yet. Please try again shortly.",
      failed: "Could not prepare the connect file. Please retry.",
      close: "Close",
      toast: "My computer connected ✓",
      popoverTitle: "My computer",
      popoverEmpty: "No connected PC yet.",
      popoverDrives: "View drives",
      unnamed: "Unnamed PC",
      connectedChip: "My PC connected",
      connectChip: "Connect",
      starterConnected: "● My PC connected",
      starterOffline: "○ PC offline",
      starterDisconnected: "○ Not connected",
      starterGuest: "Sign in to use",
      starterChecking: "Checking…",
      starterFailed: "Check failed · Try again",
    },
  });

  function locale() {
    const lang = (document.documentElement.lang || "ko").toLowerCase();
    return COPY[lang.startsWith("en") ? "en" : "ko"];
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
    let ownDeadline = false;
    const timer = setTimeout(() => {
      ownDeadline = true;
      controller.abort();
    }, REQUEST_TIMEOUT_MS);
    try {
      let response = await fetch(url, {
        credentials: "same-origin",
        signal: controller.signal,
        headers: { Accept: "application/json" },
        ...options,
      });
      // #6460 4-2: a 401 here is usually the short-lived shared access cookie
      // expiring before the screen's refresh tick. One silent refresh, one
      // retry — the pairing session itself is untouched.
      if (response.status === 401 && window.PadiemSharedSession) {
        if (await window.PadiemSharedSession.refreshOnce()) {
          response = await fetch(url, {
            credentials: "same-origin",
            signal: controller.signal,
            headers: { Accept: "application/json" },
            ...options,
          });
        }
      }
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
            return { ok: false, code: "pc_pairing_too_large", status: 0, body: null };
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
      // A deadline that passes without an answer is told apart from a request
      // the page stopped (it left, or another read took over) so the deadline
      // faces the failure rule and the stopped read is never a failure.
      const retry = window.PadiemPcConnectRetry;
      const failureCode = retry?.failure(ownDeadline, controller.signal.aborted,
        networkError?.name);
      if (failureCode) return retry.failureResult(failureCode);
      return { ok: false, code: null, status: 0, body: null, text: "" };
    } finally {
      clearTimeout(timer);
    }
  }

  function saveFile(name, content, type = "text/plain;charset=utf-8") {
    const url = URL.createObjectURL(new Blob([content], { type }));
    const link = element("a");
    link.href = url;
    link.download = name;
    link.click();
    URL.revokeObjectURL(url);
  }

  async function downloadProgram(url) {
    // The program is bytes, not text: reading it through the text path would
    // rewrite every byte that is not valid UTF-8 and hand over a file that
    // does not run. Same origin, same session cookie.
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), PROGRAM_TIMEOUT_MS);
    try {
      // The list read renews an expired access cookie once; the program asks the same way.
      const response = await (window.PadiemPcLogin?.send || fetch)(url, {
        method: "POST",
        credentials: "same-origin",
        signal: controller.signal,
        headers: { "Content-Type": "application/json", Accept: "application/octet-stream" },
        body: "{}",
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
      return { ok: false, status: 0, code: null };
    } finally {
      clearTimeout(timer);
    }
  }

  const state = {
    links: [],
    codes: [],
    selectedDeviceId: null,
    read: "idle", // idle | ok | not_ready | unavailable | login
    everRead: false, // display only: has any read answered this session
    polling: null,
    // A page/static harness with no pairing route at all keeps the older
    // directory snapshot as its fallback; an answered-but-failed route is a
    // real failure and never falls back.
    endpointMissing: false,
  };

  // The pairing list already carries the server's per-link connection_state.
  // This module never re-derives a state from online/helper flags: it takes
  // the server verdict as-is (aggregating several links only by precedence).
  // The web session ended: the PC state is unknown, never "check failed" or
  // "not connected". null keeps the failure word (the session is unconfirmed).
  const loginKind = () => window.PadiemPcLogin?.kind?.() || null;

  function serverState() {
    if (state.read === "login") return loginKind() || "check_failed";
    if (state.read === "not_ready" || state.read === "unavailable") return "check_failed";
    if (state.read !== "ok") return "checking";
    const display = connectionDisplay();
    return display ? display.aggregate(state.links) : "check_failed";
  }

  function classifiedState() {
    return serverState();
  }

  function displayState() {
    if (window.PadiemAuthGate?.authenticated?.() === false) return loginKind() || "guest";
    return serverState();
  }

  function publish() {
    const detail = {
      state: classifiedState(),
      connection_state: classifiedState(),
      links: state.links.slice(),
      selectedDeviceId: state.selectedDeviceId,
      read: state.read,
      endpointMissing: state.endpointMissing === true,
    };
    try {
      window.dispatchEvent(new CustomEvent(STATE_EVENT, { detail }));
    } catch (eventError) {
      /* a listener must never break the flow */
    }
    paintSurfaces();
  }

  // The connect flow, the Connectors card and the quote runtime all ask for
  // this one owner-scoped list on the first screen. They share a single read:
  // the in-flight promise while it is open, the just-answered result inside a
  // short window, and nothing after that. The window is per page and per
  // owner (an auth event invalidates it), so no answer is shared across
  // accounts or stored outside memory.
  const PAIRINGS_READ_WINDOW_MS = 2000;
  let pairingsInFlight = null;
  let pairingsReadAt = 0;
  // A read begun under one signed-in state must never repaint another. The
  // counter is bumped when the owner can have changed, and the settling read
  // discards itself.
  let pairingsGeneration = 0;

  function invalidatePairings() {
    pairingsReadAt = 0;
  }

  function answeredPairings() {
    if (!pairingsReadAt || state.read !== "ok") return null;
    if (Date.now() - pairingsReadAt >= PAIRINGS_READ_WINDOW_MS) return null;
    return {
      ok: true,
      status: 200,
      body: {
        ok: true, links: state.links.slice(), codes: state.codes.slice(),
        selectedDeviceId: state.selectedDeviceId,
      },
    };
  }

  async function readPairings(options = {}) {
    if (window.PadiemAuthGate?.authenticated() === false) {
      activeInstall?.unanswered();
      state.links = []; state.codes = []; state.selectedDeviceId = null;
      state.read = loginKind() ? "login" : "unavailable"; state.everRead = false;
      invalidatePairings();
      publish();
      return {ok: false, status: 401};
    }
    // An explicit refresh is a request for the server's current answer and is
    // never served from the short window.
    if (options.force !== true) {
      const answered = answeredPairings();
      if (answered) return answered;
      if (pairingsInFlight) return pairingsInFlight;
    }
    const generation = ++pairingsGeneration;
    const install = activeInstall;
    const run = (async () => {
      // A person opened or pressed something: the server may read the PC for this list. The install poll
      // below only watches for a change and is shown what is stored.
      const ask = () => request(PAIRINGS, options.poll ? { method: "GET" } : {
        method: "GET", headers: { Accept: "application/json", "X-Padiem-Look": "1" } });
      const pollCurrent = () => !(options.poll && options.poll !== state.polling);
      let result = await ask();
      if (generation !== pairingsGeneration) return result;
      if (!pollCurrent()) return result;
      const retry = window.PadiemPcConnectRetry;
      if (retry?.needsReRead(result, state)) {
        // The deadline passed and nothing was ever confirmed: one automatic
        // re-read, still 확인 중… while it runs.
        state.read = "checking";
        publish();
        result = await ask();
        if (generation !== pairingsGeneration) return result;
        if (!pollCurrent()) return result;
      }
      const settled = retry?.settle(result, {
        state, publish, install: install === activeInstall ? install : null,
      });
      if (settled) return settled.result;
      // Any settled server answer (including a refusal or a failed read) moves
      // the display out of "확인 중…" into the vocabulary's settled line.
      state.everRead = true;
      if (result.ok && result.body?.ok !== false && Array.isArray(result.body?.links)) {
        state.links = result.body.links;
        state.codes = Array.isArray(result.body.codes) ? result.body.codes : [];
        state.selectedDeviceId = typeof result.body.selectedDeviceId === "string"
          && result.body.selectedDeviceId ? result.body.selectedDeviceId : null;
        state.read = "ok";
        state.endpointMissing = false;
        pairingsReadAt = Date.now();
        if (install?.helperTicket && install === activeInstall) install.inspect(state.codes);
      } else if (result.status === 401 && loginKind()) {
        state.links = []; state.codes = []; state.selectedDeviceId = null;
        state.read = "login";
        state.endpointMissing = false;
      } else if (result.code === "pc_pairing_not_ready" || result.status === 503) {
        state.selectedDeviceId = null;
        state.read = "not_ready";
        state.endpointMissing = false;
      } else {
        state.selectedDeviceId = null;
        state.read = "unavailable";
        state.endpointMissing = result.status === 404 || result.status === 405 || result.status === 501;
      }
      if (state.read !== "ok" && install === activeInstall) install?.unanswered();
      publish();
      return result;
    })();
    const shared = run.finally(() => {
      if (pairingsInFlight === shared) pairingsInFlight = null;
    });
    pairingsInFlight = shared;
    return shared;
  }

  function refusalMessage(result, t) {
    if (result.status === 401) return t.login;
    if (result.code === "pc_pairing_not_ready"
      || result.code === "pc_pairing_install_url_missing") return t.notReady;
    return t.failed;
  }

  /* -- the surfaces this module repaints (chip affordance, starter card) ----- */

  function paintSurfaces() {
    const t = locale();
    const currentState = classifiedState();
    const connected = currentState === "ready";
    const chip = document.getElementById(CHIP_ID);
    if (chip) {
      let action = chip.querySelector(".pc-connect-chip-action");
      if (!action) {
        action = element("span", "pc-connect-chip-action");
        chip.append(action);
      }
      action.textContent = t.connectChip;
      // The connect affordance appears only when the server answered "none".
      const shown = displayState();
      action.hidden = connected || chip.dataset.state === "ready" || shown !== "none";
      chip.dataset.pcConnect = currentState;
      chip.dataset.pcConnectDisplay = shown;
    }
    const starter = document.getElementById(STARTER_ID);
    if (starter) {
      const line = starter.querySelector("[data-pc-connect-state]");
      if (line) {
        const shown = displayState();
        const api = connectionDisplay();
        const display = api ? api.of(shown) : null;
        const fallback = {
          ready: t.starterConnected,
          offline: t.starterOffline,
          none: t.starterDisconnected,
          guest: t.starterGuest,
          checking: t.starterChecking,
          check_failed: t.starterFailed,
        }[shown] || t.starterDisconnected;
        line.textContent = display ? display.label : fallback;
        if (display) line.style.color = display.color;
      }
    }
  }

  /* -- the modal -------------------------------------------------------------- */

  const view = { modal: null, parts: null };
  let activeInstall = null;
  let modalVersion = 0;
  let closeTimer = null;

  function forgetInstall() {
    modalVersion += 1;
    stopPoll();
    clearTimeout(closeTimer);
    activeInstall?.clear();
    activeInstall = null;
    setExpired(false);
  }

  // The recovery sentence and its 다시 받기 button are two elements, each riding
  // an existing class (the refusal text and the one big install button), so the
  // pair is shown and hidden together instead of adding a wrapper rule.
  function setExpired(on) {
    if (!view.parts) return;
    view.parts.expiredText.hidden = !on;
    view.parts.redownload.hidden = !on;
  }

  function rememberInstall(result, baseline) {
    forgetInstall();
    activeInstall = deadlineApi().watchInstall(result, view.parts, locale, finishInstall);
    showPhase("running");
    activeInstall.start();
    if (view.parts.expiredText.hidden) startPoll(baseline);
  }

  function finishInstall(reason) {
    if (reason === "confirmed") return showDone();
    stopPoll();
    showPhase("expired");
    view.parts.redownload.textContent = locale().redownload;
    view.parts.redownload.disabled = false;
  }

  function showDone(fresh) {
    stopPoll();
    activeInstall?.clear();
    showPhase("done");
    if (fresh) {
      activeInstall = null;
      const t = locale();
      view.parts.done.textContent = fresh.label ? `${t.done} (${fresh.label})` : t.done;
      try {
        window.dispatchEvent(new CustomEvent(CONNECTED_EVENT, { detail: { link: fresh } }));
      } catch (eventError) { /* a listener must never break the flow */ }
    } else {
      // A code receipt identifies no particular row in the links list.
      view.parts.done.textContent = deadlineApi().directText().confirmed;
    }
    const delay = Number(window.PADIEM_PC_CONNECT_CLOSE_MS);
    closeTimer = setTimeout(() => {
      if (view.modal && !view.modal.hidden) closeModal();
    }, Number.isFinite(delay) && delay >= 0 ? delay : CLOSE_DELAY_DEFAULT_MS);
  }

  function installModal() {
    if (view.modal) return view;
    const t = locale();
    const backdrop = element("div", "pc-connect-backdrop");
    backdrop.hidden = true;
    const modal = element("div", "pc-connect-modal");
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-labelledby", "pcConnectModalTitle");
    const close = element("button", "pc-connect-close", "×");
    close.type = "button";
    close.setAttribute("aria-label", t.close);
    const title = element("h2", "pc-connect-modal-title", t.title);
    title.id = "pcConnectModalTitle";
    const desc = element("p", "pc-connect-modal-desc", t.desc);
    const updateNote = element("p", "pc-connect-modal-desc", t.updateIncluded);
    const install = element("button", "pc-connect-install", t.install);
    install.type = "button";
    const run = element("p", "pc-connect-run", t.running);
    run.hidden = true;
    const warn = element("p", "pc-connect-warn", t.warn);
    warn.hidden = true;
    const wait = element("p", "pc-connect-wait", t.wait);
    wait.hidden = true;
    // The countdown rides the wait line's own class and adds only a hook name,
    // so the sheet gains no rule for it.
    const deadline = element("p", "pc-connect-wait pc-connect-deadline");
    deadline.hidden = true;
    const expiredText = element("p", "pc-connect-refusal pc-connect-expired-copy", t.expired);
    expiredText.hidden = true;
    const redownload = element("button", "pc-connect-install pc-connect-redownload", t.redownload);
    redownload.type = "button";
    redownload.hidden = true;
    const done = element("p", "pc-connect-done");
    done.hidden = true;
    const refusal = element("p", "pc-connect-refusal");
    refusal.setAttribute("role", "alert");
    modal.append(close, title, desc, updateNote, install, run, warn, wait, deadline, expiredText,
      redownload, done, refusal);
    backdrop.append(modal);
    document.body.append(backdrop);
    view.modal = backdrop;
    view.parts = {
      modal, close, title, desc, updateNote, install, run, warn, deadline, wait,
      expiredText, redownload, done, refusal,
    };

    close.addEventListener("click", () => closeModal());
    backdrop.addEventListener("click", (event) => {
      if (event && event.target === backdrop) closeModal();
    });
    document.addEventListener("keydown", (event) => {
      if (event && event.key === "Escape" && !backdrop.hidden) closeModal();
    });
    install.addEventListener("click", () => { void startConnect(); });
    redownload.addEventListener("click", () => { void startConnect(); });
    return view;
  }

  function showPhase(which) {
    const p = view.parts;
    p.install.hidden = which !== "offer";
    p.updateNote.hidden = which !== "offer";
    p.run.hidden = which !== "running";
    p.warn.hidden = which !== "running";
    p.deadline.hidden = which !== "running";
    p.wait.hidden = which !== "running";
    setExpired(which === "expired");
    p.done.hidden = which !== "done";
    if (which !== "refusal") p.refusal.textContent = "";
    p.done.textContent = "";
  }

  function openModal() {
    const v = installModal();
    view.lastFocus = document.activeElement;
    forgetInstall();
    v.parts.title.textContent = locale().title;
    v.parts.desc.textContent = locale().desc;
    v.parts.updateNote.textContent = locale().updateIncluded;
    v.parts.install.textContent = locale().install;
    v.parts.install.disabled = false;
    v.parts.redownload.disabled = false;
    v.parts.close.setAttribute("aria-label", locale().close);
    showPhase("offer");
    v.modal.hidden = false;
    v.parts.install.focus({ preventScroll: true });
  }

  function closeModal() {
    forgetInstall();
    if (!view.modal) return;
    view.modal.hidden = true;
    if (view.lastFocus && typeof view.lastFocus.focus === "function") {
      view.lastFocus.focus({ preventScroll: true });
    }
  }

  function stopPoll() {
    if (state.polling) clearInterval(state.polling.id);
    state.polling = null;
  }

  function startPoll(baselineIds) {
    stopPoll();
    const handle = { id: 0, rounds: 0 };
    const tick = async (atDeadline = false) => {
      if (state.polling !== handle || handle.busy) return;
      if (!view.modal || view.modal.hidden) {
        stopPoll();
        return;
      }
      if (document.visibilityState === "hidden") return;
      handle.busy = true;
      handle.rounds += 1;
      if (atDeadline) activeInstall.beginFinalRead();
      // The poll exists to observe a change, so it always asks the server.
      await readPairings({ force: true, poll: handle });
      handle.busy = false;
      if (state.polling !== handle || atDeadline) return;
      if (!activeInstall?.helperTicket) {
        const fresh = state.links.find((link) =>
          link && link.state === "active" && !baselineIds.has(link.link_id));
        if (fresh) return showDone(fresh);
        activeInstall?.inspect(state.codes);
      }
      if (handle.rounds >= POLL_MAX_ROUNDS) {
        // The poll cap stays: polling stops here with no extra server load.
        // The deadline timer is not cleared: it keeps ticking until the
        // pairing expiry, so the wait can still reach the expired screen.
        stopPoll();
      }
    };
    const scheduled = activeInstall.schedulePoll(tick, handle, POLL_MAX_ROUNDS);
    handle.id = setInterval(scheduled, Number(window.PADIEM_PC_CONNECT_POLL_MS) || POLL_INTERVAL_DEFAULT_MS);
    state.polling = handle;
  }

  async function startConnect() {
    const current = ++modalVersion;
    const p = view.parts;
    const t = locale();
    p.refusal.textContent = t.installing;
    p.install.disabled = true;
    p.redownload.disabled = true;
    const baseline = new Set(state.links.map((link) => link.link_id));
    const program = await downloadProgram(INSTALL_EXE);
    if (current !== modalVersion) return false;
    p.install.disabled = false;
    p.redownload.disabled = false;
    if (program.ok) {
      saveFile(INSTALL_EXE_FILENAME, program.bytes, "application/octet-stream");
      rememberInstall(program, baseline);
      return true;
    }
    // Only one refusal is worth falling back on: this build carries no reviewed
    // program. Any other answer is the same the script lane would give, and
    // silently switching files would hide it.
    if (program.code === "pc_pairing_connect_exe_unavailable") {
      const script = await request(INSTALL_FILE, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "text/plain" },
        body: "{}",
      });
      if (current !== modalVersion) return false;
      if (script.ok && (script.bytes || script.text)) {
        saveFile(INSTALL_FILENAME, script.bytes ?? script.text);
        rememberInstall(script, baseline);
        return true;
      }
      p.refusal.textContent = refusalMessage(script, t);
      return false;
    }
    p.refusal.textContent = refusalMessage(program, t);
    if (program.status === 401 && loginKind()) {
      closeModal(); // the session ended meanwhile: the sign-in window takes over
      state.read = "login";
      publish();
      window.PadiemPcLogin.prompt();
    }
    return false;
  }

  /* -- the one-line notice (a PC is already connected: no modal) -------------- */

  function toast(text) {
    let note = document.querySelector(".pc-connect-note");
    if (!note) {
      note = element("p", "pc-connect-note");
      note.setAttribute("role", "status");
      document.body.append(note);
    }
    note.textContent = text;
    note.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => { note.hidden = true; }, 3000);
  }

  /* -- the PC-list popover ----------------------------------------------------- */

  const popoverView = { root: null };

  function installPopover() {
    if (popoverView.root) return popoverView;
    const root = element("div", "pc-connect-popover");
    root.hidden = true;
    const title = element("p", "pc-connect-popover-title", vocabName("computer", locale().popoverTitle));
    const list = element("ul", "pc-pairing-list");
    const empty = element("p", "pc-connect-popover-empty", locale().popoverEmpty);
    // #6536: the drive list lives in the existing device manager panel. That
    // panel lost its own entry line when this popover became the one entry, so
    // the popover carries the single action that reopens it. No drive data is
    // read here; the panel owns its own authenticated read.
    const drives = element("button", "pc-connect-popover-drives", locale().popoverDrives);
    drives.type = "button";
    drives.hidden = true;
    drives.addEventListener("click", () => {
      const toggle = document.getElementById("clawDeviceManagerToggle");
      hidePopover();
      if (toggle && typeof toggle.click === "function") toggle.click();
    });
    root.append(title, list, empty, drives);
    document.body.append(root);
    popoverView.root = root;
    popoverView.list = list;
    popoverView.empty = empty;
    popoverView.title = title;
    popoverView.drives = drives;
    document.addEventListener("click", (event) => {
      const target = event && event.target;
      if (target && typeof target.closest === "function"
        && (target.closest(".pc-connect-popover") || target.closest(`#${CHIP_ID}`))) return;
      hidePopover();
    });
    document.addEventListener("keydown", (event) => {
      if (event && event.key === "Escape") hidePopover();
    });
    return popoverView;
  }

  function hidePopover() {
    if (!popoverView.root) return;
    popoverView.root.hidden = true;
    if (popoverView.trigger) {
      popoverView.trigger.setAttribute("aria-expanded", "false");
      popoverView.trigger = null;
    }
  }

  // #6694 (A): an active link whose MeshCentral node is offline reads as
  // 오프라인, with the moment the node was last actually connected beside it.
  function formatLastSeen(value) {
    if (typeof value !== "string" || !value) return "";
    const at = new Date(value);
    if (Number.isNaN(at.getTime())) return "";
    const pad = (n) => String(n).padStart(2, "0");
    return at.getFullYear() + "-" + pad(at.getMonth() + 1) + "-" + pad(at.getDate())
      + " " + pad(at.getHours()) + ":" + pad(at.getMinutes());
  }

  function rowStateLabel(link) {
    const api = connectionDisplay();
    if (api && typeof link.connection_state === "string" && api.STATES.includes(link.connection_state)) {
      let label = api.label(link.connection_state);
      if (link.connection_state === "offline") {
        const lastSeen = formatLastSeen(link.last_seen_at);
        const english = (document.documentElement.lang || "ko").toLowerCase().startsWith("en");
        if (lastSeen) label += english ? " · last seen " + lastSeen : " · 마지막 접속 " + lastSeen;
      }
      return label;
    }
    const labels = {
      active: ["연결됨", "Connected"],
      offline: ["현재 연결 끊김", "Offline"],
      paused: ["멈춤", "Paused"],
      pending_verification: ["확인 대기 중", "Waiting"],
      revoked: ["연결 끊기", "Revoked"],
    };
    const stateKey = link.state === "active" && link.online !== true ? "offline" : link.state;
    const pair = labels[stateKey];
    const english = (document.documentElement.lang || "ko").toLowerCase().startsWith("en");
    let label = pair ? (english ? pair[1] : pair[0]) : (link.state || "");
    if (stateKey === "offline") {
      const lastSeen = formatLastSeen(link.last_seen_at);
      if (lastSeen) {
        label += english ? " · last seen " + lastSeen : " · 마지막 접속 " + lastSeen;
      }
    }
    return label;
  }

  function paintPopover() {
    const v = installPopover();
    const t = locale();
    v.title.textContent = vocabName("computer", t.popoverTitle);
    v.empty.textContent = t.popoverEmpty;
    v.list.replaceChildren();
    const shown = state.links.filter(
      (link) => link && link.state !== "revoked" && link.state !== "replaced");
    v.drives.textContent = t.popoverDrives;
    v.drives.hidden = !shown.length || !document.getElementById("clawDeviceManagerToggle");
    if (!shown.length) {
      v.empty.hidden = false;
      return;
    }
    v.empty.hidden = true;
    for (const link of shown) {
      const row = element("li", "pc-pairing-link");
      const name = element("span", "pc-pairing-name",
        window.PadiemPcConnectionDisplay?.name?.(link) || link.label || t.unnamed);
      name.title = name.textContent;
      const badge = element("span", "pc-pairing-state", rowStateLabel(link));
      badge.dataset.state = typeof link.connection_state === "string"
        ? link.connection_state
        : String(link.state === "active" && link.online !== true ? "offline" : (link.state || ""));
      row.append(name, badge);
      v.list.append(row);
      // Its own line under the row: the same small text the Connectors card shows below a name.
      const reason = connectionDisplay()?.offlineReason?.(link);
      if (reason) v.list.append(element("li", "pc-pairing-detail", reason));
    }
  }

  function togglePopover(trigger) {
    const v = installPopover();
    if (!v.root.hidden && popoverView.trigger === trigger) {
      hidePopover();
      return;
    }
    paintPopover();
    v.root.hidden = false;
    const box = trigger.getBoundingClientRect();
    const width = v.root.getBoundingClientRect().width || 264;
    const left = Math.max(8, Math.min(box.right - width, window.innerWidth - width - 8));
    v.root.style.left = Math.round(left) + "px";
    v.root.style.top = Math.round(Math.max(8, box.top - 8)) + "px";
    v.root.style.transform = "translateY(-100%)";
    if (trigger) {
      trigger.setAttribute("aria-expanded", "true");
      popoverView.trigger = trigger;
    }
  }

  /* -- the one entry every surface calls --------------------------------------- */

  async function open() {
    const t = locale();
    // A person opened this surface: answer from the server, not a window.
    await readPairings({ force: true });
    if (state.read === "login") return window.PadiemPcLogin.prompt();
    if (classifiedState() === "ready") {
      toast(t.toast);
      return "connected";
    }
    openModal();
    return "modal";
  }

  /* -- wiring the first-screen surfaces ---------------------------------------- */

  function wireStarter() {
    const starter = document.getElementById(STARTER_ID);
    if (!starter || starter.dataset.pcConnectFlow === "true") return;
    starter.dataset.pcConnectFlow = "true";
    // #8211: the first-screen computer card opens the connection screen's PC
    // card — the one surface that lists every connected PC with its helper
    // state and carries the same one-click install — instead of stacking a
    // second install surface over the chat home.
    starter.addEventListener("click", (event) => {
      event.preventDefault();
      try {
        if (window.location.hash !== "#padiem-connectors") {
          window.location.hash = "#padiem-connectors";
        }
      } catch (_) { /* an address that refuses the fragment still opens below */ }
      // The listener lives on document: dispatch there, not on window.
      document.dispatchEvent(new CustomEvent("padiem:connectors-pc-open"));
    });
  }

  function wireLangRepaint() {
    new MutationObserver(() => {
      paintSurfaces();
      if (view.modal && !view.modal.hidden) {
        const t = locale();
        view.parts.title.textContent = t.title;
        view.parts.desc.textContent = t.desc;
        view.parts.install.textContent = t.install;
        view.parts.run.textContent = t.running;
        view.parts.warn.textContent = t.warn;
        view.parts.wait.textContent = t.wait;
        view.parts.expiredText.textContent = t.expired;
        view.parts.redownload.textContent = t.redownload;
        activeInstall?.repaint();
        if (activeInstall?.confirmed) {
          view.parts.done.textContent = deadlineApi().directText().confirmed;
        }
        view.parts.close.setAttribute("aria-label", t.close);
      }
      if (popoverView.root && !popoverView.root.hidden) paintPopover();
    }).observe(document.documentElement, { attributes: true, attributeFilter: ["lang"] });
  }

  if (typeof window === "undefined" || typeof document === "undefined") return;
  const boot = () => {
    window.PadiemPcConnectFlow = {
      open,
      openModal: () => (state.read === "login" ? window.PadiemPcLogin.prompt() : openModal()),
      closeModal,
      togglePopover,
      refresh: () => readPairings({ force: true }),
      read: () => readPairings(),
      sharedFetch: (url) => url === PAIRINGS
        ? readPairings().then((result) => ({
          ok: Boolean(result && result.ok),
          status: Number(result && result.status) || 0,
          json: async () => (result ? result.body : null),
        }))
        : request(url, { method: "GET", credentials: "same-origin" }),
      invalidate: invalidatePairings,
      current: () => ({
        state: classifiedState(),
        connection_state: classifiedState(),
        read: state.read,
        everRead: state.everRead,
        endpointMissing: state.endpointMissing === true,
        links: state.links.slice(),
        codes: state.codes.slice(),
        selectedDeviceId: state.selectedDeviceId,
      }),
    };
    wireStarter();
    wireLangRepaint();
    let lastSignedIn = window.PadiemAuthGate?.authenticated?.() === true;
    window.addEventListener("padiem:auth-state", () => {
      // A session event may be a different owner: never answer it from the
      // window a previous one filled, and never let a read begun before it
      // repaint. Concurrent callers still share the one read this starts.
      const signedIn = window.PadiemAuthGate?.authenticated?.() === true;
      if (signedIn !== lastSignedIn) {
        lastSignedIn = signedIn;
        pairingsGeneration += 1;
        pairingsInFlight = null;
      }
      invalidatePairings();
      state.links = [];
      state.codes = [];
      state.selectedDeviceId = null;
      // The next read has not settled yet: show 확인 중… while it is in
      // flight, never the failure word for a request that has not answered.
      state.read = "checking";
      state.everRead = false;
      state.endpointMissing = false;
      publish();
      if (activeInstall?.helperTicket || view.parts?.install.disabled) closeModal();
      else forgetInstall();
      void readPairings();
    });
    void readPairings();
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot, { once: true });
  } else {
    boot();
  }
})();
