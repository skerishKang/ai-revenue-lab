// External AI (MCP OAuth) connections are now grouped per AI client:
// GET /api/account/mcp/oauth/clients returns client_id-based bundles, so
// repeated connections from the same AI appear as one card. A single
// "연결 해지" button revokes every active grant that this owner holds for
// that AI client. The individual token rows survive as a collapsed detail
// so they can still be inspected later. Personal (PAT) tokens are shown
// separately below because they have no AI client and are revoked one by one.
(function (root) {
  "use strict";
  const API = "/api/account/mcp";
  const CLIENTS_API = "/api/account/mcp/oauth/clients";
  const state = {
    tokens: [], approvals: [], links: [], clients: [],
    recommendedEndpoint: "",
    issued: "", ready: false, busy: false, epoch: 0,
    status: "mcp-settings-loading", clientsReady: false,
    focusApprovalId: "", approvalMessage: "",
    approvalsRead: false, moveFocus: false, authOwner: "", authAuthenticated: false,
  };
  let nodes;
  const copy = (key, variables) => root.__padiemLocale?.text(key, variables) || key;
  const element = (tag, className, text) => {
    const node = root.document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const formatDateTime = (iso) => {
    if (!iso) return copy("mcp-settings-never");
    try {
      const d = new Date(iso);
      const locale = root.document.documentElement.lang === "en" ? "en-US" : "ko-KR";
      return d.toLocaleString(locale, {
        year: "numeric", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit",
      });
    } catch (_) {
      return iso;
    }
  };
  async function request(path, method = "GET", payload) {
    const init = {
      method, credentials: "same-origin", cache: "no-store",
      headers: { Accept: "application/json", ...(payload ? { "Content-Type": "application/json" } : {}) },
      ...(payload ? { body: JSON.stringify(payload) } : {}),
    };
    let reply = await root.fetch(path, init);
    if (reply.status === 401 && window.PadiemSharedSession) {
      if (await window.PadiemSharedSession.refreshOnce()) {
        reply = await root.fetch(path, init);
      }
    }
    return { status: reply.status, body: await reply.json().catch(() => null) };
  }
  function clearIssued() { state.issued = ""; if (nodes.token) nodes.token.value = ""; if (nodes.issued) nodes.issued.hidden = true; }
  function activeLinks() { return state.links.filter((link) => link.state === "active"); }
  function pcName(id) { return state.links.find((link) => link.mesh_node_id === id)?.label || id; }
  function approvalPcName(approval) {
    return approval.device_name || state.links.find((link) => link.mesh_node_id === approval.device_id)?.label
      || copy("mcp-settings-pc-unknown");
  }
  function controls() {
    const canIssue = state.ready && !state.busy && activeLinks().length > 0 && !state.issued;
    for (const key of ["device", "name", "expiry", "issue"]) nodes[key].disabled = !canIssue;
    nodes.refresh.disabled = state.busy;
    nodes.copy.disabled = !state.issued;
    nodes.status.textContent = copy(state.status);
    nodes.section.setAttribute("aria-busy", String(state.busy));
  }
  function actionButton(label, handler) {
    const button = element("button", "settings-action", copy(label));
    button.type = "button";
    button.disabled = !state.ready || state.busy;
    button.addEventListener("click", handler);
    return button;
  }
  function revokeButton(client) {
    const button = element("button", "settings-action settings-action-danger mcp-gateway-client-revoke", copy("mcp-ai-revoke"));
    button.type = "button";
    button.disabled = !state.ready || state.busy;
    button.dataset.clientId = client.client_id;
    button.addEventListener("click", () => { void revokeClient(client); });
    return button;
  }
  function field(parent, key, value) {
    const line = element("div", "mcp-settings-field");
    line.append(element("strong", "", copy(key)), element("span", "", value));
    parent.append(line);
  }
  function paintDevices() {
    const selected = nodes.device.value, links = activeLinks();
    nodes.device.replaceChildren();
    if (!links.length) nodes.device.append(element("option", "", copy("mcp-settings-no-pc")));
    for (const link of links) {
      const option = element("option", "", link.label || link.mesh_node_id);
      option.value = link.mesh_node_id;
      nodes.device.append(option);
    }
    if (links.some((link) => link.mesh_node_id === selected)) nodes.device.value = selected;
  }
  function paintPcLinks() {
    const list = nodes.pclinks;
    if (!list) return;
    list.replaceChildren();
    if (!activeLinks().length) {
      const row = element("li", "mcp-settings-card");
      row.append(element("span", "", copy("pc-links-empty")));
      list.append(row);
      return;
    }
    for (const link of activeLinks()) {
      const item = element("li", "mcp-settings-card"), detail = element("div", "mcp-settings-detail");
      detail.append(element("strong", "", link.label || link.mesh_node_id));
      const online = element("span", "mcp-settings-status",
        copy(link.online === true ? "pc-links-online" : "pc-links-offline"));
      /* #7366: the chip carries its state so the CSS can draw the same state
       * dot the Chat composer PC chip uses (green online, grey offline). */
      online.dataset.state = link.online === true ? "online" : "offline";
      detail.append(online);
      const actions = element("div", "mcp-settings-actions");
      const disconnect = actionButton("pc-links-disconnect", () => { void disconnectLink(link); });
      disconnect.classList.add("settings-action-danger");
      // The shared action skins fill buttons (especially glass). Keep this
      // one destructive PC action outline-only, using existing theme tokens.
      disconnect.style.background = "transparent";
      disconnect.style.borderColor = "var(--danger)";
      disconnect.style.color = "var(--danger)";
      disconnect.style.boxShadow = "none";
      disconnect.style.borderRadius = "var(--radius-sm)";
      actions.append(disconnect);
      item.append(detail, actions);
      list.append(item);
    }
  }
  function paintClients() {
    const list = nodes.clients;
    if (!list) return;
    list.replaceChildren();
    if (!state.clientsReady) {
      // Empty, failed and signed-out are three different states: a signed-out
      // visitor must not be told "no AI is connected", and a failed read must
      // offer a retry instead of pretending the list is empty.
      if (state.status === "mcp-settings-login") {
        const row = element("li", "mcp-gateway-client-login");
        row.append(element("p", "", copy("mcp-settings-login")));
        list.append(row);
      } else if (state.status === "mcp-settings-loading" || state.status === "mcp-settings-saving") {
        const row = element("li", "mcp-gateway-client-empty");
        row.append(element("p", "", copy("mcp-ai-loading")));
        list.append(row);
      } else {
        const row = element("li", "mcp-gateway-client-error");
        row.append(element("p", "", copy("mcp-ai-load-error")));
        const retry = element("button", "settings-action mcp-ai-primary mcp-gateway-client-retry", copy("mcp-ai-retry"));
        retry.type = "button";
        retry.addEventListener("click", () => { void load(); });
        row.append(retry);
        list.append(row);
      }
      return;
    }
    if (!state.clients.length) {
      const row = element("li", "mcp-gateway-client-empty");
      row.append(element("p", "", copy("mcp-ai-empty")));
      list.append(row);
      return;
    }
    for (const client of state.clients) {
      // The grouped API is the authority for counts, devices and the last use:
      // it stays truthful even when the individual token list is not loaded.
      const count = Number.isInteger(client.active_grants) ? client.active_grants : 0;
      const devices = Array.isArray(client.devices) ? client.devices : [];
      const item = element("li", "mcp-gateway-client-card");
      const info = element("div", "mcp-gateway-client-info");
      info.append(element("h4", "mcp-gateway-client-name", client.client_name || client.client_id));
      const meta = element("div", "mcp-gateway-client-meta");
      const countItem = element("div", "mcp-gateway-client-meta-item");
      countItem.append(element("span", "", copy("mcp-ai-connection-count", { count })));
      meta.append(countItem);
      const deviceItem = element("div", "mcp-gateway-client-meta-item");
      deviceItem.append(element("span", "", copy("mcp-ai-device-count", { count: devices.length })));
      meta.append(deviceItem);
      const usedItem = element("div", "mcp-gateway-client-meta-item");
      usedItem.append(element("span", "", copy("mcp-ai-token-used")));
      usedItem.append(element("span", "", `: ${formatDateTime(client.last_used_at)}`));
      meta.append(usedItem);
      info.append(meta);
      item.append(info);
      const actions = element("div", "mcp-gateway-client-actions");
      const more = element("button", "mcp-gateway-client-more", copy("mcp-ai-details"));
      more.type = "button";
      more.setAttribute("aria-expanded", "false");
      more.addEventListener("click", () => {
        // The grouped API carries the per-client detail (devices, scopes,
        // first grant, latest grant) — the individual token rows stay in the
        // collapsed legacy list below, not on the default screen.
        const existing = item.querySelector(".mcp-gateway-client-detail");
        if (existing) {
          existing.remove();
          more.textContent = copy("mcp-ai-details");
          more.setAttribute("aria-expanded", "false");
          return;
        }
        const detail = element("details", "mcp-gateway-client-detail");
        detail.open = true;
        detail.append(element("summary", "", copy("mcp-ai-show-details")));
        const ul = element("ul", "");
        for (const device of devices) {
          const li = element("li", "");
          li.append(element("strong", "", copy("mcp-settings-device")));
          li.append(element("span", "", pcName(device)));
          ul.append(li);
        }
        const createdLi = element("li", "");
        createdLi.append(element("strong", "", copy("mcp-settings-created")));
        createdLi.append(element("span", "", formatDateTime(client.created_at)));
        ul.append(createdLi);
        const latestLi = element("li", "");
        latestLi.append(element("strong", "", copy("mcp-ai-token-connected")));
        latestLi.append(element("span", "", formatDateTime(client.latest_grant_at)));
        ul.append(latestLi);
        detail.append(ul);
        item.append(detail);
        more.textContent = copy("mcp-ai-hidden-details");
        more.setAttribute("aria-expanded", "true");
      });
      actions.append(more);
      actions.append(revokeButton(client));
      item.append(actions);
      list.append(item);
    }
  }
  function paintTokens() {
    nodes.list.replaceChildren();
    const groups = new Map();
    for (const token of state.tokens) {
      if (token.client_id) continue;
      if (token.revoked_at) continue;
      const group = groups.get(token.name) || { name: token.name, tokens: [] };
      if (!groups.has(token.name)) groups.set(token.name, group);
      group.tokens.push(token);
    }
    if (!groups.size) {
      nodes.list.append(element("li", "", copy("mcp-settings-empty")));
      return;
    }
    for (const group of groups.values()) {
      const latest = [...group.tokens]
        .filter((token) => token.last_used_at)
        .sort((a, b) => (a.last_used_at < b.last_used_at ? 1 : -1))[0];
      const devices = [...new Set(group.tokens.map((token) => pcName(token.device_id)))];
      const item = element("li", "mcp-settings-card"), detail = element("div", "mcp-settings-detail");
      detail.append(element("strong", "", group.name));
      field(detail, "mcp-settings-device", devices.join(", "));
      field(detail, "mcp-settings-used", latest?.last_used_at || copy("mcp-settings-never"));
      field(detail, "mcp-settings-tokens", String(group.tokens.length));
      const expiry = group.tokens
        .map((token) => token.expires_at)
        .filter((value) => typeof value === "string" && value)
        .sort()[0];
      if (expiry) field(detail, "mcp-settings-token-expires", formatDateTime(expiry));
      item.append(detail);
      item.append(actionButton("mcp-settings-revoke", () => { void revokeGroup(group); }));
      nodes.list.append(item);
    }
  }
  async function confirmRevoke(message) {
    // The shared first-party dialog is the product's confirmation surface;
    // the native confirm stays only as a fallback for a bare module load.
    const dialog = root.PadiemConfirmDialog;
    if (dialog && typeof dialog.confirm === "function") {
      return await dialog.confirm({
        title: copy("mcp-ai-revoke-title"),
        message,
        confirmLabel: copy("mcp-ai-revoke"),
        cancelLabel: copy("cancel"),
      });
    }
    return Boolean((root.nativeConfirm ?? root.confirm)(message));
  }
  async function disconnectLink(link) {
    if (!state.ready || state.busy || link?.state !== "active" ||
        typeof link.link_id !== "string" || !link.link_id) return;
    const message = copy("pc-links-disconnect-confirm");
    const dialog = root.PadiemConfirmDialog;
    const fallback = root.nativeConfirm ?? root.confirm;
    const confirmed = dialog && typeof dialog.confirm === "function"
      ? await dialog.confirm({ title: copy("pc-links-disconnect"), message,
          confirmLabel: copy("pc-links-disconnect"), cancelLabel: copy("cancel") })
      : typeof fallback === "function" ? Boolean(fallback(message)) : false;
    if (!confirmed || !state.ready || state.busy ||
        !state.links.some((item) => item.link_id === link.link_id && item.state === "active")) return;
    await mutate("/api/pc/pairings/" + encodeURIComponent(link.link_id), "DELETE", undefined, (body) => {
      if (body.revoked !== true) return false;
      state.links = state.links.filter((item) => item.link_id !== link.link_id);
      state.status = activeLinks().length ? "mcp-settings-ready" : "mcp-settings-no-pc-help";
      return true;
    });
  }
  async function revokeClient(client) {
    const count = Number.isInteger(client.active_grants) ? client.active_grants : 0;
    const confirmText = count > 0
      ? copy("mcp-ai-revoke-confirm", { count })
      : copy("mcp-ai-revoke-confirm-default");
    if (!await confirmRevoke(confirmText)) return;
    clearIssued();
    await mutate(CLIENTS_API + "/" + encodeURIComponent(client.client_id), "DELETE", undefined, () => {
      state.clients = state.clients.filter((c) => c.client_id !== client.client_id);
      return true;
    });
    if (state.ready) state.status = "mcp-ai-revoked";
    paint();
  }
  async function revokeGroup(group) {
    clearIssued();
    for (const token of [...group.tokens]) {
      await mutate(API + "/tokens/" + encodeURIComponent(token.id), "DELETE", undefined, () => {
        state.tokens = state.tokens.filter((row) => row.id !== token.id);
        state.approvals = state.approvals.filter((approval) => approval.token_id !== token.id);
        return true;
      });
    }
    state.status = "mcp-settings-revoked";
    paint();
  }
  function utf8Bytes(value) {
    let bytes = 0;
    for (const character of String(value)) {
      const code = character.codePointAt(0);
      bytes += code <= 0x7f ? 1 : code <= 0x7ff ? 2 : code <= 0xffff ? 3 : 4;
    }
    return bytes;
  }
  const TOOL_LABEL_KEYS = {
    pc_write: "mcp-tool-pc-write",
    pc_write_attachment: "mcp-tool-pc-write-attachment",
    pc_edit: "mcp-tool-pc-edit",
    pc_move: "mcp-tool-pc-move",
    pc_delete: "mcp-tool-pc-delete",
    pc_mkdir: "mcp-tool-pc-mkdir",
  };
  function approvalToolLabel(toolName) {
    const key = TOOL_LABEL_KEYS[toolName];
    return key ? copy(key) : toolName;
  }
  function splitTargetPath(path) {
    const normalized = String(path).replace(/\\/g, "/");
    const cut = normalized.lastIndexOf("/");
    const fileName = cut >= 0 ? normalized.slice(cut + 1) : normalized;
    const folder = cut > 0 ? normalized.slice(0, cut) : copy("mcp-settings-folder-current");
    return { fileName, folder };
  }
  function approvalSizeText(size) {
    if (!Number.isFinite(size) || size < 0) return copy("mcp-settings-size-unknown");
    if (size < 1024) return copy("mcp-settings-size-short", { count: size });
    if (size < 1024 * 1024) {
      const value = size / 1024;
      return copy("mcp-settings-size-kb", { count: value.toFixed(value < 10 ? 1 : 0) });
    }
    const value = size / (1024 * 1024);
    return copy("mcp-settings-size-mb", { count: value.toFixed(value < 10 ? 1 : 0) });
  }
  function approvalSaveFacts(approval) {
    const args = approval.arguments || {};
    const tool = approval.tool_name;
    if (tool === "pc_move") {
      const source = args.path || args.source_path || args.source;
      const destination = args.destination || args.destination_path;
      if (typeof source !== "string" || !source) return null;
      return { kind: "move", source, destination: typeof destination === "string" ? destination : "" };
    }
    if (!["pc_write", "pc_write_attachment", "pc_edit"].includes(tool)) return null;
    if (typeof args.path !== "string" || !args.path) return null;
    const target = splitTargetPath(args.path);
    const fileName = target.fileName || approval.attachment_name || copy("mcp-settings-size-unknown");
    if (tool === "pc_write_attachment") {
      const size = Number.isInteger(approval.attachment_size) ? approval.attachment_size : null;
      return { kind: "save", fileName, folder: target.folder,
        mode: copy("mcp-settings-write-attachment"),
        size: approvalSizeText(size) };
    }
    if (tool === "pc_edit") {
      const size = typeof args.new_text === "string" ? utf8Bytes(args.new_text) : null;
      return { kind: "save", fileName, folder: target.folder,
        sizeLabel: "mcp-settings-edit-size", size: approvalSizeText(size) };
    }
    const size = typeof args.content === "string" ? utf8Bytes(args.content) : null;
    const mode = args.mode === "append"
      ? copy("mcp-settings-write-append")
      : copy("mcp-settings-write-new-or-overwrite");
    return { kind: "save", fileName, folder: target.folder, mode,
      size: approvalSizeText(size) };
  }
  function approvalRemaining(expiresAt) {
    const expires = Date.parse(expiresAt);
    if (!Number.isFinite(expires)) return copy("mcp-settings-remaining-unknown");
    const milliseconds = expires - Date.now();
    if (milliseconds <= 0) return copy("mcp-settings-expired");
    const totalMinutes = Math.floor(milliseconds / 60000);
    const days = Math.floor(totalMinutes / 1440);
    const hours = Math.floor((totalMinutes % 1440) / 60);
    const minutes = totalMinutes % 60;
    if (days > 0) return copy("mcp-settings-remaining-days", { days, hours });
    if (hours > 0) return copy("mcp-settings-remaining-hours", { hours, minutes });
    if (minutes > 0) return copy("mcp-settings-remaining-minutes", { minutes });
    return copy("mcp-settings-remaining-under-minute");
  }
  function announceApprovals() {
    if (!state.approvalsRead || typeof root.dispatchEvent !== "function") return;
    const pending = state.approvals.filter((entry) => entry && entry.status === "pending");
    root.dispatchEvent(new CustomEvent("padiem:mcp-approvals-changed", { detail: {
      count: pending.length,
      approval_id: pending.length ? pending[0].id : "",
      waiting: pending.map((entry) => entry.id),
    } }));
  }
  function clearApprovalsNotice() {
    if (typeof root.dispatchEvent !== "function") return;
    root.dispatchEvent(new CustomEvent("padiem:mcp-approvals-changed", { detail: {
      count: 0, approval_id: "", clear: true, waiting: [],
    } }));
  }
  function paintApprovals() {
    nodes.approvals.replaceChildren();
    const block = nodes.approvalsblock;
    const messageKey = state.approvalMessage;
    if (nodes.approvalMessage) {
      nodes.approvalMessage.textContent = messageKey ? copy(messageKey) : "";
      nodes.approvalMessage.hidden = !messageKey;
    }
    if (block) block.hidden = state.approvals.length === 0 && !messageKey;
    // Once for each time the member came here: later repaints leave the reader where they are.
    const moveFocus = state.moveFocus && !state.busy;
    if (moveFocus) state.moveFocus = false;
    if (moveFocus && messageKey && nodes.approvalMessage) {
      nodes.approvalMessage.tabIndex = -1;
      nodes.approvalMessage.scrollIntoView?.({ block: "center" });
      nodes.approvalMessage.focus?.({ preventScroll: true });
    }
    if (!state.approvals.length) return;
    let focused = null;
    for (const approval of state.approvals) {
      const item = element("li", "mcp-settings-card mcp-settings-approval");
      item.dataset.approvalId = approval.id;
      item.tabIndex = -1;
      const facts = approvalSaveFacts(approval);
      // Who asks, on which PC, to do what: before where, until when and the two answers.
      field(item, "mcp-settings-connection", approval.token_name);
      field(item, "mcp-settings-device-asked", approvalPcName(approval));
      field(item, "mcp-settings-tool", approvalToolLabel(approval.tool_name));
      if (facts && facts.kind === "move") {
        field(item, "mcp-settings-source", facts.source);
        if (facts.destination) field(item, "mcp-settings-destination", facts.destination);
      } else if (facts) {
        field(item, "mcp-settings-file-name", facts.fileName);
        field(item, "mcp-settings-folder", facts.folder);
        if (facts.mode) field(item, "mcp-settings-write-mode", facts.mode);
        if (facts.size) field(item, facts.sizeLabel || "mcp-settings-size", facts.size);
      } else if (typeof approval.arguments?.path === "string") {
        field(item, "mcp-settings-path", approval.arguments.path);
      }
      field(item, "mcp-settings-expires", formatDateTime(approval.expires_at));
      field(item, "mcp-settings-remaining", approvalRemaining(approval.expires_at));
      if (approval.status === "pending") {
        const actions = element("div", "mcp-settings-actions");
        actions.append(actionButton("mcp-settings-approve", () => { void decide(approval, "approve"); }),
          actionButton("mcp-settings-deny", () => { void decide(approval, "deny"); }));
        item.append(actions);
      } else {
        item.append(element("p", "mcp-settings-status", copy(approval.status === "approved" ? "mcp-settings-approved" : "mcp-settings-denied")));
      }
      const args = approval.arguments || {};
      const labels = { path: "mcp-settings-path", source: "mcp-settings-source", source_path: "mcp-settings-source",
        destination: "mcp-settings-destination", destination_path: "mcp-settings-destination", content: "mcp-settings-content" };
      const skipLabels = facts && facts.kind === "move" ? new Set(["path", "destination", "source_path", "destination_path"])
        : new Set(facts ? [] : ["path"]);
      for (const [key, value] of Object.entries(args)) {
        if (!skipLabels.has(key) && labels[key] && typeof value === "string") field(item, labels[key], value);
      }
      const details = element("details", "mcp-settings-arguments");
      details.open = true;
      details.append(element("summary", "", copy("mcp-settings-exact-request")), element("pre", "", JSON.stringify(args, null, 2)));
      item.append(details);
      nodes.approvals.append(item);
      if (approval.id === state.focusApprovalId) focused = item;
    }
    if (focused && moveFocus && !messageKey) {
      if (typeof focused.focus === "function") focused.focus({ preventScroll: true });
      if (typeof focused.scrollIntoView === "function") focused.scrollIntoView({ block: "start" });
    }
  }
  function paint() { paintDevices(); paintPcLinks(); paintClients(); paintTokens(); paintApprovals(); paintEndpoint(); controls(); }
  function reset() {
    ++state.epoch;
    state.tokens = []; state.approvals = []; state.links = []; state.clients = [];
    state.ready = false; state.busy = false; state.clientsReady = false;
    state.status = "mcp-settings-login";
    state.recommendedEndpoint = "";
    state.focusApprovalId = ""; state.approvalMessage = ""; state.moveFocus = false;
    state.approvalsRead = false;
    nodes.name.value = "";
    clearIssued(); paint();
  }
  function approvalMessageKey(status, body) {
    const code = body && body.error && body.error.code;
    if (code === "mcp_approval_not_found") return "mcp-approval-not-found";
    if (code === "mcp_approval_expired") return "mcp-approval-expired";
    if (code === "mcp_approval_finished") return "mcp-approval-finished";
    if (status === 401) return "mcp-settings-login";
    return "mcp-approval-load-error";
  }
  async function readPairings() {
    const flow = root.PadiemPcConnectFlow;
    if (flow && typeof flow.read === "function") return flow.read();
    return request("/api/pc/pairings");
  }
  async function load() {
    const epoch = ++state.epoch;
    clearIssued();
    state.ready = false; state.busy = true; state.clientsReady = false;
    state.recommendedEndpoint = "";
    state.status = "mcp-settings-loading";
    paint();
    try {
      const [tokens, approvals, pairings] = await Promise.all([
        request(API + "/tokens"), request(API + "/approvals"), readPairings().catch(() => null),
      ]);
      if (epoch !== state.epoch) return;
      if (tokens.status === 401 || approvals.status === 401) {
        state.status = "mcp-settings-login";
      } else if (tokens.status !== 200 || tokens.body?.ok !== true || !Array.isArray(tokens.body.tokens)
          || approvals.status !== 200 || approvals.body?.ok !== true || !Array.isArray(approvals.body.approvals)) {
        state.status = "mcp-settings-load-error";
      } else {
        state.tokens = tokens.body.tokens;
        let approvalsList = approvals.body.approvals;
        state.approvalMessage = "";
        const focusId = state.focusApprovalId;
        if (focusId && !approvalsList.some((entry) => entry && entry.id === focusId)) {
          const detail = await request(API + "/approvals/" + encodeURIComponent(focusId));
          if (epoch !== state.epoch) return;
          if (detail.status === 200 && detail.body?.ok === true && detail.body.approval
              && detail.body.approval.id === focusId) {
            approvalsList = [detail.body.approval, ...approvalsList];
          } else {
            state.approvalMessage = approvalMessageKey(detail.status, detail.body);
          }
        }
        state.approvals = approvalsList;
        state.approvalsRead = true;
        announceApprovals();
        state.links = pairings?.status === 200 && pairings.body?.ok === true && Array.isArray(pairings.body.links)
          ? pairings.body.links.filter((link) => link && typeof link.mesh_node_id === "string" && link.mesh_node_id) : [];
        state.recommendedEndpoint = typeof tokens.body.recommended_endpoint === "string"
          ? tokens.body.recommended_endpoint : "";
        state.ready = true;
        try {
          const clients = await request(CLIENTS_API);
          if (epoch !== state.epoch) return;
          if (clients.status === 401) {
            state.status = "mcp-settings-login";
          } else if (clients.status !== 200 || clients.body?.ok !== true || !Array.isArray(clients.body.clients)) {
            state.status = "mcp-settings-load-error";
          } else {
            state.clients = clients.body.clients;
            state.clientsReady = true;
            state.status = activeLinks().length ? "mcp-settings-ready" : "mcp-settings-no-pc-help";
          }
        } catch (_) {
          state.status = "mcp-settings-load-error";
        }
      }
    } catch (_) {
      if (epoch === state.epoch) {
        state.tokens = []; state.approvals = []; state.links = []; state.clients = [];
        state.clientsReady = false;
        state.status = "mcp-settings-load-error";
      }
    } finally { if (epoch === state.epoch) { state.busy = false; paint(); } }
  }
  async function mutate(path, method, payload, accept, onRefused) {
    if (!state.ready || state.busy) return;
    const epoch = state.epoch;
    state.busy = true; state.status = "mcp-settings-saving"; paint();
    try {
      const reply = await request(path, method, payload);
      if (epoch !== state.epoch) return;
      if (![200, 201].includes(reply.status) || reply.body?.ok !== true || !accept(reply.body)) {
        state.ready = false;
        onRefused?.(reply.status);
        state.status = reply.status === 401 ? "mcp-settings-login" : "mcp-settings-save-error";
        if (reply.status === 401) { state.tokens = []; state.approvals = []; state.links = []; state.clients = []; state.clientsReady = false; clearIssued(); }
      }
    } catch (_) {
      if (epoch === state.epoch) { state.ready = false; state.status = "mcp-settings-save-error"; }
    } finally { if (epoch === state.epoch) { state.busy = false; paint(); } }
  }
  async function issue() {
    const name = nodes.name.value.trim(), device_id = nodes.device.value;
    if (!name || !activeLinks().some((link) => link.mesh_node_id === device_id)) {
      state.status = "mcp-settings-required"; controls(); return;
    }
    if (state.issued) return;
    const expires_in_days = Number(nodes.expiry.value);
    await mutate(API + "/tokens", "POST", { name, device_id, expires_in_days }, (body) => {
      if (typeof body.token !== "string" || !body.token || !body.id) return false;
      state.tokens.unshift({ id: body.id, name: body.name, device_id: body.device_id,
        created_at: body.created_at, expires_at: body.expires_at,
        last_used_at: body.last_used_at, revoked_at: body.revoked_at });
      state.issued = body.token; nodes.token.value = state.issued; if (nodes.issued) nodes.issued.hidden = false;
      nodes.name.value = ""; state.status = "mcp-settings-issued";
      return true;
    });
  }
  async function revoke(id) {
    clearIssued();
    await mutate(API + "/tokens/" + encodeURIComponent(id), "DELETE", undefined, () => {
      state.tokens = state.tokens.filter((token) => token.id !== id);
      state.approvals = state.approvals.filter((approval) => approval.token_id !== id);
      state.approvalsRead = true;
      state.status = "mcp-settings-revoked";
      announceApprovals();
      return true;
    });
  }
  async function decide(approval, decision) {
    if (!state.ready || state.busy) return;
    state.focusApprovalId = approval.id;
    state.moveFocus = true;
    let refused = 0;
    await mutate(API + "/approvals/" + encodeURIComponent(approval.id), "POST", { decision, request_digest: approval.request_digest }, (body) => {
      if (!body.approval || body.approval.id !== approval.id || body.approval.request_digest !== approval.request_digest
          || body.approval.status !== (decision === "approve" ? "approved" : "denied")) return false;
      state.approvals = state.approvals.map((entry) => entry.id === approval.id ? body.approval : entry);
      state.approvalsRead = true;
      state.status = decision === "approve" ? "mcp-settings-approved" : "mcp-settings-denied";
      announceApprovals();
      return true;
    }, (status) => { refused = status; });
    // Answered on another screen, or its time ran out: read it again and say which.
    if (refused === 404 || refused === 409) { state.moveFocus = true; await load(); }
  }
  async function copyToken() {
    if (!state.issued) return;
    const epoch = state.epoch;
    try {
      await root.navigator.clipboard.writeText(state.issued);
      if (epoch === state.epoch && state.issued) state.status = "mcp-settings-copied";
    } catch (_) { if (epoch === state.epoch && state.issued) state.status = "mcp-settings-copy-error"; }
    controls();
  }
  function endpointAddress() {
    return state.recommendedEndpoint || root.location.origin + "/api/mcp";
  }
  function paintEndpoint() {
    if (nodes.endpoint) nodes.endpoint.value = endpointAddress();
    if (nodes.endpointCopy) nodes.endpointCopy.textContent = copy("mcp-settings-endpoint-copy");
  }
  async function copyEndpoint() {
    const value = nodes.endpoint ? nodes.endpoint.value : "";
    if (!value) return;
    const epoch = state.epoch;
    try {
      await root.navigator.clipboard.writeText(value);
      if (epoch === state.epoch) state.status = "mcp-settings-endpoint-copied";
    } catch (_) {
      if (epoch === state.epoch) state.status = "mcp-settings-endpoint-copy-error";
    }
    controls();
  }
  function boot() {
    const byId = (id) => root.document.getElementById(id);
    if (!byId("mcpGatewaySettings")) return;
    nodes = { section: byId("mcpGatewaySettings"),
      approvalsblock: byId("mcpGatewayApprovalsBlock"), pclinks: byId("mcpGatewayPcLinks"),
      approvalMessage: byId("mcpGatewayApprovalMessage"),
      clients: byId("mcpGatewayClientsList"), status: byId("mcpGatewayStatus"),
      list: byId("mcpGatewayList"),
      refresh: byId("mcpGatewayRefresh"),
      approvals: byId("mcpGatewayApprovals"), issued: byId("mcpGatewayIssued"), token: byId("mcpGatewayToken"),
      copy: byId("mcpGatewayCopy"), hide: byId("mcpGatewayHide"), editor: byId("mcpGatewayEditor"),
      name: byId("mcpGatewayName"), device: byId("mcpGatewayDevice"), expiry: byId("mcpGatewayExpiry"),
      issue: byId("mcpGatewayIssue"),
      endpoint: byId("mcpGatewayEndpoint") };
    const endpointCopy = element("button", "settings-action mcp-gateway-endpoint-copy",
      copy("mcp-settings-endpoint-copy"));
    endpointCopy.type = "button";
    endpointCopy.id = "mcpGatewayEndpointCopy";
    endpointCopy.addEventListener("click", () => { void copyEndpoint(); });
    const endpointAction = element("p", "mcp-gateway-endpoint-action");
    endpointAction.append(endpointCopy);
    if (typeof nodes.endpoint.insertAdjacentElement === "function") {
      nodes.endpoint.insertAdjacentElement("afterend", endpointAction);
    }
    nodes.endpointCopy = endpointCopy;
    paintEndpoint();
    nodes.issue.addEventListener("click", () => { void issue(); });
    nodes.refresh.addEventListener("click", () => { void load(); });
    nodes.copy.addEventListener("click", () => { void copyToken(); });
    nodes.hide.addEventListener("click", () => { clearIssued(); state.status = "mcp-settings-ready"; controls(); });
    nodes.editor.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && event.target.tagName === "INPUT") event.preventDefault();
    });
    root.addEventListener("padiem:advanced-settings-open", () => { void load(); });
    root.addEventListener("padiem:advanced-settings-close", () => { reset(); });
    root.addEventListener("padiem:mcp-approval-focus", (event) => {
      const id = event && event.detail && event.detail.approval_id;
      state.focusApprovalId = typeof id === "string" ? id : "";
      state.approvalMessage = ""; state.moveFocus = true;
      const view = byId("advancedSettingsView");
      if (view && !view.hidden && !state.busy) void load();
      else paint();
    });
    root.addEventListener("padiem:localechange", paint);
    root.addEventListener("padiem:auth-state", async (event) => {
      const detail = event && event.detail ? event.detail : {};
      const authenticated = detail.authenticated === true;
      const auth = root.PadiemAuthSession?.get?.();
      const owner = auth && typeof auth.ownerKey === "string" ? auth.ownerKey : "";
      const leftAccount = state.authAuthenticated === true && !authenticated;
      const switched = Boolean(state.authOwner && owner && state.authOwner !== owner);
      state.authAuthenticated = authenticated;
      state.authOwner = owner;
      reset();
      if (switched) { clearApprovalsNotice(); return; }
      if (!leftAccount) return;
      // The event only says "not signed in"; the last status answer already
      // held tells a real sign-out from a failed read, without a new request.
      const answer = await root.PadiemAuthStatusRead?.read?.({ last: true });
      const status = answer && answer.ok === true ? answer.data : null;
      if (status && status.ready === true && status.authenticated !== true) clearApprovalsNotice();
    });
    paint();
  }
  if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", boot, { once: true });
  else boot();
})(typeof window !== "undefined" ? window : this);
