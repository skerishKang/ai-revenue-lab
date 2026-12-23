// #10306: open one pending PC-work approval from its public entry address,
// the Chat notice and the external-work history rows.
(function (root) {
  "use strict";
  const APPROVAL_ID = /^mcpa_[0-9a-f]{32}$/;
  const ENTRY_PARAM = "approval_id";
  let pendingApprovalId = "";

  function readApprovalId() {
    const parts = String((root.location && root.location.search) || "").replace(/^\?/, "").split("&");
    const part = parts.find((item) => item.startsWith(ENTRY_PARAM + "=")) || "";
    const value = part.slice(ENTRY_PARAM.length + 1);
    return APPROVAL_ID.test(value) ? value : "";
  }
  // The entry address always sends the browser back with this mark, so a screen
  // that carries it has already been through /approval/ and never goes again.
  function cameFromEntry() {
    return String((root.location && root.location.search) || "").replace(/^\?/, "").split("&").includes("approval_entry=1");
  }
  function stripApprovalParam() {
    if (!root.history || typeof root.history.replaceState !== "function") return;
    const search = String((root.location && root.location.search) || "");
    const parts = search.replace(/^\?/, "").split("&").filter(Boolean)
      .filter((part) => !part.startsWith(ENTRY_PARAM + "=") && part !== "approval_entry=1");
    linkReplace(root.location.pathname + (parts.length ? "?" + parts.join("&") : "") + (root.location.hash || ""));
  }
  function linkReplace(url) {
    if (typeof root.history?.replaceState === "function") root.history.replaceState(null, "", url);
  }
  function openApproval(approvalId) {
    const id = typeof approvalId === "string" && APPROVAL_ID.test(approvalId) ? approvalId : "";
    const view = root.document.getElementById("advancedSettingsView");
    const trigger = root.document.getElementById("settingsAdvancedOpen");
    if (view && view.hidden && trigger) trigger.click();
    else if (view && view.hidden) {
      root.dispatchEvent(new CustomEvent("padiem:advanced-settings-open"));
    }
    const aiMenu = root.document.querySelector('.advanced-menu-link[data-advanced-menu="ai"]');
    if (aiMenu) aiMenu.click();
    root.dispatchEvent(new CustomEvent("padiem:mcp-approval-focus", { detail: { approval_id: id } }));
  }
  function consumeEntry() {
    if (!pendingApprovalId) return;
    const id = pendingApprovalId;
    pendingApprovalId = "";
    openApproval(id);
    stripApprovalParam();
  }
  function showEntryStatus(key) {
    const status = root.document.getElementById("mcpApprovalEntryStatus");
    if (!status) return;
    status.textContent = root.__padiemLocale?.text?.(key) || "";
    status.hidden = false;
  }
  function hideEntryStatus() {
    const status = root.document.getElementById("mcpApprovalEntryStatus");
    if (status) status.hidden = true;
  }
  // The last status answer already held by the shared read; never a new request.
  async function confirmedGuest() {
    const answer = await root.PadiemAuthStatusRead?.read?.({ last: true });
    const data = answer && answer.ok === true ? answer.data : null;
    return Boolean(data && data.ready === true && data.authenticated !== true
      && data.session_state === "guest");
  }
  let authTurn = 0;
  async function onAuthState(event) {
    const turn = ++authTurn;
    const detail = event && event.detail ? event.detail : {};
    if (detail.authenticated === true) {
      if (pendingApprovalId) hideEntryStatus();
      consumeEntry();
      return;
    }
    if (!pendingApprovalId) return;
    const guest = await confirmedGuest();
    if (turn !== authTurn || !pendingApprovalId) return;
    if (!guest) {
      showEntryStatus("mcp-approval-login-unconfirmed");
      return;
    }
    const path = String((root.location && root.location.pathname) || "/");
    if (path !== "/" && path !== "/index.html") return;
    if (cameFromEntry()) {
      showEntryStatus("mcp-approval-login-needed");
      return;
    }
    const id = pendingApprovalId;
    pendingApprovalId = "";
    if (typeof root.location.replace === "function") root.location.replace("/approval/" + id);
  }
  let pendingCount = 0;
  let firstApprovalId = "";
  function placeNotice() {
    const notice = root.document.getElementById("mcpApprovalNotice");
    if (!notice || notice.hidden) return;
    const feedback = root.document.getElementById("feedbackNotice");
    const compact = Number(root.innerWidth) > 0 && Number(root.innerWidth) <= 920;
    const baseTop = compact ? 52 : 64;
    let top = baseTop;
    if (feedback && !feedback.hidden && typeof feedback.getBoundingClientRect === "function") {
      const box = feedback.getBoundingClientRect();
      if (box && box.height > 0) top = Math.max(baseTop, Math.round(box.bottom + 8));
    }
    notice.style.top = top + "px";
  }
  function setPending(count, approvalId) {
    pendingCount = Number.isInteger(count) && count > 0 ? count : 0;
    firstApprovalId = typeof approvalId === "string" && APPROVAL_ID.test(approvalId) ? approvalId : "";
    const notice = root.document.getElementById("mcpApprovalNotice");
    const open = root.document.getElementById("mcpApprovalNoticeOpen");
    if (!notice) return;
    if (open) open.textContent = pendingCount > 0
      ? (root.__padiemLocale?.text?.("mcp-approval-notice", { count: pendingCount }) || "")
      : "";
    notice.hidden = pendingCount < 1;
    placeNotice();
  }
  function wireNotice() {
    const open = root.document.getElementById("mcpApprovalNoticeOpen");
    if (open) open.addEventListener("click", () => openApproval(firstApprovalId));
    root.addEventListener("padiem:mcp-approvals-changed", (event) => {
      const detail = event && event.detail ? event.detail : {};
      setPending(detail.count, detail.approval_id);
    });
    root.addEventListener("padiem:localechange", () => setPending(pendingCount, firstApprovalId));
    root.addEventListener("resize", placeNotice);
  }
  function boot() {
    pendingApprovalId = readApprovalId();
    wireNotice();
    if (pendingApprovalId) {
      root.addEventListener("padiem:auth-state", onAuthState);
      const session = root.PadiemAuthSession && typeof root.PadiemAuthSession.get === "function"
        ? root.PadiemAuthSession.get() : null;
      // The first answer can arrive before this script listens.
      if (session) void onAuthState({ detail: { authenticated: session.authenticated === true } });
    }
  }
  root.PadiemMcpApprovalEntry = { open: openApproval, openFor: openApproval, setPending };
  if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", boot, { once: true });
  else boot();
})(typeof window !== "undefined" ? window : this);
