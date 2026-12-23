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
  function hasEntryFallback() {
    return String((root.location && root.location.search) || "").split("&").includes("approval_entry=1");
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
  function onAuthState(event) {
    const authenticated = event && event.detail && event.detail.authenticated === true;
    if (authenticated) { consumeEntry(); return; }
    if (!pendingApprovalId || hasEntryFallback()) return;
    const path = String((root.location && root.location.pathname) || "/");
    if (path === "/" || path === "/index.html") {
      pendingApprovalId = "";
      if (typeof root.location.replace === "function") root.location.replace("/approval/" + readApprovalId());
    }
  }
  let pendingCount = 0;
  let firstApprovalId = "";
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
  }
  function wireNotice() {
    const open = root.document.getElementById("mcpApprovalNoticeOpen");
    if (open) open.addEventListener("click", () => openApproval(firstApprovalId));
    root.addEventListener("padiem:mcp-approvals-changed", (event) => {
      const detail = event && event.detail ? event.detail : {};
      setPending(detail.count, detail.approval_id);
    });
    root.addEventListener("padiem:localechange", () => setPending(pendingCount, firstApprovalId));
  }
  function boot() {
    pendingApprovalId = readApprovalId();
    wireNotice();
    if (pendingApprovalId) {
      root.addEventListener("padiem:auth-state", onAuthState);
      const session = root.PadiemAuthSession && typeof root.PadiemAuthSession.get === "function"
        ? root.PadiemAuthSession.get() : null;
      if (session && session.authenticated === true) consumeEntry();
    }
  }
  root.PadiemMcpApprovalEntry = { open: openApproval, openFor: openApproval, setPending };
  if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", boot, { once: true });
  else boot();
})(typeof window !== "undefined" ? window : this);
