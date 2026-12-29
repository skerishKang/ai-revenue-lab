/* #9911: settings-screen trash view. One owner-scoped list from
 * GET /api/trash, grouped by kind, with the existing per-kind restore API.
 * Permanent delete is not offered here (owner decision pending). No new CSS.
 */
(function (root, factory) {
  "use strict";
  const api = factory(root);
  if (typeof module === "object" && module && module.exports) module.exports = api;
  if (root) root.PadiemTrashSettings = api;
})(typeof window !== "undefined" ? window : this, function (root) {
  "use strict";
  const KINDS = [
    "project",
    "project_file",
    "approved_memory",
    "byok_key",
    "document_convert_job",
    "document_convert_item",
    "calendar_appointment",
    "calendar_work_log",
    "saved_output",
    "conversation",
    "meeting_record",
    "account_skill",
  ];
  const KIND_KEYS = Object.freeze({
    project: "trash-kind-project",
    project_file: "trash-kind-project_file",
    approved_memory: "trash-kind-approved_memory",
    byok_key: "trash-kind-byok_key",
    document_convert_job: "trash-kind-document_convert_job",
    document_convert_item: "trash-kind-document_convert_item",
    calendar_appointment: "trash-kind-calendar_appointment",
    calendar_work_log: "trash-kind-calendar_work_log",
    saved_output: "trash-kind-saved_output",
    conversation: "trash-kind-conversation",
    meeting_record: "trash-kind-meeting_record",
    account_skill: "trash-kind-account_skill",
  });
  const RESTORE_PATHS = Object.freeze({
    project: (item) => "/api/projects/" + encodeURIComponent(item.id) + "/restore",
    project_file: (item) => "/api/projects/" + encodeURIComponent(item.project_id || "")
      + "/files/" + encodeURIComponent(item.id) + "/restore",
    approved_memory: (item) => "/api/claw/memory/" + encodeURIComponent(item.id) + "/restore",
    byok_key: (item) => "/api/chat/custom/credential/restore?provider=" + encodeURIComponent(item.id),
    document_convert_job: (item) => "/api/document-conversions/" + encodeURIComponent(item.id) + "/restore",
    document_convert_item: (item) => "/api/document-conversions/items/" + encodeURIComponent(item.id) + "/restore",
    calendar_appointment: (item) => "/api/calendar/appointments/" + encodeURIComponent(item.id) + "/restore",
    calendar_work_log: (item) => "/api/calendar/work-logs/" + encodeURIComponent(item.id) + "/restore",
    saved_output: (item) => "/api/outputs/" + encodeURIComponent(item.id) + "/restore",
    conversation: (item) => "/api/conversations/" + encodeURIComponent(item.id) + "/restore",
    meeting_record: (item) => "/api/claw/meetings/" + encodeURIComponent(item.id) + "/restore",
    account_skill: (item) => "/api/claw/skills/" + encodeURIComponent(item.id) + "/restore",
  });

  function itemKey(item) {
    return String(item.type) + "\u0000" + String(item.id);
  }

  function restorePath(item) {
    if (!item || typeof item.type !== "string" || typeof item.id !== "string" || !item.id) return null;
    const build = RESTORE_PATHS[item.type];
    if (!build) return null;
    if (item.type === "project_file" && (typeof item.project_id !== "string" || !item.project_id)) return null;
    return build(item);
  }

  function dateText(value) {
    if (typeof value !== "string" || !value) return "";
    return value.slice(0, 10); // tier-limit-keep: 3 ISO 날짜(YYYY-MM-DD) 앞 10자만 표시
  }

  function create(host) {
    const win = host.win;
    const doc = host.doc;
    const byId = (id) => doc.getElementById(id);
    const section = byId("trashSettingsSection");
    if (!section) return null;
    const nodes = {
      section,
      status: byId("trashStatus"),
      error: byId("trashError"),
      list: byId("trashList"),
      empty: byId("trashEmpty"),
      more: byId("trashMore"),
    };
    const fetchImpl = host.fetch || (win && typeof win.fetch === "function" ? win.fetch.bind(win) : null);
    let items = [];
    let nextCursor = null;
    let loading = false;
    let restoring = new Set();
    let requestId = 0;
    let statusKey = null;
    let errorKey = null;

    function text(key, vars) {
      if (typeof host.text === "function") return host.text(key, vars);
      const locale = win && win.__padiemLocale;
      if (locale && typeof locale.text === "function") return locale.text(key, vars);
      return key;
    }

    function signedIn() {
      if (typeof host.isSignedIn === "function") return host.isSignedIn() === true;
      const session = win && win.PadiemAuthSession && win.PadiemAuthSession.get && win.PadiemAuthSession.get();
      return Boolean(session && session.authenticated === true);
    }

    function applyStatus() {
      if (!nodes.status) return;
      nodes.status.textContent = statusKey ? text(statusKey) : "";
      nodes.status.hidden = !statusKey;
    }

    function applyError() {
      if (!nodes.error) return;
      nodes.error.textContent = errorKey ? text(errorKey) : "";
      nodes.error.dataset.state = errorKey ? "error" : "";
      nodes.error.hidden = !errorKey;
    }

    function setStatus(key) {
      statusKey = key;
      applyStatus();
    }

    function setError(key) {
      errorKey = key;
      applyError();
    }

    function syncVisibility(signed) {
      nodes.section.hidden = !signed;
    }

    function itemMeta(item) {
      const deleted = dateText(item.deleted_at);
      const expires = dateText(item.expires_at);
      const unknown = text("trash-date-unknown");
      return text("trash-item-meta", { deleted: deleted || unknown, expires: expires || unknown });
    }

    function render() {
      if (nodes.list) {
        nodes.list.replaceChildren();
        const groups = new Map();
        for (const item of items) {
          if (!groups.has(item.type)) groups.set(item.type, []);
          groups.get(item.type).push(item);
        }
        const order = [...KINDS, ...[...groups.keys()].filter((kind) => !KINDS.includes(kind))];
        for (const kind of order) {
          const rows = groups.get(kind);
          if (!rows || !rows.length) continue;
          const group = doc.createElement("div");
          group.className = "claw-approved-memory";
          group.dataset.trashKind = kind;
          const heading = doc.createElement("strong");
          heading.className = "claw-approved-card-title";
          heading.textContent = text(KIND_KEYS[kind] || "trash-kind-unknown");
          group.appendChild(heading);
          const list = doc.createElement("div");
          list.className = "claw-approved-list";
          for (const item of rows) {
            const card = doc.createElement("div");
            card.className = "claw-approved-card";
            card.dataset.trashType = item.type;
            card.dataset.trashId = item.id;
            const head = doc.createElement("div");
            head.className = "claw-approved-card-head";
            const title = doc.createElement("span");
            title.className = "claw-approved-card-title";
            title.textContent = item.title || text("trash-untitled");
            head.appendChild(title);
            const meta = doc.createElement("span");
            meta.className = "claw-approved-card-meta";
            meta.textContent = itemMeta(item);
            card.append(head, meta);
            const path = restorePath(item);
            if (path) {
              const actions = doc.createElement("div");
              actions.className = "claw-approved-card-actions";
              const button = doc.createElement("button");
              button.type = "button";
              button.className = "settings-action settings-action-secondary";
              button.textContent = text("trash-restore");
              button.disabled = loading || restoring.has(itemKey(item));
              button.addEventListener("click", () => { void restore(item); });
              actions.appendChild(button);
              card.appendChild(actions);
            }
            list.appendChild(card);
          }
          group.appendChild(list);
          nodes.list.appendChild(group);
        }
        nodes.list.hidden = items.length === 0;
      }
      if (nodes.empty) nodes.empty.hidden = Boolean(errorKey) || loading || items.length !== 0;
      if (nodes.more) {
        nodes.more.hidden = !nextCursor;
        nodes.more.disabled = loading;
        nodes.more.setAttribute("aria-busy", loading ? "true" : "false");
      }
      nodes.section.setAttribute("aria-busy", loading ? "true" : "false");
    }

    async function load(reset) {
      if (loading || !fetchImpl) return;
      if (reset) {
        items = [];
        nextCursor = null;
        restoring = new Set();
        setError(null);
        setStatus("trash-loading");
      }
      loading = true;
      const id = ++requestId;
      render();
      try {
        const url = "/api/trash" + (!reset && nextCursor ? "?cursor=" + encodeURIComponent(nextCursor) : "");
        const response = await fetchImpl(url, {
          method: "GET",
          credentials: "same-origin",
          cache: "no-store",
          headers: { Accept: "application/json" },
        });
        const data = await response.json().catch(() => null);
        if (id !== requestId) return;
        if (!response.ok || !data || !Array.isArray(data.items)) {
          setStatus(null);
          setError("trash-load-failed");
          return;
        }
        const seen = new Set(items.map(itemKey));
        for (const row of data.items) {
          if (!row || typeof row !== "object" || typeof row.type !== "string"
            || typeof row.id !== "string" || !row.id) continue;
          const key = itemKey(row);
          if (seen.has(key)) continue;
          seen.add(key);
          items.push(row);
        }
        nextCursor = typeof data.next_cursor === "string" && data.next_cursor ? data.next_cursor : null;
        if (reset) setStatus(null);
      } catch (_) {
        if (id === requestId) {
          setStatus(null);
          setError("trash-load-failed");
        }
      } finally {
        if (id === requestId) {
          loading = false;
          render();
        }
      }
    }

    function refreshRestored(item) {
      const type = item.type;
      if (type === "approved_memory") {
        void win?.PadiemChatMemoryReview?.refreshAfterRestore?.();
      } else if (type === "calendar_appointment" || type === "calendar_work_log") {
        if (byId("calendarView")?.hidden === false) byId("calendarRefresh")?.click();
      } else if (type === "byok_key") {
        void win?.PadiemByokOneScreenHost?.refreshCustomStatus?.();
      } else if (type === "document_convert_job" || type === "document_convert_item") {
        void byId("utilPdfmdPanel")?.refreshAfterRestore?.(type);
      } else if (typeof win?.dispatchEvent === "function" && typeof win.CustomEvent === "function") {
        if (type === "account_skill") {
          win.dispatchEvent(new win.CustomEvent("padiem:account-skill-changed"));
          void win.PadiemAccountSkills?.openLibrary?.();
        } else if (type === "saved_output") {
          win.dispatchEvent(new win.CustomEvent("padiem:library-saved-open"));
        } else {
          const detail = type === "project_file" ? { type, projectId: item.project_id } : { type };
          if (type === "project" || type === "project_file") {
            const view = requestId;
            const owner = win.PadiemAuthSession?.get?.()?.ownerKey;
            detail.refreshFailed = () => {
              if (view !== requestId || !signedIn() || owner !== win.PadiemAuthSession?.get?.()?.ownerKey) return;
              if (!errorKey) setError("project-refresh-failed");
            };
          }
          win.dispatchEvent(new win.CustomEvent("padiem:trash-restored", { detail }));
        }
      }
    }

    async function restore(item) {
      const path = restorePath(item);
      const key = itemKey(item);
      if (!path || !fetchImpl || loading || restoring.has(key)) return;
      const owner = win?.PadiemAuthSession?.get?.()?.ownerKey;
      restoring.add(key);
      setError(null);
      render();
      try {
        const response = await fetchImpl(path, {
          method: "POST",
          credentials: "same-origin",
          cache: "no-store",
          headers: { Accept: "application/json" },
        });
        if (!signedIn() || owner !== win?.PadiemAuthSession?.get?.()?.ownerKey) return;
        if (!response.ok) {
          setError("trash-restore-failed");
          return;
        }
        items = items.filter((row) => itemKey(row) !== key);
        setStatus("trash-restored");
      } catch (_) {
        setError("trash-restore-failed");
        return;
      } finally {
        restoring.delete(key);
        render();
      }
      // The write succeeded even if the destination has to report a read error.
      refreshRestored(item);
    }

    function onAuthState(event) {
      const detail = event && event.detail;
      const signed = detail && typeof detail.authenticated === "boolean" ? detail.authenticated : signedIn();
      syncVisibility(signed);
      if (!signed) {
        requestId++;
        loading = false;
        items = [];
        nextCursor = null;
        restoring = new Set();
        setStatus(null);
        setError(null);
        render();
      }
    }

    const settingsButton = byId("settingsButton");
    if (settingsButton) {
      settingsButton.addEventListener("click", () => {
        if (!signedIn()) return;
        syncVisibility(true);
        void load(true);
      });
    }
    if (nodes.more) nodes.more.addEventListener("click", () => { void load(false); });
    if (win && typeof win.addEventListener === "function") {
      win.addEventListener("padiem:localechange", () => {
        applyStatus();
        applyError();
        render();
      });
      win.addEventListener("padiem:auth-state", onAuthState);
    }
    syncVisibility(signedIn());
    applyStatus();
    applyError();
    render();

    return Object.freeze({ load, restore, render, signedIn });
  }

  function boot() {
    if (root.PadiemTrashSettingsBooted) return;
    root.PadiemTrashSettingsBooted = true;
    create({ win: root, doc: root.document });
  }

  if (root && root.document) {
    if (root.document.readyState === "loading") {
      root.document.addEventListener("DOMContentLoaded", boot, { once: true });
    } else {
      boot();
    }
  }

  return Object.freeze({ create, restorePath, KINDS });
});
