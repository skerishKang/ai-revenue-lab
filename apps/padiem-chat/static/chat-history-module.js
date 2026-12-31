// #7216 R5 step 3 / #7812 R5 B3 - recent conversations menu (moved out of the app.js closure).
// B3 moved the Claw run-history panel functions (clearClawRunHistoryPdfPreviews, ...)
// to chat-run-history-module.js and the document click/keydown menu listeners into wire().
// No behavior, copy, DOM id or event name change. Shared state and DOM refs are
// read/written only through the deps getters/setters. app.js keeps the same-named
// one-line forwarders.
(() => {
  "use strict";
  window.PadiemChatHistoryModule = {
    create(deps) {
      // #7812 R5 B3: the sidebar's own read generation and title cap live here;
      // they are used only by this module, so create() owns them without reading
      // deps (rule (a)).
      let historyReadSequence = 0;
      const HISTORY_TITLE_MAX_CHARS = 80;

  function renderTyping(article) {
    const content = article.querySelector(".assistant-content");
    content.replaceChildren();
    // #5559: the waiting state is the status card, so the answer body keeps
    // only the marker the sources and export flows read. It no longer draws a
    // second set of waiting dots, and it no longer repeats the status for a
    // screen reader.
    const typing = document.createElement("span");
    typing.className = "typing";
    typing.setAttribute("aria-hidden", "true");
    content.appendChild(typing);
  }
  function clearHistoryUI() {
    listState.loaded = false;
    listState.accountKey = null;
    listState.stale = false;
    listState.toolGroup = null;
    listState.trashMode = false;
    stopWatchingMore();
    deps.clawConversationIds.clear();
    deps.clawConversationLabelsRead = null;
    deps.historyList.replaceChildren();
    deps.historySection.hidden = true;
    deps.historyEmpty.hidden = true;
    syncTrashToggle();
    clearHistoryActionStatus();
  }
  function historyTrashToggle() {
    const section = deps.historySection;
    if (!section || typeof section.querySelector !== "function") return null;
    return section.querySelector("#historyTrashToggleButton");
  }
  function syncTrashToggle() {
    const toggle = historyTrashToggle();
    if (!toggle) return;
    const key = listState.trashMode ? "conversation-trash-toggle-off" : "conversation-trash-toggle";
    toggle.textContent = deps.uiT(key);
    toggle.setAttribute("data-locale-key", key);
    toggle.setAttribute("aria-pressed", listState.trashMode ? "true" : "false");
    toggle.setAttribute("aria-label", deps.uiT(key));
  }
  function buildTrashRow(conversation) {
    const row = document.createElement("div");
    row.className = "history-row history-trash-row";
    row.dataset.conversationId = conversation.id;
    const title = document.createElement("span");
    title.className = "history-item";
    title.textContent = conversation.title;
    const restore = document.createElement("button");
    restore.type = "button";
    restore.className = "side-item history-trash-restore";
    restore.textContent = deps.uiT("conversation-trash-restore");
    restore.setAttribute("aria-label", deps.uiT("conversation-trash-restore-aria", { title: conversation.title }));
    restore.addEventListener("click", () => { void restoreConversation(conversation.id); });
    const permanent = document.createElement("button");
    permanent.type = "button";
    permanent.className = "side-item history-trash-permanent";
    permanent.textContent = deps.uiT("conversation-trash-permanent");
    permanent.setAttribute("aria-label", deps.uiT("conversation-trash-permanent-aria", { title: conversation.title }));
    permanent.addEventListener("click", () => { void permanentlyDeleteConversation(conversation.id, conversation.title); });
    row.append(title, restore, permanent);
    return row;
  }
  function showHistoryTrashUndo(conversationId) {
    showHistoryActionStatus(deps.uiT("conversation-trashed"));
    if (!deps.historyActionStatus) return;
    const undo = document.createElement("button");
    undo.type = "button";
    undo.className = "side-item history-undo";
    undo.textContent = deps.uiT("conversation-undo");
    undo.addEventListener("click", () => { void restoreConversation(conversationId); });
    deps.historyActionStatus.appendChild(undo);
  }
  async function restoreConversation(conversationId) {
    if (!deps.authState.authenticated || deps.inFlight) return;
    try {
      const response = await fetch(`/api/conversations/${encodeURIComponent(conversationId)}/restore`, {
        method: "POST",
        headers: { "Accept": "application/json" },
        cache: "no-store",
      });
      const data = await response.json().catch(() => null);
      if (!response.ok || !data || data.restored !== true || data.conversation_id !== conversationId) {
        const message = data && data.error && typeof data.error.message === "string"
          ? data.error.message
          : deps.uiT("conversation-trash-restore-failed");
        throw new Error(message);
      }
      if (listState.trashMode) await loadTrashedConversations();
      else await loadRecentConversations();
      showHistoryActionStatus(deps.uiT("conversation-restored"));
    } catch (error) {
      showHistoryActionStatus(globalThis.__padiemLocale?.errorMessage?.(error,
        deps.uiT("conversation-trash-restore-failed")) || (error instanceof Error && error.message ? error.message : deps.uiT("conversation-trash-restore-failed")));
    }
  }
  async function permanentlyDeleteConversation(conversationId, title) {
    if (!deps.authState.authenticated || deps.inFlight) return;
    const confirmed = await window.PadiemConfirmDialog.confirm({
      title: deps.uiT("conversation-permanent-title"),
      message: deps.uiT("conversation-permanent-message", { title }),
      cancelLabel: deps.uiT("cancel"),
      confirmLabel: deps.uiT("conversation-permanent-confirm"),
    });
    if (!confirmed) return;
    try {
      const response = await fetch(`/api/conversations/${encodeURIComponent(conversationId)}/permanent`, {
        method: "DELETE",
        headers: { "Accept": "application/json", "Content-Type": "application/json" },
        cache: "no-store",
        body: JSON.stringify({ title }),
      });
      const data = await response.json().catch(() => null);
      if (!response.ok || !data || data.purged !== true || data.conversation_id !== conversationId) {
        const message = data && data.error && typeof data.error.message === "string"
          ? data.error.message
          : deps.uiT("conversation-permanent-failed");
        throw new Error(message);
      }
      if (listState.trashMode) await loadTrashedConversations();
      showHistoryActionStatus(deps.uiT("conversation-permanent-done"));
    } catch (error) {
      showHistoryActionStatus(globalThis.__padiemLocale?.errorMessage?.(error,
        deps.uiT("conversation-permanent-failed")) || (error instanceof Error && error.message ? error.message : deps.uiT("conversation-permanent-failed")));
    }
  }
  async function loadTrashedConversations() {
    if (!deps.authState.authenticated || !deps.authState.history_ready) {
      listState.trashMode = false;
      syncTrashToggle();
      return loadRecentConversations();
    }
    const epoch = deps.authViewEpoch;
    const sequence = ++historyReadSequence;
    deps.clawConversationLabelsRead = null;
    const current = () => epoch === deps.authViewEpoch && sequence === historyReadSequence && deps.authState.authenticated;
    listState.stale = false;
    renderHistorySkeleton();
    let conversations = null;
    try {
      const response = await fetch("/api/conversations?trashed=1", {
        headers: { "Accept": "application/json" },
        cache: "no-store",
      });
      const data = await response.json().catch(() => null);
      if (!response.ok || !data || !Array.isArray(data.conversations)) {
        const message = data && data.error && typeof data.error.message === "string"
          ? data.error.message
          : deps.uiT("conversation-trash-load-failed");
        throw new Error(message);
      }
      conversations = data.conversations;
    } catch (_) {
      if (!current()) return;
      listState.loaded = false;
      renderHistoryLoadFailed();
      return;
    }
    if (!current()) return;
    clearHistoryActionStatus();
    deps.clawConversationIds.clear();
    stopWatchingMore();
    historyButtons.clear();
    listState.pinnedLabelDrawn = false;
    listState.toolGroup = null;
    deps.historyList.replaceChildren();
    deps.historySection.hidden = false;
    let count = 0;
    conversations.forEach((conversation) => {
      if (!conversation || typeof conversation.id !== "string" || typeof conversation.title !== "string") return;
      deps.historyList.appendChild(buildTrashRow(conversation));
      count += 1;
    });
    deps.historyEmpty.textContent = deps.uiT("conversation-trash-empty");
    deps.historyEmpty.hidden = count !== 0;
    listState.loaded = true;
    listState.accountKey = historyAccountKey();
    syncTrashToggle();
  }
  async function toggleHistoryTrash() {
    if (!deps.authState.authenticated || !deps.authState.history_ready) return;
    listState.trashMode = !listState.trashMode;
    syncTrashToggle();
    await loadRecentConversations();
  }
  // #6119: the recent list is loading, never blank. The sidebar shows gray
  // rows until the answer lands, and a read that produced no answer asks one
  // more time — a failure is drawn as one honest retry row, never as an
  // empty list.
  function renderHistorySkeleton() {
    clearHistoryActionStatus();
    deps.historySection.hidden = false;
    deps.historyEmpty.hidden = true;
    deps.historyList.replaceChildren();
    for (let index = 0; index < 4; index += 1) {
      const row = document.createElement("div");
      row.className = "history-row history-skeleton";
      row.setAttribute("aria-hidden", "true");
      deps.historyList.appendChild(row);
    }
  }
  function renderHistoryLoadFailed() {
    deps.historySection.hidden = false;
    deps.historyEmpty.hidden = true;
    deps.historyList.replaceChildren();
    const row = document.createElement("div");
    row.className = "history-row history-load-failed";
    const text = document.createElement("span");
    text.className = "history-load-failed-text";
    text.textContent = deps.uiT("history-load-failed");
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "history-retry";
    retry.textContent = deps.uiT("history-retry");
    retry.addEventListener("click", () => {
      void loadRecentConversations();
    });
    row.append(text, retry);
    deps.historyList.appendChild(row);
  }
  // #7365: the tool lanes label connector-originated PC command rows with
  // a fixed server-side literal (the tool-request title). These constants are
  // data matchers against that label — they are never rendered on screen —
  // so they mirror the exact bytes with unicode escapes instead of adding
  // hardcoded display copy to the shipped sources.
  const TOOL_REQUEST_PREFIX = "\uc678\ubd80 AI \ub3c4\uad6c \uc694\uccad:";
  // The one conversation a connector keeps per token and day (#21) carries this title.
  const CONNECTOR_CONVERSATION_PREFIX = "\uc678\ubd80 AI PC \uc791\uc5c5";
  // 2026-12-02: the recent list is one page at a time. #9612 made expanded the
  // default (#9667); a remembered fold is honored by sidebar-sections.
  const HISTORY_PAGE_SIZE = 20;
  const historyButtons = new Map();
  const listState = { loaded: false, accountKey: null, stale: false, cursor: null, loadingMore: false,
    moreRow: null, observer: null, pinnedLabelDrawn: false, toolGroup: null, trashMode: false };
  let firstPageFlight = null;
  let firstPageFlightAccountKey = null;

  function isToolRequestTitle(title) {
    return title.startsWith(TOOL_REQUEST_PREFIX) || title.startsWith(CONNECTOR_CONVERSATION_PREFIX);
  }
  // The folded list is not read: it loads when the person opens it.
  // The account the loaded page belongs to, from the identity the screen
  // already shows (no new request). The wire profile carries no id, so the
  // mailbox string is the stable key; without one nothing is remembered.
  function historyAccountKey() {
    const user = deps.authState && deps.authState.user;
    const email = user && typeof user.email === "string" ? user.email.trim().toLowerCase() : "";
    return email ? "email:" + email : null;
  }
  function historyListLoaded() {
    // A recheck may skip the reread only for the same account that loaded
    // the page; another tab signing in with a different account must not
    // inherit this tab's rows.
    return listState.loaded === true && !listState.stale
      && listState.accountKey !== null && listState.accountKey === historyAccountKey();
  }
  function historyCollapsed() {
    const section = deps.historySection;
    return Boolean(section && section.classList && section.classList.contains("is-collapsed"));
  }
  // The query that asks for one page: which list (kind), how many, and where to go on.
  function pageQuery(kind, cursor) {
    return "?kind=" + kind + "&limit=" + HISTORY_PAGE_SIZE
      + (cursor ? "&cursor=" + encodeURIComponent(cursor) : "");
  }
  // No argument asks for the plain list (what every caller did before pages); a kind asks for one page.
  async function fetchRecentConversations(kind = null, cursor = null) {
    const response = await fetch("/api/conversations" + (kind ? pageQuery(kind, cursor) : ""), { headers: { "Accept": "application/json" }, cache: "no-store" });
    const data = await response.json().catch(() => null);
    if (!response.ok || !data || !Array.isArray(data.conversations)) throw new Error("history unavailable");
    return data;
  }
  function buildConversationRow(conversation) {
    const pinned = conversation.pinned === true;
    const row = document.createElement("div");
    row.className = pinned ? "history-row history-row-pinned" : "history-row";
    row.dataset.conversationId = conversation.id;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "recent-item history-item";
    const pendingApprovalId = typeof conversation.pending_approval_id === "string"
      ? conversation.pending_approval_id : "";
    button.textContent = deps.clawConversationIds.has(conversation.id)
      ? `Claw · ${conversation.title}` : conversation.title;
    let pendingBadge = null;
    if (pendingApprovalId) {
      pendingBadge = document.createElement("button");
      pendingBadge.type = "button";
      pendingBadge.className = "history-approval-badge";
      pendingBadge.textContent = deps.uiT("history-approval-pending");
      pendingBadge.dataset.approvalIds = (conversation.pending_approval_ids || [pendingApprovalId]).join(" ");
      pendingBadge.setAttribute("aria-label", deps.uiT("history-approval-pending") + ": " + conversation.title);
      pendingBadge.addEventListener("click", (event) => {
        if (event && typeof event.stopPropagation === "function") event.stopPropagation();
        if (window.PadiemMcpApprovalEntry?.open) {
          window.PadiemMcpApprovalEntry.open(pendingBadge.dataset.approvalIds.split(" ")[0]);
        } else {
          window.dispatchEvent(new CustomEvent("padiem:mcp-approval-focus", {
            detail: { approval_id: pendingApprovalId },
          }));
        }
      });
    }
    historyButtons.set(conversation.id, { button, title: conversation.title });
    button.addEventListener("click", () => deps.openSavedConversation(conversation.id));
    const actions = document.createElement("details");
    actions.className = "history-actions";
    const more = document.createElement("summary");
    more.className = "history-more";
    const moreLabel = deps.uiT("manage") + ": " + conversation.title;
    more.setAttribute("aria-label", moreLabel);
    window.PadiemSharedTooltip?.label?.(more, moreLabel);
    more.append(deps.sidebarActionIcon("more"));
    const menu = document.createElement("div");
    menu.className = "history-actions-menu";
    // #7175: rename in place. The row is rebuilt from the server answer
    // after a save, so every label (title, tooltips, menu) moves together.
    const rename = document.createElement("button");
    rename.type = "button";
    rename.className = "history-menu-action history-menu-rename";
    rename.append(deps.sidebarActionIcon("rename"), document.createTextNode(deps.uiT("conversation-rename")));
    const renameLabel = deps.uiT("conversation-rename-aria", { title: conversation.title });
    rename.setAttribute("aria-label", renameLabel);
    window.PadiemSharedTooltip?.label?.(rename, renameLabel);
    rename.addEventListener("click", () => {
      actions.open = false;
      beginConversationRename(row, button, conversation);
    });
    const pin = document.createElement("button");
    pin.type = "button";
    pin.className = "history-menu-action history-menu-pin";
    pin.append(
      deps.sidebarActionIcon(pinned ? "unpin" : "pin"),
      document.createTextNode(deps.uiT(pinned ? "conversation-unpin" : "conversation-pin")),
    );
    const pinLabel = deps.uiT(pinned ? "conversation-unpin-aria" : "conversation-pin-aria", { title: conversation.title });
    pin.setAttribute("aria-label", pinLabel);
    window.PadiemSharedTooltip?.label?.(pin, pinLabel);
    pin.addEventListener("click", async () => {
      actions.open = false;
      pin.disabled = true;
      try {
        await patchConversation(conversation.id, { pinned: !pinned });
        clearHistoryActionStatus();
        await loadRecentConversations();
        focusHistoryConversation(conversation.id);
      } catch (error) {
        pin.disabled = false;
        showHistoryActionStatus(globalThis.__padiemLocale?.errorMessage?.(error,
          deps.uiT("conversation-update-failed")) || (error instanceof Error && error.message ? error.message : deps.uiT("conversation-update-failed")));
        more.focus();
      }
    });
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "history-delete history-menu-delete";
    remove.append(deps.sidebarActionIcon("trash"), document.createTextNode(deps.uiT("delete")));
    remove.setAttribute("aria-label", deps.uiT("conversation-delete-aria", { title: conversation.title }));
    window.PadiemSharedTooltip?.label?.(remove, deps.uiT("conversation-delete-aria", { title: conversation.title }));
    remove.addEventListener("click", async () => {
      await deleteConversation(conversation.id, conversation.title);
      // Dialog close must return focus to a visible action, not an item
      // concealed inside a closed native details panel.
      if (actions.isConnected) {
        actions.open = false;
        more.focus();
      }
    });
    actions.addEventListener("toggle", () => {
      if (!actions.open) {
        actions.removeAttribute("data-menu-placement");
        return;
      }
      deps.historyList.querySelectorAll(".history-actions[open]").forEach((other) => {
        if (other !== actions) other.open = false;
      });
      window.requestAnimationFrame(() => placeHistoryMenu(actions));
    });
    menu.append(rename, pin, remove);
    actions.append(more, menu);
    row.append(button, actions);
    if (pendingBadge) button.after(pendingBadge);
    return row;
  }
  function stopWatchingMore() {
    if (listState.observer) {
      try { listState.observer.disconnect(); } catch (_) { /* nothing to release */ }
      listState.observer = null;
    }
    if (listState.moreRow) {
      if (listState.moreRow.__historyObserver) listState.moreRow.__historyObserver.disconnect();
      listState.moreRow.remove();
    }
    listState.moreRow = null;
  }
  // A "more" row ends a page. It loads the next page when it scrolls into view
  // and also answers a click, so a browser without IntersectionObserver still works.
  function drawMoreRow(container, before, cursor, loadMore) {
    if (!cursor) return null;
    const row = document.createElement("div");
    row.className = "history-row history-more-row";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "history-more-button";
    button.textContent = deps.uiT("history-load-more");
    button.addEventListener("click", () => { void loadMore(); });
    row.appendChild(button);
    if (before && before.parentNode === container) container.insertBefore(row, before);
    else container.appendChild(row);
    if (typeof IntersectionObserver === "function") {
      const observer = new IntersectionObserver((entries) => {
        if (entries.some((entry) => entry.isIntersecting)) void loadMore();
      });
      observer.observe(button);
      row.__historyObserver = observer;
    }
    return row;
  }
  function insertListRow(row) {
    const anchor = listState.moreRow || listState.toolGroup;
    if (anchor && anchor.parentNode === deps.historyList) deps.historyList.insertBefore(row, anchor);
    else deps.historyList.appendChild(row);
  }
  // Rows of one page. A row whose title marks external AI work goes to the folded
  // group (a server that does not split them still sends them in the main list).
  function drawConversationPage(conversations, toolRows) {
    let normal = 0;
    conversations.forEach((conversation) => {
      if (!conversation || typeof conversation.id !== "string" || typeof conversation.title !== "string") return;
      const isToolRequest = isToolRequestTitle(conversation.title);
      if (!isToolRequest) normal += 1;
      if (conversation.pinned === true && !listState.pinnedLabelDrawn && !isToolRequest) {
        listState.pinnedLabelDrawn = true;
        const groupLabel = document.createElement("p");
        groupLabel.className = "history-group-label";
        groupLabel.textContent = deps.uiT("conversation-pinned-group");
        insertListRow(groupLabel);
      }
      const row = buildConversationRow(conversation);
      // #7365: a connector-originated PC command record lists inside the
      // collapsed tool-request group, not the person's conversation list.
      if (isToolRequest) toolRows.push(row);
      else insertListRow(row);
    });
    return normal;
  }
  function buildToolGroup(rows) {
    const group = document.createElement("details");
    group.className = "history-tool-requests";
    const summary = document.createElement("summary");
    summary.className = "history-group-label history-tool-requests-summary";
    summary.textContent = deps.uiT("history-tool-request-group");
    group.append(summary, ...rows);
    window.PadiemMcpApprovalEntry?.markGroup?.(group);
    return group;
  }
  // The group the server says exists is read when it is opened, one page at a time.
  function buildLazyToolGroup(epoch, sequence) {
    const group = buildToolGroup([]);
    const state = { loaded: false, loading: false, moreRow: null };
    const current = () => epoch === deps.authViewEpoch && sequence === historyReadSequence
      && deps.authState.authenticated;
    const failed = () => {
      const row = document.createElement("div");
      row.className = "history-row history-load-failed";
      const text = document.createElement("span");
      text.className = "history-load-failed-text";
      text.textContent = deps.uiT("history-load-failed");
      const retry = document.createElement("button");
      retry.type = "button";
      retry.className = "history-retry";
      retry.textContent = deps.uiT("history-retry");
      retry.addEventListener("click", () => { row.remove(); void load(state.cursor); });
      row.append(text, retry);
      group.appendChild(row);
    };
    async function load(cursor) {
      if (state.loading) return;
      state.loading = true;
      try {
        const data = await fetchRecentConversations("tool", cursor);
        if (!current()) return;
        if (state.moreRow) {
          if (state.moreRow.__historyObserver) state.moreRow.__historyObserver.disconnect();
          state.moreRow.remove();
          state.moreRow = null;
        }
        data.conversations.forEach((conversation) => {
          if (!conversation || typeof conversation.id !== "string" || typeof conversation.title !== "string") return;
          group.appendChild(buildConversationRow(conversation));
        });
        state.loaded = true;
        state.cursor = typeof data.next_cursor === "string" && data.next_cursor ? data.next_cursor : null;
        state.moreRow = drawMoreRow(group, null, state.cursor, () => load(state.cursor));
      } catch (_) {
        if (current()) failed();
      } finally {
        state.loading = false;
      }
    }
    group.addEventListener("toggle", () => {
      if (group.open && !state.loaded && !state.loading) void load(null);
    });
    return group;
  }
  async function loadMoreConversations(epoch, sequence) {
    if (listState.loadingMore || !listState.cursor) return;
    const cursor = listState.cursor;
    const current = () => epoch === deps.authViewEpoch && sequence === historyReadSequence
      && deps.authState.authenticated;
    listState.loadingMore = true;
    try {
      const data = await fetchRecentConversations("chat", cursor);
      if (!current()) return;
      stopWatchingMore();
      drawConversationPage(data.conversations, []);
      // The rows this page added are asked about once, like the first page was.
      void enrichClawLabels(epoch, data.conversations
        .filter((conversation) => conversation && historyButtons.has(conversation.id))
        .map((conversation) => conversation.id));
      listState.cursor = typeof data.next_cursor === "string" && data.next_cursor ? data.next_cursor : null;
      listState.moreRow = drawMoreRow(deps.historyList, listState.toolGroup, listState.cursor,
        () => loadMoreConversations(epoch, sequence));
    } catch (_) {
      // The more row stays, so a click or the next scroll asks again.
    } finally {
      listState.loadingMore = false;
    }
  }
  async function loadRecentConversations() {
    if (listState.trashMode) {
      if (deps.authState.authenticated && deps.authState.history_ready) return loadTrashedConversations();
      listState.trashMode = false;
      syncTrashToggle();
    }
    if (!deps.authState.authenticated || !deps.authState.history_ready) {
      const definitiveGuest = deps.authState.ready === true
        && deps.authState.authenticated !== true
        && deps.authState.session_state !== "expired";
      listState.loaded = false;
      listState.stale = false;
      if (!definitiveGuest) {
        clearHistoryUI();
        return;
      }
      // #7365 + #9565 stage 3: a definitive guest sees the section heading and
      // the honestly-empty note (applyAuthState draws the same shape). The
      // expand announcement from sidebar-sections can arrive after that
      // presentation when the auth answer came early; keep the guest shape
      // here too so the note is not cleared away by whichever runs last.
      listState.toolGroup = null;
      stopWatchingMore();
      deps.clawConversationIds.clear();
      deps.clawConversationLabelsRead = null;
      deps.historyList.replaceChildren();
      deps.historySection.hidden = false;
      deps.historyEmpty.textContent = deps.uiT("history-empty");
      deps.historyEmpty.hidden = false;
      syncTrashToggle();
      clearHistoryActionStatus();
      return;
    }
    if (historyCollapsed()) {
      // A folded list asks the server for nothing. It loads when it is opened,
      // and a refresh that was asked while it was folded loads then too.
      listState.stale = true;
      deps.clawConversationLabelsRead = null;
      deps.historySection.hidden = false;
      deps.historyEmpty.hidden = true;
      return;
    }
    // #9797: at boot two triggers can ask for the first page at once (the
    // sidebar-sections expand announcement and the auth-ready read). While
    // the first read is in flight, later callers join it instead of asking
    // the server again. Once a page has loaded, refresh reads fetch fresh.
    // A loaded page from another account is cleared before the fresh read,
    // so its rows never stay on screen for the new account.
    deps.historyEmpty.textContent = deps.uiT("history-empty");
    syncTrashToggle();
    const currentAccountKey = historyAccountKey();
    if (listState.loaded && listState.accountKey !== currentAccountKey) clearHistoryUI();
    // Joining an in-flight first read is only safe for the account that
    // started it; another account reads fresh instead (and the late old
    // answer is discarded on arrival below).
    if (firstPageFlight && firstPageFlightAccountKey === currentAccountKey) return firstPageFlight;
    const flight = (async () => {
    const epoch = deps.authViewEpoch;
    const sequence = ++historyReadSequence;
    deps.clawConversationLabelsRead = null;
    const current = () => epoch === deps.authViewEpoch && sequence === historyReadSequence && deps.authState.authenticated;
    listState.stale = false;
    renderHistorySkeleton();
    let data = null;
    for (let attempt = 0; attempt < 2; attempt += 1) {
      try {
        data = await fetchRecentConversations("chat");
        if (!current()) return;
        break;
      } catch (_) {
        if (!current()) return;
        if (attempt === 1) data = null;
      }
    }
    if (historyAccountKey() !== currentAccountKey) return;
    if (!data) {
      listState.loaded = false;
      renderHistoryLoadFailed();
      return;
    }
    if (typeof window.PadiemMcpApprovalEntry?.setPending === "function" && Number.isInteger(data.pending_approvals)) {
      window.PadiemMcpApprovalEntry.setPending(data.pending_approvals, data.pending_approval_id);
    }
    try {
      clearHistoryActionStatus();
      deps.clawConversationIds.clear();
      stopWatchingMore();
      historyButtons.clear();
      listState.pinnedLabelDrawn = false;
      listState.toolGroup = null;
      deps.historyList.replaceChildren();
      deps.historySection.hidden = false;
      const toolRequestRows = [];
      const normalConversationCount = drawConversationPage(data.conversations, toolRequestRows);
      // The folded group: rows a server sent in the main list (older servers), or the
      // lazily read group the server says exists (has_tool). Never both at once.
      if (toolRequestRows.length) {
        const group = buildToolGroup(toolRequestRows);
        group.querySelector(".history-tool-requests-summary").setAttribute("aria-label",
          `${deps.uiT("history-tool-request-group")} (${toolRequestRows.length})`);
        listState.toolGroup = group;
      } else if (data.has_tool === true) {
        listState.toolGroup = buildLazyToolGroup(epoch, sequence);
      }
      listState.cursor = typeof data.next_cursor === "string" && data.next_cursor ? data.next_cursor : null;
      listState.moreRow = drawMoreRow(deps.historyList, null, listState.cursor,
        () => loadMoreConversations(epoch, sequence));
      if (listState.toolGroup) deps.historyList.appendChild(listState.toolGroup);
      // The folded tool-request group is a non-empty history list too.
      deps.historyEmpty.hidden = data.has_tool === true;
      if (data.has_tool !== true) deps.historyEmpty.hidden = normalConversationCount + toolRequestRows.length !== 0;
      listState.loaded = true;
      listState.accountKey = currentAccountKey;
      // Optional thread labels never hold the conversation list behind an
      // independent identity/Engine read. The list is already usable here.
      if (data.conversations.length) {
        deps.clawConversationLabelsRead = { epoch, promise: enrichClawLabels(epoch) };
      }
    } catch (_) {
      // #6119: a read that landed but could not render is still a failure —
      // the retry row says so instead of painting an empty list.
      listState.loaded = false;
      renderHistoryLoadFailed();
    }
    })();
    if (!listState.loaded) {
      firstPageFlight = flight;
      firstPageFlightAccountKey = currentAccountKey;
      flight.finally(() => {
        if (firstPageFlight === flight) {
          firstPageFlight = null;
          firstPageFlightAccountKey = null;
        }
      });
    }
    return flight;
  }
  // Which saved conversations are Claw threads decides which screen one opens on.
  // The list asks about the rows it has just drawn (never before drawing them), one
  // read for the page, and a conversation opened from anywhere else asks about itself
  // (ensureClawConversationLabels). Asking about the rows on screen, instead of looking
  // among the newest runs, is what keeps the label when the account's newest runs are
  // all other work.
  function enrichClawLabels(epoch, conversationIds) {
    const current = () => epoch === deps.authViewEpoch && deps.authState.authenticated;
    // A connector work conversation is never a Claw thread, so it is not asked about.
    const asked = (Array.isArray(conversationIds) ? conversationIds : [...historyButtons.keys()])
      .filter((id) => !(historyButtons.has(id) && isToolRequestTitle(historyButtons.get(id).title)));
    const promise = (async () => {
      const verifiedClawIds = new Set();
      try {
        const threadRunHistoryLimit = 30;
        for (let start = 0; start < asked.length; start += HISTORY_PAGE_SIZE) {
          const { response: runsResponse, data: runsData } = await deps.readClawRuns(
            threadRunHistoryLimit, epoch, { clawThreads: asked.slice(start, start + HISTORY_PAGE_SIZE) });
          if (!current()) return;
          if (runsResponse.ok && runsData?.ok === true && Array.isArray(runsData.runs)) {
            runsData.runs.forEach((run) => {
              if (run?.channel === "web"
                  && (run?.action === "general" || String(run?.title || "").startsWith("Claw:"))
                  && run?.status === "completed"
                  && /^chat_[a-f0-9]{32}$/.test(run?.session?.conversation_id || "")) {
                verifiedClawIds.add(run.session.conversation_id);
              }
            });
          }
        }
      } catch (_) { /* No Claw authority can be inferred from a failed read. */ }
      if (!current()) return;
      asked.forEach((id) => deps.clawConversationIds.delete(id));
      verifiedClawIds.forEach((id) => deps.clawConversationIds.add(id));
      historyButtons.forEach(({ button, title }, id) => {
        button.textContent = deps.clawConversationIds.has(id) ? `Claw · ${title}` : title;
      });
    })();
    // A row remembers the read that answers for it, so opening it waits for that one.
    asked.forEach((id) => {
      const row = historyButtons.get(id);
      if (row) row.labels = { epoch, promise };
    });
    return promise;
  }
  function ensureClawConversationLabels(epoch, conversationId) {
    if (typeof conversationId === "string") {
      const row = historyButtons.get(conversationId);
      if (row && row.labels && row.labels.epoch === epoch) return row.labels;
      if (!(row && isToolRequestTitle(row.title))) {
        // Opened from a search, a project, or before its page was asked about.
        return { epoch, promise: enrichClawLabels(epoch, [conversationId]) };
      }
    }
    const existing = deps.clawConversationLabelsRead;
    if (existing && existing.epoch === epoch) return existing;
    const read = { epoch, promise: enrichClawLabels(epoch) };
    deps.clawConversationLabelsRead = read;
    return read;
  }

  function clearHistoryActionStatus() {
    if (!deps.historyActionStatus) return;
    deps.historyActionStatus.hidden = true;
    deps.historyActionStatus.textContent = "";
  }
  function showHistoryActionStatus(message) {
    if (!deps.historyActionStatus || !message) return;
    deps.historyActionStatus.textContent = message;
    deps.historyActionStatus.hidden = false;
  }
  async function patchConversation(id, body) {
    const response = await fetch(`/api/conversations/${encodeURIComponent(id)}`, {
      method: "PATCH",
      headers: { "Accept": "application/json", "Content-Type": "application/json" },
      cache: "no-store",
      body: JSON.stringify(body),
    });
    const data = await response.json().catch(() => null);
    if (!response.ok || !data || data.updated !== true || !data.conversation
        || data.conversation.id !== id) {
      const message = data && data.error && typeof data.error.message === "string"
        ? data.error.message
        : deps.uiT("conversation-update-failed");
      throw new Error(message);
    }
    return data.conversation;
  }
  function focusHistoryConversation(id) {
    const row = Array.from(deps.historyList.querySelectorAll(".history-row"))
      .find((candidate) => candidate.dataset.conversationId === id);
    const target = row ? (row.querySelector(".history-more") || row.querySelector(".history-item")) : null;
    if (target && typeof target.focus === "function") target.focus({ preventScroll: true });
  }
  // #8013: keep the glass menu below its row by default. Flip it above only
  // when the viewport has no room; other themes keep their computed geometry.
  function placeHistoryMenu(actions) {
    const menu = actions.querySelector(":scope > .history-actions-menu");
    if (!actions.open || !menu) {
      actions.removeAttribute("data-menu-placement");
      return;
    }
    actions.removeAttribute("data-menu-placement");
    const theme = document.documentElement.dataset.theme || document.body.dataset.theme;
    if (theme !== "padiem-glass") return;
    const rect = menu.getBoundingClientRect();
    const viewportHeight = window.visualViewport ? window.visualViewport.height : window.innerHeight;
    if (rect.bottom > viewportHeight - 8) actions.dataset.menuPlacement = "above";
  }
  function placeOpenHistoryMenus() {
    deps.historyList.querySelectorAll(".history-actions[open]").forEach(placeHistoryMenu);
  }
  function beginConversationRename(row, button, conversation) {
    if (!deps.authState.authenticated || deps.inFlight) return;
    if (row.querySelector(".history-rename-input")) return;
    const input = document.createElement("input");
    input.type = "text";
    input.className = "history-rename-input";
    input.maxLength = HISTORY_TITLE_MAX_CHARS;
    input.value = conversation.title;
    input.setAttribute("aria-label", deps.uiT("conversation-rename-aria", { title: conversation.title }));
    input.setAttribute("enterkeyhint", "done");
    let saving = false;
    let closed = false;
    const restore = () => {
      if (!input.isConnected) return;
      input.replaceWith(button);
      button.focus();
    };
    const cancel = () => {
      if (saving || closed) return;
      closed = true;
      clearHistoryActionStatus();
      restore();
    };
    const save = async () => {
      if (saving || closed) return;
      const title = input.value.trim().replace(/\s+/g, " ");
      if (!title) {
        input.setAttribute("aria-invalid", "true");
        showHistoryActionStatus(deps.uiT("conversation-title-required"));
        input.focus();
        return;
      }
      saving = true;
      input.removeAttribute("aria-invalid");
      input.disabled = true;
      try {
        const updated = await patchConversation(conversation.id, { title });
        conversation.title = updated.title;
        button.textContent = deps.clawConversationIds.has(conversation.id)
          ? `Claw · ${updated.title}` : updated.title;
        clearHistoryActionStatus();
        if (input.isConnected) input.replaceWith(button);
        await loadRecentConversations();
        focusHistoryConversation(conversation.id);
      } catch (error) {
        saving = false;
        input.disabled = false;
        input.setAttribute("aria-invalid", "true");
        showHistoryActionStatus(
          globalThis.__padiemLocale?.errorMessage?.(error, deps.uiT("conversation-update-failed"))
            || (error instanceof Error && error.message ? error.message : deps.uiT("conversation-update-failed")),
        );
        input.focus();
      }
    };
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        event.stopPropagation();
        void save();
      } else if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        cancel();
      }
    });
    input.addEventListener("blur", () => {
      if (!saving) cancel();
    });
    row.replaceChild(input, button);
    input.focus();
    input.select();
  }
  async function deleteConversation(id, title) {
    if (!deps.authState.authenticated || deps.inFlight) return;
    const confirmed = await window.PadiemConfirmDialog.confirm({
      title: deps.uiT("conversation-delete-title"),
      message: deps.uiT("conversation-delete-message", { title }),
      cancelLabel: deps.uiT("cancel"),
      confirmLabel: deps.uiT("delete"),
    });
    if (!confirmed) return;
    try {
      const response = await fetch(`/api/conversations/${encodeURIComponent(id)}`, {
        method: "DELETE",
        headers: { "Accept": "application/json" },
        cache: "no-store",
      });
      const data = await response.json().catch(() => null);
      if (!response.ok || !data || data.deleted !== true || data.conversation_id !== id) {
        const message = data && data.error && typeof data.error.message === "string"
          ? data.error.message
          : deps.uiT("conversation-delete-failed");
        throw new Error(message);
      }
      const deletedActiveConversation = deps.conversationState.getConversationId() === id;
      if (deletedActiveConversation) deps.resetConversationView(true);
      await loadRecentConversations();
      if (deletedActiveConversation) {
        deps.input.focus();
      } else {
        deps.setNote(deps.idleNote());
      }
      showHistoryTrashUndo(id);
    } catch (error) {
      deps.setNote(globalThis.__padiemLocale?.errorMessage?.(error, deps.uiT("conversation-delete-failed"))
        || (error instanceof Error && error.message ? error.message : deps.uiT("conversation-delete-failed")), "error");
    }
  }
      // #7812 R5 B3 (rule (b), R-11): document click/keydown for the recent
      // menu register from app.js at the original listener block, so their order
      // among the other document listeners is unchanged.
      function wireMenuListeners() {
        document.addEventListener("click", (event) => {
          if (event.target instanceof Element && event.target.closest(".history-actions")) return;
          deps.historyList.querySelectorAll(".history-actions[open]").forEach((node) => { node.open = false; });
        });
        document.addEventListener("keydown", (event) => {
          if (event.key !== "Escape") return;
          const expanded = deps.historyList.querySelector(".history-actions[open]");
          if (!expanded) return;
          expanded.open = false;
          expanded.querySelector("summary")?.focus();
          event.stopPropagation();
        });
        window.addEventListener("padiem:trash-restored", (event) => {
          if (event.detail?.type !== "conversation" || !deps.authState.authenticated) return;
          // A first page requested before the restore cannot include the new row.
          firstPageFlight = null;
          void loadRecentConversations();
        });
        window.addEventListener("resize", placeOpenHistoryMenus);
        deps.historyList.addEventListener("scroll", placeOpenHistoryMenus, { passive: true });
        const trashToggle = historyTrashToggle();
        if (trashToggle && !trashToggle.__historyTrashWired) {
          trashToggle.__historyTrashWired = true;
          trashToggle.addEventListener("click", () => { void toggleHistoryTrash(); });
        }
        // A folded list is read when it is opened. A list that was never
        // read, or that changed while folded, is read now.
        document.addEventListener("padiem:sidebar-section", (event) => {
          const detail = event && event.detail;
          if (!detail || detail.kind !== "history" || detail.expanded !== true) return;
          if (!listState.loaded || listState.stale) void loadRecentConversations();
        });
      }

      return {
        renderTyping,
        clearHistoryUI,
        renderHistorySkeleton,
        renderHistoryLoadFailed,
        fetchRecentConversations,
        loadRecentConversations,
        historyListLoaded,
        ensureClawConversationLabels,
        clearHistoryActionStatus,
        showHistoryActionStatus,
        patchConversation,
        focusHistoryConversation,
        beginConversationRename,
        deleteConversation,
        wireMenuListeners,
      };
    },
  };
})();
