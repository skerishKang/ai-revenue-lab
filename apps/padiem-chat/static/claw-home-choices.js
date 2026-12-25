/* Padiem Claw first-use destinations: reuse the existing Chat four-card shell.
 * No copy of the composer, image, auth, approval, or connector implementation.
 * Cards open the already-existing Connectors dialog and owner-scoped PC list.
 * No download URL, device connection, GitHub write access or success is forged.
 */
(() => {
  "use strict";

  const actions = Object.freeze({
    clawComputerWorkspace: "connectorComputerCard",
    clawDriveWorkspace: 'capability-card[data-connector="google-drive"]',
    clawGithubWorkspace: "connectorGithubCard",
  });

  function install() {
    const shell = document.querySelector(".app-shell");
    const opener = document.getElementById("connectorsNavButton");
    const dialog = document.getElementById("connectorsDialog");
    if (!shell || !opener || !dialog) return;

    function isClawHome() {
      return shell.dataset.state === "claw" &&
        document.getElementById("clawWorkspace")?.dataset.view === "general";
    }

    // #4139: this tab's existing signed-in Claw click is the ONLY approval
    // intent. No URL/session storage, manual code, extra checkbox or retry.
    const pcChannelName = "padiem-claw-pc-connect-v1";
    const pcOfferRef = /^link\.[0-9a-f]{32}$/;
    // First-time install may take 30m, but an individual Broker offer expires
    // in 90s. A new owner click after that TTL may retry the real native launch.
    const pcIntentLifetimeMs = 30 * 60 * 1000;
    const pcOfferRetryIntervalMs = 90 * 1000;
    let pcChannel = null;
    let pcIntent = null;
    let pcApprovalPending = false;
    // Constant-only diagnostic stages. Never log IDs, refs, payloads, cookies.
    function pcStage(code) {
      console.info("PADIEM_4139_STAGE=" + code);
      // Bounded, in-memory readback only. No browser persistence, request
      // refs, account/device identifiers or payloads.
      const safe = /^(?:receiver_js_loaded|receiver_ready|click_intent_created|native_uri_issued|pagehide_intent_cleared|offer_message_received|offer_intent_absent|offer_context_rejected|approve_post_dispatch|approve_fetch_rejected|approve_http_(?:[1-5][0-9]{2}|unknown)|approve_denied_[a-z_]{1,65}|approve_receipt_(?:valid|read_failed|too_large|json_invalid|contract_invalid)|approve_failed)$/;
      if (!safe.test(code)) return;
      try {
        const saved = window.__padiemPcConnectStages;
        const previous = Array.isArray(saved) ? saved.filter(
          (entry) => typeof entry === "string" && safe.test(entry)).slice(-23) : [];
        previous.push(code);
        window.__padiemPcConnectStages = previous;
      } catch {
        // Console logging remains sufficient if the page forbids readback.
      }
    }
    pcStage("receiver_js_loaded");

    function signedIn() {
      return document.querySelector(".sidebar-account")?.dataset.accountState === "signed_in";
    }

    // A guest card click must go to the EXISTING PADIEM authentication UI,
    // never to the Windows protocol, installer, or connector management.
    // We do not remember a privileged click across the login boundary.
    function promptForPcLogin() {
      // The page may still look signed in after the web session ended.
      if (window.PadiemPcLogin?.needed()) { window.PadiemPcLogin.prompt(); return true; }
      if (signedIn()) return false;
      pcNote("\uCEF4\uD4E8\uD130\uB97C \uC5F0\uACB0\uD558\uB824\uBA74 \uBA3C\uC800 Padiem\uC5D0 \uB85C\uADF8\uC778\uD574 \uC8FC\uC138\uC694.",
             "Sign in to Padiem before connecting your computer.");
      const hint = document.getElementById("clawPcCardStatus");
      if (hint) hint.textContent = document.documentElement.lang === "en"
        ? "Sign in first" : "\uB85C\uADF8\uC778\uD558\uC138\uC694";
      const login = document.getElementById("loginButton");
      const account = document.querySelector(".sidebar-account");
      // A mismatched/loading account must never accidentally click Logout.
      if (account?.dataset.accountState === "signed_in" ||
          !login || login.hidden || login.disabled) return true;
      login.click(); // opens the canonical app.js auth dialog, no extra modal
      return true;
    }

    function pcNote(ko, en) {
      const note = document.getElementById("clawComputerLiveStatus");
      if (!note) return;
      note.textContent = document.documentElement.lang === "en" ? en : ko;
      note.hidden = false;
    }

    // Existing server-defined public denial enums only. Do not log arbitrary
    // response data, tokens, refs, cookies, device IDs or exception messages.
    const pcApprovalDenials = new Set([
      "canonical_session_required", "connector_enrollment_csrf_denied",
      "enrollment_server_dependency_unavailable",
      "explicit_pc_consent_required", "invalid_pending_pc_request",
      "pending_pc_unavailable", "pending_pc_not_authenticated",
      "pending_pc_expired", "canonical_consent_unavailable",
      "canonical_consent_unconfirmed", "canonical_challenge_unavailable",
      "canonical_challenge_invalid", "pc_delivery_unconfirmed",
      // #3099: the canonical Broker already holds an ACTIVE binding for this
      // device. Keep the exact code so the owner sees "already registered"
      // instead of a generic failure or a credential timeout.
      "duplicate_device_binding",
    ]);

    async function approveReadyPc(requestRef) {
      let alreadyRegistered = false;
      try {
        // Existing authenticated, same-origin/CSRF-guarded owner POST contract.
        let response;
        try {
          response = await fetch("/api/claw/connector/enrollments/approve-link", {
            method: "POST", mode: "same-origin", credentials: "same-origin",
            redirect: "error", referrerPolicy: "no-referrer", cache: "no-store",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ request_ref: requestRef }),
          });
        } catch {
          // Redirect disallowed by fetch, network/transport errors, etc.
          pcStage("approve_fetch_rejected");
          throw new Error("owner_approval_transport");
        }
        pcStage("approve_http_" + (Number.isInteger(response.status) &&
          response.status >= 100 && response.status <= 599 ? response.status : "unknown"));
        if (!response.ok) {
          let safeCode = "unclassified";
          try {
            const denialBody = await response.text();
            if (denialBody.length <= 2048) {
              const denial = JSON.parse(denialBody);
              const code = denial?.error?.code;
              if (denial?.ok === false && pcApprovalDenials.has(code)) safeCode = code;
            }
          } catch {
            // Diagnostic body unavailable; preserve the HTTP status and reject.
          }
          pcStage("approve_denied_" + safeCode);
          if (safeCode === "duplicate_device_binding") {
            // A definite canonical answer, not a timeout: this device already
            // has an ACTIVE Broker binding. Guide the owner to check the
            // existing registration instead of retrying.
            alreadyRegistered = true;
            pcNote("이미 등록된 기기입니다. 기존 등록 상태를 확인해 주세요.",
                   "This computer is already registered. Check its current state.");
          }
          throw new Error("owner_approval_refused");
        }
        let raw;
        try {
          raw = await response.text();
        } catch {
          pcStage("approve_receipt_read_failed");
          throw new Error("owner_receipt_unreadable");
        }
        if (raw.length > 8192) {
          pcStage("approve_receipt_too_large");
          throw new Error("owner_receipt_too_large");
        }
        let reply;
        try {
          reply = JSON.parse(raw);
        } catch {
          pcStage("approve_receipt_json_invalid");
          throw new Error("owner_receipt_json_invalid");
        }
        const pendingReceipt = reply?.state === "awaiting_device_confirmation" && reply.registered === false;
        const installedReceipt = reply?.state === "paired_offline" && reply.registered === true;
        if (reply?.ok !== true || (!pendingReceipt && !installedReceipt) ||
            reply.connected !== false ||
            reply.dispatch_authorized !== false) {
          pcStage("approve_receipt_contract_invalid");
          throw new Error("owner_receipt_invalid");
        }
        pcStage("approve_receipt_valid");
        // Pending is NOT registered/connected. The original server-owned GET
        // remains the only source of actual PC status.
        pcNote("PC 등록 요청을 전달했습니다. 실제 연결 상태를 확인합니다.",
               "PC registration was requested. Checking the actual status.");
        const check = document.getElementById("clawComputerDeviceStatusButton");
        if (check && !check.disabled) check.click();
        return true;
      } catch {
        pcStage("approve_failed");
        if (!alreadyRegistered) pcNote("PC 연결 요청이 완료되지 않았습니다. 자동 재시도하지 않습니다.",
               "The PC connection request did not complete. It will not retry automatically.");
        return false;
      } finally {
        pcApprovalPending = false;
      }
    }

    // The intermediate handoff page owns no approval authority. It only learns
    // that THIS tab finished the one approve attempt, so it can close itself
    // after the settlement instead of guessing from the app launch. The reply
    // carries the same opaque request ref the offer arrived with.
    function replyPcSettlement(requestRef, approved) {
      if (!pcChannel) return;
      try {
        pcChannel.postMessage({
          type: approved ? "pc_offer_approved" : "pc_offer_failed",
          request_ref: requestRef,
        });
      } catch {
        // The page closes on its own timeout; nothing else may be inferred.
      }
    }

    function onPcOfferMessage(event) {
      const data = event?.data;
      if (data?.type === "pc_offer_ready") {
        pcStage("offer_message_received");
        if (!pcIntent) pcStage("offer_intent_absent");
      }
      if (!pcIntent || pcIntent.used || pcApprovalPending ||
          !data || Object.getPrototypeOf(data) !== Object.prototype ||
          Object.keys(data).length !== 2 ||
          data.type !== "pc_offer_ready" ||
          typeof data.request_ref !== "string" || !pcOfferRef.test(data.request_ref)) return;
      const valid = isClawHome() && signedIn() &&
        Date.now() >= pcIntent.at && Date.now() - pcIntent.at <= pcIntentLifetimeMs;
      // Consume BEFORE the authenticated request: duplicates and failures
      // cannot create additional approval POSTs.
      pcIntent.used = true;
      pcIntent = null;
      if (!valid) {
        // No approval can run for this offer in this tab, so the handoff page
        // must not wait forever: it is told the attempt failed and closes.
        pcStage("offer_context_rejected");
        replyPcSettlement(data.request_ref, false);
        return;
      }
      pcStage("approve_post_dispatch");
      pcApprovalPending = true;
      void approveReadyPc(data.request_ref).then((approved) => {
        replyPcSettlement(data.request_ref, approved === true);
      }).catch(() => {
        replyPcSettlement(data.request_ref, false);
      });
    }

    function startPcConnectionFromOriginalClick() {
      if (!isClawHome() || !signedIn()) return false;
      if (document.querySelector('[data-claw-connection="pc"]')?.dataset.pcPaused === "true") {
        pcNote("\uC0AC\uC6A9\uC790\uAC00 PC \uC5F0\uACB0\uC744 \uAEBC\uB1A8\uC2B5\uB2C8\uB2E4. ON\uC744 \uB20C\uB7EC \uC7AC\uAC1C\uD558\uC138\uC694.",
               "PC use is paused. Choose ON to resume.");
        return true;
      }
      if (document.querySelector('[data-claw-connection="pc"]')?.dataset.connectionState === "on") {
        return false;
      }
      const pcPhase = document.querySelector('[data-claw-card="computer"]')?.dataset.pcPhase;
      if ((pcPhase === "none" || pcPhase === "unregistered")
          && document.querySelector('[data-claw-connection="pc"]')?.dataset.connectionState !== "on") {
        window.dispatchEvent(new CustomEvent("padiem:claw-pc-guide", { detail: { service: "pc" } }));
        return true;
      }
      if (pcApprovalPending) return true;
      if (pcIntent && !pcIntent.used &&
          Date.now() - pcIntent.at <= pcOfferRetryIntervalMs) {
        pcNote("\uC5F0\uACB0 \uC911... \uC2E4\uD589 \uD655\uC778 \uD6C4 \uC790\uB3D9\uC73C\uB85C \uC5F0\uACB0\uD569\uB2C8\uB2E4.",
               "Connecting. Once the program is running, connection proceeds automatically.");
        return true;
      }
      if (typeof window.BroadcastChannel !== "function") {
        pcNote("현재 브라우저에서 PC 연결 수신을 준비할 수 없습니다.",
               "This browser could not prepare the PC connection receiver.");
        return true;
      }
      try {
        if (!pcChannel) {
          pcChannel = new window.BroadcastChannel(pcChannelName);
          // Register the receiver BEFORE the native connector launch.
          pcChannel.onmessage = onPcOfferMessage;
          pcStage("receiver_ready");
        }
        pcIntent = { at: Date.now(), used: false };
        pcStage("click_intent_created");
        window.location.assign("padiem-connector://start");
        pcStage("native_uri_issued");
      } catch {
        pcIntent = null;
        pcNote("커넥터 실행을 요청하지 못했습니다. 설치 상태를 확인하세요.",
               "Could not start Connector. Check its installation.");
      }
      return true;
    }

    window.addEventListener("pagehide", () => {
      if (pcIntent) pcStage("pagehide_intent_cleared");
      pcIntent = null;
      if (pcChannel) pcChannel.close();
      pcChannel = null;
    });

    function openWorkspaceConnector(target) {
      if (!isClawHome()) return;
      // Use the EXACT existing authenticated owner Connectors UI flow.
      opener.click();
      if (!dialog.open && !dialog.hasAttribute("open")) return;
      const selector = target === actions.clawDriveWorkspace
        ? ".capability-card[data-connector=\"google-drive\"]"
        : "#" + target;
      const card = dialog.querySelector(selector);
      if (!card) return;
      if (!card.hasAttribute("tabindex")) card.setAttribute("tabindex", "-1");
      card.focus({ preventScroll: true });
      if (typeof card.scrollIntoView === "function") {
        card.scrollIntoView({ block: "nearest", behavior: "instant" });
      }
    }

    for (const [id, target] of Object.entries(actions)) {
      const card = document.getElementById(id);
      if (card) card.addEventListener("click", () => {
        if (id === "clawComputerWorkspace") {
          if (!isClawHome()) return;
          if (promptForPcLogin()) return;
          if (startPcConnectionFromOriginalClick()) return;
        }
        openWorkspaceConnector(target);
      });
    }

    // Empty parts of the same PC card behave like its one primary action.
    // The single ON/OFF switch stops propagation, so OFF cannot reconnect.
    document.querySelector('[data-claw-card="computer"]')?.addEventListener("click", event => {
      if (!isClawHome() || event.target.closest("button")) return;
      document.getElementById("clawComputerWorkspace")?.click();
    });

    const web = document.getElementById("clawWebWorkspace");
    web?.addEventListener("click", () => {
      if (!isClawHome()) return;
      // General Claw is already Web-first. Keep the user's current draft
      // and reuse the same shared #messageInput as Padiem Chat.
      document.getElementById("messageInput")?.focus();
    });

    const historyShortcut = document.getElementById("clawPreviousConversations");
    const historyFeedback = document.getElementById("clawPreviousConversationsFeedback");
    historyShortcut?.addEventListener("click", () => {
      if (!isClawHome()) return;
      const history = document.getElementById("historySection");
      const list = document.getElementById("historyList");
      const en = document.documentElement.lang === "en";
      if (!history || history.hidden) {
        // A signed-in owner may have a temporarily unavailable history API.
        // Never click the signed-in logout button on that error path.
        const login = document.getElementById("loginButton");
        const signedIn = document.getElementById("accountContainer")?.dataset.accountState === "signed_in" ||
          document.querySelector(".sidebar-account")?.dataset.accountState === "signed_in";
        if (!signedIn && login && !login.disabled && !login.hidden) login.click();
        if (historyFeedback) {
          historyFeedback.textContent = signedIn
            ? (en ? "Previous conversations are temporarily unavailable." : "이전 대화를 불러오지 못했습니다.")
            : (en ? "Sign in to view previous conversations." : "이전 대화를 보려면 로그인해 주세요.");
          historyFeedback.hidden = false;
        }
        return;
      }
      if (historyFeedback) {
        historyFeedback.textContent = "";
        historyFeedback.hidden = true;
      }
      const shell = document.querySelector(".app-shell");
      if (shell?.classList.contains("sidebar-collapsed")) {
        document.getElementById("sidebarRestoreButton")?.click();
      }
      if (window.matchMedia?.("(max-width: 920px)")?.matches) {
        document.getElementById("mobileMenu")?.click();
      }
      // The recent list starts folded; the shortcut opens it, which also starts its read.
      if (history.classList.contains("is-collapsed")) {
        document.getElementById("historyToggleButton")?.click();
      }
      history.setAttribute("tabindex", "-1");
      history.scrollIntoView?.({ block: "nearest" });
      history.focus?.({ preventScroll: true });
      // Existing #historyList renders Claw-labelled saved conversations and
      // opens them with the canonical openSavedConversation(id) handler.
      // Do not focus delete controls or interpret recent runs as chat history.
      if (list && list.children.length === 0 && historyFeedback) {
        historyFeedback.textContent = en ? "There are no saved conversations yet." : "저장된 이전 대화가 없습니다.";
        historyFeedback.hidden = false;
      }
    });

  // #5555: the Connectors screen and the Claw home share the same computer
  // card, so the same owner-scoped status readback serves both.
  const connectorsSurfaceOpen = () => {
    try {
      const view = document.getElementById("connectorsView");
      return Boolean(view && !view.hidden && view.getClientRects().length > 0);
    } catch (_) {
      return false;
    }
  };

  const deviceStatus = document.getElementById("clawComputerDeviceStatusButton");
  const statusText = document.getElementById("clawComputerLiveStatus");
  // #5553: this card and the composer control show the SAME computer
  // connection state. The shared state module owns the classification and
  // reads the existing device directory snapshot, so this card opens no
  // connection of its own and the two surfaces cannot disagree.
  const COMPUTER_STATE_COPY = {
    ready: ["연결됨", "Connected"],
    preparing: ["연결 준비 중", "Preparing"],
    offline: ["현재 연결 끊김", "PC offline"],
    paused: ["일시 중지", "Paused"],
    none: ["연결 안 됨", "Not connected"],
    check_failed: ["확인 실패 · 다시 시도", "Check failed · Try again"],
    checking: ["확인 중…", "Checking…"],
    guest: ["로그인하면 쓸 수 있어요", "Sign in to use"],
    login_ended: ["로그인이 끝났어요", "Your sign-in has ended"],
  };
  const LEGACY_COMPUTER_STATES = Object.freeze({
    connected: "ready", offline: "offline", disconnected: "none",
    unavailable: "check_failed", failed: "check_failed", preparing: "preparing",
    connecting: "checking",
  });
  function normalizeComputerState(state) {
    return LEGACY_COMPUTER_STATES[state] || state;
  }
  const COMPUTER_STATUS_TIMEOUT_MS = 13000;
  let pcReadTimer = null;
  let pcReadExpired = false;
  function renderComputerState(state) {
    if (!statusText || typeof state !== "string") return;
    const key = normalizeComputerState(state);
    const copy = COMPUTER_STATE_COPY[key];
    if (!copy) return;
    const en = document.documentElement.lang === "en";
    const api = window.PadiemPcConnectionDisplay;
    const display = api ? api.of(key) : null;
    statusText.textContent = display ? display.label : (en ? copy[1] : copy[0]);
    if (statusText.style) statusText.style.color = display ? display.color : "";
    statusText.hidden = false;
    const card = document.getElementById("connectorComputerCard");
    if (card) {
      card.dataset.connectorStatus = key;
      const staticLine = card.querySelector(".capability-read");
      if (staticLine) staticLine.hidden = true;
    }
  }
  function refreshComputerConnectionState() {
    // The first-screen PC chip already reads this owner-scoped pairing list.
    // Prefer its settled state over a directory read that may be unconfigured
    // on this host; never invent a second PC connection authority.
    const flow = window.PadiemPcConnectFlow;
    const pairing = typeof flow?.current === "function" ? flow.current() : null;
    if (pairing?.read === "ok" && typeof pairing.state === "string") {
      renderComputerState(pairing.state);
      return;
    }
    if ((pairing?.read === "unavailable" || pairing?.read === "not_ready")
        && pairing.endpointMissing !== true) {
      renderComputerState("check_failed");
      return;
    }
    if (pcReadExpired) { renderComputerState("check_failed"); return; }
    const shared = window.PadiemComputerConnectionState;
    if (shared && typeof shared.current === "function") {
      const detail = shared.current();
      if (detail && typeof detail.state === "string") renderComputerState(detail.state);
      return;
    }
    renderComputerState("checking");
  }
  function readComputerForCard() {
    const flow = window.PadiemPcConnectFlow;
    if (!flow || typeof flow.read !== "function") return;
    if (pcReadTimer !== null) clearTimeout(pcReadTimer);
    pcReadExpired = false;
    // Even an in-flight fetch that ignores AbortSignal cannot keep the card
    // on checking. A later verified pairing event can still recover it.
    pcReadTimer = setTimeout(() => {
      pcReadTimer = null;
      if (!connectorsSurfaceOpen()) return;
      const status = typeof flow.current === "function" ? flow.current() : null;
      if (!status || status.read === "idle") {
        pcReadExpired = true;
        refreshComputerConnectionState();
      }
    }, COMPUTER_STATUS_TIMEOUT_MS);
    void Promise.resolve().then(() => flow.read()).then(() => {
      const status = typeof flow.current === "function" ? flow.current() : null;
      if (status && status.read !== "idle" && pcReadTimer !== null) {
        clearTimeout(pcReadTimer);
        pcReadTimer = null;
      }
      refreshComputerConnectionState();
    }).catch(() => {
      if (pcReadTimer !== null) clearTimeout(pcReadTimer);
      pcReadTimer = null;
      pcReadExpired = true;
      refreshComputerConnectionState();
    });
  }
  // The Connectors PC status follows the SAME pairings event as the first
  // screen; a late directory response cannot overwrite a verified pairing.
  // The pairing list is redrawn only by its own loader. After a read that did
  // not settle (a failure, or a read the page stopped itself), the next
  // settled snapshot must reach that list too: ask the card's own reload once
  // per distinct snapshot, never on the ordinary first answer.
  let pcListNeedsSync = false;
  let pcListSyncedSignature = "";
  window.addEventListener("padiem:pc-pairing-state", (event) => {
    const detail = event && event.detail;
    if (!detail || detail.read !== "ok") {
      pcListNeedsSync = true;
      pcListSyncedSignature = "";
    } else if (pcListNeedsSync) {
      const section = document.getElementById("pcPairingSection");
      const links = Array.isArray(detail.links) ? detail.links : [];
      const shown = links.filter((link) => link && link.state !== "revoked" && link.state !== "replaced").length;
      const rows = section ? section.querySelectorAll(".pc-pairing-link").length : shown;
      const line = section ? section.querySelector(".pc-pairing-status") : null;
      const failed = Boolean(line && line.dataset && line.dataset.state === "error");
      const signature = JSON.stringify([
        shown,
        links.map((link) => [link && link.link_id, link && link.state, link && link.connection_state]),
        Array.isArray(detail.codes) ? detail.codes : [],
      ]);
      if ((rows !== shown || failed) && signature !== pcListSyncedSignature) {
        pcListSyncedSignature = signature;
        if (typeof window.padiemPcPairing?.reload === "function") window.padiemPcPairing.reload();
      } else if (rows === shown && !failed) {
        pcListNeedsSync = false;
      }
    }
    pcReadExpired = false;
    if (pcReadTimer !== null) { clearTimeout(pcReadTimer); pcReadTimer = null; }
    refreshComputerConnectionState();
  });
  // The card follows the shared state, and asking for a re-read only
  // triggers the EXISTING directory control.
  window.addEventListener("padiem:computer-connection", (event) => {
    // PadiemComputerConnectionState.current() publishes this very event.
    // Never call it from its own listener: use the received detail and the
    // already-read pairing snapshot instead, without another publish cycle.
    const pairing = window.PadiemPcConnectFlow?.current?.();
    if (pairing?.read === "ok" && typeof pairing.state === "string") {
      renderComputerState(pairing.state);
    } else if ((pairing?.read === "unavailable" || pairing?.read === "not_ready")
               && pairing.endpointMissing !== true) {
      renderComputerState("check_failed");
    } else if (pcReadExpired) {
      renderComputerState("check_failed");
    } else {
      const detail = event?.detail;
      renderComputerState(detail && typeof detail.state === "string" ? detail.state : "checking");
    }
  });
  deviceStatus?.addEventListener("click", () => {
    if (!connectorsSurfaceOpen() && !isClawHome()) return;
    const shared = window.PadiemComputerConnectionState;
    if (shared && typeof shared.requestRead === "function") shared.requestRead();
    readComputerForCard();
    refreshComputerConnectionState();
  });
  // The Connectors screen shows the live state without a click. The re-read is
  // the existing directory control's own read, so no new endpoint and no second
  // reader appear.
  const connectorsShell = document.querySelector(".app-shell");
  if (connectorsShell) {
    new MutationObserver(() => {
      if (!connectorsSurfaceOpen()) return;
      const shared = window.PadiemComputerConnectionState;
      if (shared && typeof shared.requestRead === "function") shared.requestRead();
      refreshComputerConnectionState();
      readComputerForCard();
    }).observe(connectorsShell, { attributes: true, attributeFilter: ["data-state"] });
  }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", install, { once: true });
  } else {
    install();
  }
})();
