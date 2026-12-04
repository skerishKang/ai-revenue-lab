/* Approval-only memory suggestions from owner-verified direct user turns. */
(() => {
  "use strict";
  const ENDPOINT = "/api/claw/memory";
  const SETTINGS_ENDPOINT = "/api/claw/memory/preferences";
  const section = document.getElementById("memorySuggestionSettingsSection");
  const toggle = document.getElementById("memorySuggestionSettingsToggle");
  const note = document.getElementById("memorySuggestionSettingsNote");
  const checkedConversations = new Set();
  let account = "";
  let ready = false;
  let allowed = false;
  let loading = null;
  let changing = false;

  const t = key => window.__padiemLocale?.text?.(key) || key;
  function owner() {
    const session = window.PadiemAuthSession?.get?.();
    return session?.authenticated === true && typeof session.ownerKey === "string"
      ? session.ownerKey : "";
  }
  function resetOwner() {
    const next = owner();
    if (next !== account) {
      account = next;
      ready = false;
      allowed = false;
      loading = null;
      changing = false;
      checkedConversations.clear();
      document.querySelectorAll(".memory-suggestion-card").forEach(card => card.remove());
    }
    return account;
  }
  function enabled() { return Boolean(resetOwner() && ready && allowed); }
  function paintSettings() {
    const hasOwner = Boolean(resetOwner());
    if (section) section.hidden = !hasOwner;
    if (toggle) {
      toggle.disabled = !hasOwner || !ready || changing;
      toggle.setAttribute("aria-checked", String(hasOwner && ready && allowed));
    }
    if (note) note.textContent = t(
      hasOwner && !ready ? "memory-suggest-setting-unavailable" : "memory-suggest-setting-note",
    );
  }
  async function request(path, method = "GET", body) {
    const options = {
      method, credentials: "same-origin", cache: "no-store",
      headers: { Accept: "application/json" },
    };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    const settings = path === "?view=preferences" || method === "PATCH";
    const response = await fetch(settings ? SETTINGS_ENDPOINT : ENDPOINT + path, options);
    const result = await response.json().catch(() => null);
    if (!response.ok || result?.ok !== true) throw new Error("memory_suggestion_request_failed");
    return result;
  }
  async function refresh() {
    const id = resetOwner();
    if (!id) return false;
    if (ready) return allowed;
    if (loading) return loading;
    const pending = (async () => {
      try {
        const data = await request("?view=preferences");
        if (resetOwner() !== id || typeof data.enabled !== "boolean") return false;
        ready = true;
        allowed = data.enabled;
        return allowed;
      } catch (_) {
        return false; // Unknown settings must never cause an extra prompt.
      } finally {
        if (account === id) {
          loading = null;
          paintSettings();
        }
      }
    })();
    loading = pending;
    return pending;
  }
  async function setEnabled(value) {
    if (typeof value !== "boolean" || !resetOwner()) return false;
    if (!ready) await refresh();
    const id = account;
    if (!ready || id !== owner() || changing) return false;
    changing = true;
    paintSettings();
    try {
      const result = await request("", "PATCH", { enabled: value });
      if (resetOwner() !== id || result.enabled !== value) return false;
      allowed = value;
      if (!value) document.querySelectorAll(".memory-suggestion-card")
        .forEach(card => card.remove());
      return true;
    } catch (_) {
      return false;
    } finally {
      if (account === id) {
        changing = false;
        paintSettings();
      }
    }
  }
  function span(tag, key, cls) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (key) {
      el.dataset.memorySuggestionLocale = key;
      el.textContent = t(key);
    }
    return el;
  }
  function button(key, action, primary = false) {
    const el = span("button", key);
    el.type = "button";
    if (primary) el.dataset.primary = "true";
    el.addEventListener("click", action);
    return el;
  }
  function show(article, proposal, id) {
    if (!article?.isConnected || resetOwner() !== id || !enabled()) return;
    if (typeof proposal?.name !== "string" || typeof proposal?.note !== "string"
        || typeof proposal?.type !== "string") return;
    const host = article.querySelector(".assistant-body");
    if (!host || host.querySelector(".memory-suggestion-card")) return;
    const card = span("section", null, "memory-suggestion-card");
    const title = span("h3", "memory-suggest-title");
    const explain = span("p", "memory-suggest-note");
    const fact = span("p", null, "memory-suggestion-fact");
    fact.textContent = proposal.note;
    const status = span("p");
    status.setAttribute("role", "status");
    const actions = span("div", null, "memory-suggestion-actions");
    let busy = false;
    const approve = button("memory-suggest-accept", async () => {
      if (busy || resetOwner() !== id || !enabled()) return;
      busy = true;
      approve.disabled = true;
      reject.disabled = true;
      status.textContent = t("memory-suggest-saving");
      try {
        const result = await request("/approve", "POST", {
          approved: true, proposal,
        });
        if (!result.memory || resetOwner() !== id || !card.isConnected) return;
        card.replaceChildren(span("p", "memory-suggest-saved"));
        window.PadiemChatMemoryReview?.sync?.();
      } catch (_) {
        status.textContent = t("memory-suggest-error");
        approve.disabled = false;
        reject.disabled = false;
      } finally {
        busy = false;
      }
    }, true);
    const reject = button("memory-suggest-reject", async () => {
      if (busy || resetOwner() !== id) return;
      busy = true;
      try {
        await request("/reject", "POST", { proposal });
        card.remove();
      } catch (_) {
        status.textContent = t("memory-suggest-error");
      } finally {
        busy = false;
      }
    });
    actions.append(approve, reject);
    card.append(title, explain, fact, actions, status);
    host.appendChild(card);
  }
  async function afterTurn(article, conversationId) {
    const id = resetOwner();
    if (!id || !article?.isConnected || !conversationId
        || typeof conversationId !== "string") return;
    const key = id + ":" + conversationId;
    if (checkedConversations.has(key)) return;
    checkedConversations.add(key);
    if (!(await refresh()) || !article.isConnected || resetOwner() !== id) {
      checkedConversations.delete(key);
      return;
    }
    try {
      const result = await request(
        "?view=suggestion&conversation_id=" + encodeURIComponent(conversationId),
      );
      if (result.proposal && resetOwner() === id && enabled()) {
        show(article, result.proposal, id);
      } else {
        checkedConversations.delete(key); // Check again when this dialogue grows.
      }
    } catch (_) {
      checkedConversations.delete(key);
      // Suggestions must never affect answer completion.
    }
  }
  function updateLocale() {
    document.querySelectorAll("[data-memory-suggestion-locale]").forEach(node => {
      node.textContent = t(node.dataset.memorySuggestionLocale);
    });
    paintSettings();
  }
  toggle?.addEventListener("click", () => { void setEnabled(!enabled()); });
  document.getElementById("settingsButton")?.addEventListener("click", () => {
    void refresh();
  });
  window.addEventListener("padiem:auth-state", paintSettings);
  window.addEventListener("padiem:account-changed", paintSettings);
  window.addEventListener("padiem:localechange", updateLocale);
  updateLocale();
  window.PadiemMemorySuggestion = Object.freeze({ afterTurn, enabled, refresh, setEnabled });
})();
