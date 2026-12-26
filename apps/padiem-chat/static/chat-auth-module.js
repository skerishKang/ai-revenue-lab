// #7216 R5 - auth section (moved out of the app.js closure).
// No behavior, copy, DOM id or event name change. Shared state and DOM refs are
// read/written only through the deps getters/setters. app.js keeps the same-named
// one-line forwarders.
(() => {
  "use strict";
  // #9482: the three account entries stay visible in a persona-key session but
  // must not open a dialog or send a request. Both the boolean gate here and
  // the server refusal read the same session fact.
  const ACCOUNT_ACTION_BUTTON_IDS = ["passwordChangeOpen", "accountDeleteOpen", "accountSharedDeleteOpen"];
  function setAccountActionsDisabled(disabled) {
    for (const id of ACCOUNT_ACTION_BUTTON_IDS) {
      const button = document.getElementById(id);
      if (!button) continue;
      button.disabled = disabled;
      button.setAttribute("aria-disabled", disabled ? "true" : "false");
    }
  }

  window.PadiemChatAuthModule = {
    create(deps) {
      const SESSION_PRESENTATION = {
        "pending": { "accountHidden": true, "loginHidden": true, "loginDisabled": true, "accountNameHidden": true },
        "signed_in": { "accountHidden": false, "loginHidden": true, "loginDisabled": false, "accountNameHidden": false },
        "guest": { "accountHidden": false, "loginHidden": false, "loginDisabled": false, "accountNameHidden": false },
        "expired": { "accountHidden": false, "loginHidden": false, "loginDisabled": false, "accountNameHidden": false },
        "unavailable": { "accountHidden": true, "loginHidden": true, "loginDisabled": true, "accountNameHidden": true },
        "unreachable": { "accountHidden": false, "loginHidden": false, "loginDisabled": false, "accountNameHidden": true }
      };
  function closeProfilePanel(restoreFocus = false) {
    deps.profilePanel.hidden = true;
    deps.profileToggle.setAttribute("aria-expanded", "false");
    if (restoreFocus && !deps.accountContainer?.hidden) deps.profileToggle.focus();
  }
  function accountInitial(name) {
    const text = String(name || "").trim();
    if (!text) return "";
    const first = Array.from(text)[0] || "";
    return first.toLocaleUpperCase();
  }
  function resolveSessionPresentation(sessionState) {
    return SESSION_PRESENTATION[sessionState] || SESSION_PRESENTATION.unreachable;
  }
  function setLoginButtonCopy(text, title) {
    // #7164: identical writes are skipped. Writing textContent replaces the
    // child node even when the value is the same, and the login button's
    // DOM watcher (product-capabilities.js) treats every rewrite
    // as a signal and re-fetch.
    if (deps.loginButton.textContent !== text) deps.loginButton.textContent = text;
    if (deps.loginButton.getAttribute("title") !== title) deps.loginButton.setAttribute("title", title);
  }
  function renderAccountGrade() {
    const gradeEl = document.getElementById("settingsAccountGrade");
    const gradeNameEl = document.getElementById("settingsAccountGradeName");
    if (!gradeEl || !gradeNameEl) return;
    const authenticated = deps.authState && deps.authState.authenticated === true;
    const gradeNames = { free: "Padiem Free", plus: "Padiem Plus", pro: "Padiem Pro", max: "Padiem Max", admin: "관리자" };
    const grade = authenticated && typeof deps.authState.member_grade === "string"
      ? deps.authState.member_grade.trim().toLowerCase() : "";
    const english = document.documentElement.lang === "en";
    const administrator = window.PadiemTierSelection?.isAdministrator?.() === true;
    // #9601: an administrator is named by role only, so the line's noun
    // follows the value (역할: 관리자), never the member-grade wording.
    const prefix = gradeEl.firstChild;
    if (prefix && prefix.nodeType === 3) {
      prefix.textContent = administrator
        ? (english ? "Role: " : "역할: ")
        : (english ? "My grade: " : "내 등급: ");
    }
    gradeNameEl.textContent = administrator
      ? (english ? "Admin" : "관리자")
      : (gradeNames[grade] || "");
    gradeEl.hidden = !gradeNameEl.textContent;
  }
  if (typeof window.addEventListener === "function") {
    window.addEventListener("padiem:admin-presence", renderAccountGrade);
  }

  function applyAuthState(data) {
    deps.authViewEpoch += 1;
    deps.authState = data && typeof data === "object" ? data : { ready: false, authenticated: false, user: null, history_ready: false, project_files_ready: false };
    const ready = deps.authState.ready === true;
    const authenticated = ready && deps.authState.authenticated === true;
    if (authenticated && deps.pendingNotificationRunId) {
      const notificationRunId = deps.pendingNotificationRunId;
      deps.pendingNotificationRunId = "";
      const remaining = String((window.location && window.location.search) || "")
        .replace(/^\?/, "").split("&").filter(Boolean)
        .filter((part) => part !== "notify=run" && !part.startsWith("run_id="));
      window.history.replaceState(
        null, "",
        window.location.pathname + (remaining.length ? `?${remaining.join("&")}` : "") + (window.location.hash || ""),
      );
      deps.openClawRunTarget(notificationRunId);
    }
    if (authenticated && deps.pendingNotificationConversationId) {
      const notificationConversationId = deps.pendingNotificationConversationId;
      deps.pendingNotificationConversationId = "";
      const remaining = String((window.location && window.location.search) || "")
        .replace(/^\?/, "").split("&").filter(Boolean)
        .filter((part) => part !== "notify=conversation" && !part.startsWith("conversation_id="));
      window.history.replaceState(
        null, "",
        window.location.pathname + (remaining.length ? `?${remaining.join("&")}` : "") + (window.location.hash || ""),
      );
      deps.openSavedConversation(notificationConversationId);
    }
    window.PadiemAuthSession.update(deps.authState, deps.authViewEpoch);
    // #5434: the password change is offered only for an account that owns a
    // password credential. The server owns that fact.
    // #5560: the Account section itself carries the sign-out entry for every
    // signed-in account; only the password change is method-specific.
    if (deps.accountSettingsSection) {
      deps.accountSettingsSection.hidden = !authenticated;
    }
    // #7476 본문 2: the basic settings dialog shows the signed-in account email
    // in full. The value is the session projection the client already owns
    // (authState.user.email, the same one the delete confirm uses); no request
    // is made here and no new API is introduced.
    if (deps.settingsAccountEmail) {
      const accountEmail = authenticated && deps.authState.user && typeof deps.authState.user.email === "string"
        ? deps.authState.user.email.trim()
        : "";
      deps.settingsAccountEmail.textContent = accountEmail;
      deps.settingsAccountEmail.hidden = !accountEmail;
    }
    // #9569: 프로필·설정에 내 등급을 보인다. 등급은 입력창에서 바꾸지 않으며
    // 서버가 확인한 member_grade만 표시한다(선택 등급이 아님). 관리자 역할이
    // 서버로 증명되면 등급 대신 역할만 보인다(#9601).
    renderAccountGrade();
    // The advanced settings page carries the same account entries; its data
    // export section stays outside this gate so guests can export too.
    if (deps.advancedAccountSection) {
      deps.advancedAccountSection.hidden = !authenticated;
    }
    // #9482: a persona-key session (an AI honorary member) is signed in, but the
    // server refuses the password change and both deletion routes. The entries
    // stay on the account tab, disabled, with one quiet line under them. This is
    // presentation, never authority (the routes answer 403
    // persona_key_session_forbidden).
    const keySession = authenticated && deps.authState.persona_key_session === true;
    if (deps.accountPasswordActions) {
      deps.accountPasswordActions.hidden = !(authenticated
        && (keySession || deps.authState.account_method === "password"));
    }
    // The deletion entry follows the account section itself (every signed-in
    // account); the confirm block always resets when the auth state moves.
    if (deps.accountDeleteActions) {
      deps.accountDeleteActions.hidden = !authenticated;
    }
    setAccountActionsDisabled(keySession);
    const accountPersonaKeyNotice = document.getElementById("accountPersonaKeyNotice");
    if (accountPersonaKeyNotice) accountPersonaKeyNotice.hidden = !keySession;
    if (deps.accountDeleteConfirm) {
      deps.accountDeleteConfirm.hidden = true;
      deps.resetAccountDeleteConfirm();
    }
    if (deps.accountSharedDeleteConfirm) deps.accountSharedDeleteConfirm.hidden = true;
    if (!authenticated) {
      // Auth loss hides the standalone Connectors/Automation pages the same
      // way the Claw automation panel never outlives its session. The moved
      // nodes stay mounted; reopening after sign-in reloads fresh state.
      const connectorsView = document.getElementById("connectorsView");
      if (connectorsView) connectorsView.hidden = true;
      if (deps.advancedSettingsView) deps.advancedSettingsView.hidden = true;
      const automationView = document.getElementById("automationView");
      if (automationView) automationView.hidden = true;
      if (deps.shell && (deps.shell.dataset.state === "connectors"
        || deps.shell.dataset.state === "automation"
        || deps.shell.dataset.state === "settings")) {
        deps.shell.dataset.state = "home";
        deps.setNavActive();
      }
    }
    // #5479: "unreachable" (the status request produced no answer) is a
    // different session state from "unavailable" (the server answered that the
    // session store is not ready). Only the latter is the server's own word.
    const sessionState = !ready
      ? (deps.authState.status_reachable === false ? "unreachable" : "unavailable")
      : authenticated
        ? "signed_in"
        : deps.authState.session_state === "expired"
          ? "expired"
          : "guest";
    const presentation = deps.resolveSessionPresentation(sessionState);
    // Owner decision 2026-11-05: invite a guest to sign in with one quiet line
    // on the first screen. The flag keeps this off the network-free CI mock.
    const guestLoginHint = document.getElementById("guestLoginHint");
    if (guestLoginHint) {
      guestLoginHint.hidden = !(sessionState === "guest" && deps.authState.model_requires_session === true);
    }
    // #10292: there is nothing to empty or restore before sign-in, so the
    // guest's history heading carries no trash entry. A signed-in member keeps
    // the same toggle as before.
    const historyTrashToggle = document.getElementById("historyTrashToggleButton");
    if (historyTrashToggle) historyTrashToggle.hidden = sessionState !== "signed_in";

    if (deps.accountContainer) {
      deps.accountContainer.dataset.accountState = sessionState;
      deps.accountContainer.hidden = presentation.accountHidden;
    }
    deps.closeProfilePanel();
    if (deps.accountAvatar) {
      const displayName = sessionState === "signed_in" && typeof deps.authState.user?.name === "string"
        ? deps.authState.user.name.trim() : "";
      const firstCharacter = displayName ? Array.from(displayName)[0] : "";
      deps.accountAvatar.textContent = sessionState === "signed_in"
        ? (firstCharacter ? firstCharacter.toLocaleUpperCase() : "●")
        : sessionState === "expired" ? "!" : "●";
    }
    // #5560: the sign-out entry moved into Settings > Account, so the sidebar
    // keeps only the profile (name and avatar) as the one-step Settings entry.
    // The button element and its text stay: the auth projection and the
    // capability projection reads them as the session signal.
    deps.loginButton.hidden = presentation.loginHidden;
    const pendingLogin = document.getElementById("loginPending");
    if (pendingLogin) { pendingLogin.hidden = true; pendingLogin.style.display = "none"; }
    deps.loginButton.disabled = presentation.loginDisabled;
    deps.syncAuthDialogMethods();
    deps.loginButton.setAttribute("aria-disabled", presentation.loginDisabled ? "true" : "false");

    if (sessionState === "unavailable" || sessionState === "unreachable") {
      deps.setLoginButtonCopy(deps.uiT("login"), deps.uiT(sessionState === "unreachable" ? "login-unreachable-title" : "login-unavailable-title"));
      deps.accountName.hidden = presentation.accountNameHidden;
      deps.accountName.textContent = "";
      return;
    }

    if (sessionState === "signed_in") {
      deps.setLoginButtonCopy(deps.uiT("logout"), deps.uiT("logout-title"));
      const name = deps.authState.user && typeof deps.authState.user.name === "string" ? deps.authState.user.name.trim() : "";
      deps.accountName.textContent = name || deps.uiT("signed-in");
      deps.accountName.hidden = false;
      deps.historySection.hidden = false;
      if (deps.projectsBadge) deps.projectsBadge.textContent = deps.uiT("checking");
      return;
    }

    if (sessionState === "expired") {
      deps.setLoginButtonCopy(deps.uiT("sign-in-again"), deps.uiT("expired-title"));
      deps.accountName.textContent = deps.uiT("session-expired");
      deps.accountName.hidden = false;
      return;
    }

    deps.setLoginButtonCopy(deps.uiT("login"), deps.uiT("login-title"));
    deps.accountName.textContent = deps.uiT("guest");
    deps.accountName.hidden = false;
    // #7365: a guest sees the same 내 자료 group, honestly empty — the
    // section heading and the empty-state notes render without a fetch.
    deps.historyList.replaceChildren();
    deps.historySection.hidden = false;
    deps.historyEmpty.hidden = false;
    if (deps.historyActionStatus) {
      deps.historyActionStatus.hidden = true;
      deps.historyActionStatus.textContent = "";
    }
  }
  function authMethodEnabled(name) {
    return Boolean(deps.authState && deps.authState.methods && deps.authState.methods[name] === true);
  }
  // ``recheck`` is a background look at a session this screen already shows (the member
  // came back to the tab, or the renewal timer ran). When such a look gets no usable
  // answer, nothing is known to have changed: the open conversation, the draft and the
  // attachments stay. A real answer, 401 included, is always applied.
  async function loadAuthStatus(options) {
    // #6114: a Python Worker restart can eat the first status read (1101/1102).
    // A request that produced NO answer is never a signed-out answer: ask once
    // more before the browser presents unreachable. A definitive guest answer
    // (a 200 that says ready and not authenticated) is never re-asked.
    // #9565 3단계: that one more ask now rides inside the shared boot flight
    // (PadiemAuthStatusRead.readBoot in auth-session.js), together with the
    // #8699 not-ready retry: a first answer that is not ready is not a
    // sign-out (the session check can be served by a Worker whose identity
    // cache is still cold), so the flight asks once more before projecting
    // any session shape. Nothing is applied while the retry is in flight:
    // the neutral "pending" presentation stays on screen, and the flight's
    // final answer, ready or not, is what gets presented below.
    let data = null;
    let rejected = false;
    try {
      data = await fetchAuthStatusOnce({ fresh: true, boot: true });
      // The server reports a display-only hint; cookies remain HttpOnly.
      if (data.shared_login_enabled === true && data.ready === true && !data.authenticated &&
          (data.session_state === "guest" || data.session_state === "expired") && data.shared_session_present === true) {
        // #6679: a stale shared-session cookie makes the refresh endpooint
        // answer 503/401 while /api/auth/status still answers definitively.
        // A refresh failure is not "unreachable": the status above is a real
        // server answer naming this browser a guest, and the login entry
        // must act on it instead of hiding behind a failed renewal. The
        // server clears a rejected shared cookie itself (401 path), so the
        // next status read converges on a plain guest.
        try {
          const renewed = await fetch("/auth/shared/refresh", { method: "POST", headers: { "Accept": "application/json" }, cache: "no-store" });
          if (renewed.ok) {
            data = await fetchAuthStatusOnce({ fresh: true });
          }
        } catch (_) { /* keep the definitive guest status; never mask it as unreachable */ }
      }
    } catch (error) {
      data = null;
      rejected = error?.status === 401;
    }
    if (options?.recheck === true && deps.authState.authenticated === true && !rejected
        && (data?.ready !== true || data.session_state === "unavailable")) return;
    try {
      if (!data) throw new Error("auth status unavailable");
      deps.applyAuthState(data);
      globalThis.PadiemMcpApprovalEntry?.applyStatus?.(data);
      scheduleSharedRefresh();
      const sidebarReads = [];
      if (deps.authState.authenticated) {
        // #9612 + #9565 3단계: sidebar-sections.js applies the remembered
        // fold when its script runs, after app.js. The early auth answer can
        // arrive before that, and a folded list must ask for nothing: wait
        // until parsing is done (every sync script has run) before the
        // sidebar reads check the fold. The account presentation above is
        // already applied, so this only defers the two list reads.
        if (typeof document !== "undefined" && document.readyState === "loading") {
          await new Promise((resolve) => document.addEventListener("DOMContentLoaded", resolve, { once: true }));
        }
        sidebarReads.push(deps.loadProjects());
        // #9797: a re-check of the same session must not ask for the first
        // history page again once it is loaded; the expand announcement and
        // post-action refreshes still load it when needed.
        if (typeof deps.historyListLoaded !== "function" || !deps.historyListLoaded()) {
          sidebarReads.push(deps.loadRecentConversations());
        }
      }
      deps.syncApprovedMemoryVisibility();
      deps.syncClawRunHistoryVisibility();
      await Promise.allSettled(sidebarReads);
    } catch (_) {
      // #5479: a status request that never produced an answer is "unreachable",
      // not "signed out". The Chat Worker can fail every route, /api/auth/status
      // included, when the runtime loses the GIL while it starts a Python
      // instance (NoGilError, cloudflare/workerd#6624). The sign-in entry point
      // stays visible and the login button retries the status.
      deps.applyAuthState({ ready: false, authenticated: false, user: null, history_ready: false, project_files_ready: false, status_reachable: false });
    }
  }
  function requireSessionForModelUse() {
    if (deps.authState.authenticated === true) return true;
    if (deps.authState.model_requires_session !== true) return true;
    deps.setNote(deps.uiT("model-requires-login"), "error");
    if (deps.loginButton && !deps.loginButton.hidden && !deps.loginButton.disabled) deps.loginButton.click();
    else deps.openAuthDialog();
    return false;
  }
  // #7554: a sign-out whose server-side session could not be ended answers
  // 503 session_revocation_failed. The cookies are already gone; the member is
  // told so and can sign in and sign out again.
  async function logoutRevocationFailureMessage(response) {
    if (!response || response.status !== 503) return "";
    try {
      const body = await response.clone().json();
      const error = body && body.error;
      if (error && error.code === "session_revocation_failed" && typeof error.message === "string") return error.message;
    } catch (_) {}
    return "";
  }
  // A connected AI keeps working after a web sign-out. Asked while the member is
  // still signed in; no answer in time means no notice, never a blocked sign-out.
  async function connectedAiNotice() {
    try {
      const response = await fetch("/api/account/mcp/tokens", { headers: { "Accept": "application/json" }, cache: "no-store", signal: AbortSignal.timeout(3000) }); // tier-limit-keep: 4 물리 보호 - 안내를 기다리느라 로그아웃이 늦어지지 않게
      const body = response.ok ? await response.json() : null;
      return body && body.works_after_logout === true ? deps.uiT("logout-connected-ai") : "";
    } catch (_) {
      return "";
    }
  }
  async function signOutCurrentAccount() {
    let revocationNote = "";
    const connectedNote = await connectedAiNotice();
    // #9565 PR1: 로그아웃 쓰기의 순간에 상태 공유 캐시를 버린다. 로그아웃 직후
    // 1초 안의 읽기라도 로그아웃 상태를 새로 읽어야 한다.
    window.PadiemAuthStatusRead?.invalidate();
    try {
      if (deps.authState.shared_login_enabled === true && deps.authState.shared_session_present === true) {
        const sharedLogout = await fetch("/auth/shared/logout", { method: "POST", headers: { "Accept": "application/json" }, cache: "no-store" });
        revocationNote = await logoutRevocationFailureMessage(sharedLogout);
        if (!sharedLogout.ok && !revocationNote) throw new Error("shared logout unavailable");
      }
      const localLogout = await fetch("/api/auth/logout", { method: "POST", headers: { "Accept": "application/json" } });
      revocationNote = revocationNote || await logoutRevocationFailureMessage(localLogout);
    } finally {
      // #5034: drop this device's Web Push subscription on sign-out so a
      // signed-out browser stops receiving this account's task notifications.
      // Never blocks the sign-out itself.
      if (window.PadiemPush && typeof window.PadiemPush.clearOnSignOut === "function") {
        await window.PadiemPush.clearOnSignOut();
      }
      deps.resetConversationView(false);
      deps.clearProjectsUI();
      await deps.loadAuthStatus();
      if (revocationNote) deps.setNote(revocationNote, "error");
      else if (connectedNote && deps.authState.authenticated !== true) deps.setNote(connectedNote);
    }
  }
  function invalidateClawApprovalSession() {
    deps.clawApprovalEpoch += 1;
    // Release the shared single-flight flag so the next session can decide at
    // all. The stale promise's own finally is epoch-guarded, so it can never
    // release a newer session's busy state instead.
    deps.clawApprovalInFlight = false;
  }
  function noteClawApprovalSession(authenticated) {
    const token = authenticated
      ? "in:" + (typeof deps.authState.user?.name === "string" ? deps.authState.user.name.trim() : "")
      : "out";
    if (token !== deps.clawApprovalSessionToken) {
      deps.clawApprovalSessionToken = token;
      deps.invalidateClawApprovalSession();
    }
  }
  function reviewedGoogleAuthorizationUrl(value) {
    if (typeof value !== "string" || !value) return null;
    let url;
    try {
      url = new URL(value);
    } catch (_) {
      return null;
    }
    if (url.protocol !== "https:" || url.hostname !== "accounts.google.com") return null;
    if (url.pathname !== "/o/oauth2/v2/auth" || url.username || url.password || url.hash) return null;
    return url.toString();
  }

  // R5 A7 후속: app.js에 남았던 4함수를 auth 모듈로 합쳤다(본문 불변).
  // deps.authState·deps.loadAuthStatus는 기존 deps getter를 통해 읽는다.
  let sharedRefreshTimer = null;

  function loveTreeHandoffFromLocation() {
    try {
      const raw = window.location.search || "";
      const match = /[?&]handoff=([A-Za-z0-9_.-]{1,1024})(?:&|$)/.exec(raw);
      return match ? match[1] : "";
    } catch (_) {
      return "";
    }
  }


  async function fetchAuthStatusOnce(options) {
    // #9565 PR1: 상태 읽기는 PadiemAuthStatusRead 하나로 모은다(중복 요청 제거).
    // loadAuthStatus의 본 읽기는 fresh로 네트워크에 물어 캐시를 새로 채운다.
    // #9565 3단계: boot 옵션은 부팅 비행(readBoot)으로 읽는다. 비행이 답 없음·
    // 비정상 응답·not ready에서 기존 규칙대로 한 번 재시도한 답을 돌려주므로
    // 여기서는 다시 묻지 않는다. 비행이 없는 환경에서는 원래 재시도 루프로 돌아간다.
    const read = window.PadiemAuthStatusRead;
    if (options && options.boot && read && read.readBoot) {
      const answer = await read.readBoot({ fresh: true });
      if (!answer.ok || !answer.data) throw Object.assign(new Error("auth status unavailable"), { status: answer.status });
      return answer.data;
    }
    if (options && options.boot) {
      for (let attempt = 0; attempt < 2; attempt += 1) {
        try {
          const data = await fetchAuthStatusOnce({ fresh: true });
          if (data.ready === true || attempt === 1) return data;
        } catch (error) {
          if (attempt === 1) throw error;
        }
      }
      throw new Error("auth status unavailable");
    }
    const answer = read
      ? await read.read(options)
      : await (async () => {
          const response = await fetch("/api/auth/status", { headers: { "Accept": "application/json" }, cache: "no-store" });
          const data = await response.json().catch(() => null);
          return { ok: response.ok, status: response.status, data };
        })();
    if (!answer.ok || !answer.data) throw Object.assign(new Error("auth status unavailable"), { status: answer.status });
    return answer.data;
  }

  function scheduleSharedRefresh() {
    if (sharedRefreshTimer) clearTimeout(sharedRefreshTimer);
    if (deps.authState.shared_login_enabled !== true || deps.authState.shared_session_present !== true) return;
    sharedRefreshTimer = setTimeout(async () => {
      try {
        const response = await fetch("/auth/shared/refresh", { method: "POST", headers: { "Accept": "application/json" }, cache: "no-store" });
        if (response.ok) await deps.loadAuthStatus({ recheck: true });
      } catch (_) { /* The next status read retries without treating failure as sign-out. */ }
    }, 14 * 60 * 1000);
  }

      function wireSessionRefresh() {
        // Background tabs may have their timers suspended beyond access expiry.
        document.addEventListener("visibilitychange", () => {
          if (document.visibilityState === "visible" && deps.authState.shared_login_enabled === true) void deps.loadAuthStatus({ recheck: true });
        });
      }

      function wireLoginButton() {
        deps.loginButton.addEventListener("click", async () => {
          if (!deps.authState.ready) {
            // #5479: the session state is unknown, so the button retries it instead of
            // doing nothing. A dead entry point is what locked people out when the
            // Chat Worker failed to answer /api/auth/status.
            await deps.loadAuthStatus();
            if (!deps.authState.ready) {
              deps.setNote(deps.uiT(deps.authState.status_reachable === false ? "login-unreachable-title" : "login-unavailable-title"), "error");
              return;
            }
            // The member pressed 로그인. If the retried read says this browser is still
            // signed in, that press is answered; it is never a request to sign out.
            if (deps.authState.authenticated) return;
          }
          if (!deps.authState.authenticated) {
            deps.openAuthDialog();
            return;
          }
          await deps.signOutCurrentAccount();
        });
      }

      // A PC screen was refused for the web session and offers one sign-in button.
      // The page may still believe it is signed in, so the session is read first;
      // the dialog opens unless that read shows the PC list answers again.
      async function signInAgain() {
        await deps.loadAuthStatus({ recheck: true });
        // An unread session is not an ended one: the login button's own retry and
        // note answer it (that branch never signs out).
        if (!deps.authState.ready) { deps.loginButton.click(); return; }
        if (deps.authState.authenticated) {
          const answer = await window.PadiemPcConnectFlow?.refresh?.();
          if (answer && answer.status !== 401) return;
        }
        deps.openAuthDialog();
      }

      function wireLogoutButton() {
        document.addEventListener("padiem:login-again", () => { void signInAgain(); });
        if (!deps.settingsLogoutButton) return;
        deps.settingsLogoutButton.addEventListener("click", async () => {
          if (!deps.authState.ready || !deps.authState.authenticated) return;
          deps.settingsLogoutButton.disabled = true;
          deps.settingsLogoutButton.setAttribute("aria-disabled", "true");
          deps.settingsLogoutButton.setAttribute("aria-busy", "true");
          try {
            deps.closeSettings();
            await deps.signOutCurrentAccount();
          } finally {
            deps.settingsLogoutButton.disabled = false;
            deps.settingsLogoutButton.setAttribute("aria-disabled", "false");
            deps.settingsLogoutButton.removeAttribute("aria-busy");
          }
        });
      }

      return {
        loveTreeHandoffFromLocation,
        fetchAuthStatusOnce,
        scheduleSharedRefresh,
        closeProfilePanel,
        accountInitial,
        resolveSessionPresentation,
        setLoginButtonCopy,
        applyAuthState,
        authMethodEnabled,
        loadAuthStatus,
        requireSessionForModelUse,
        signOutCurrentAccount,
        invalidateClawApprovalSession,
        noteClawApprovalSession,
        reviewedGoogleAuthorizationUrl,
        wireSessionRefresh,
        wireLoginButton,
        wireLogoutButton,
      };
    },
  };
})();
