/* #8981 PR3. A browser may decline a reference; it cannot grant skill authority. */
(() => {
  "use strict";
  const SKILL_ID = /^skl_[0-9a-f]{32}$/;
  const SETTINGS_PREFIX = "padiem:skill-auto-reference:";
  const root = document.getElementById("accountSkillAutoReferenceSection");
  const toggle = document.getElementById("accountSkillAutoReferenceToggle");
  const note = document.getElementById("accountSkillAutoReferenceNote");
  const listeners = new Set();

  const t = (key, vars) => window.__padiemLocale?.text?.(key, vars) || key;
  function owner() {
    const current = window.PadiemAuthSession?.get?.();
    return current?.authenticated === true && typeof current.ownerKey === "string"
      ? current.ownerKey : "";
  }
  function storageKey() {
    const id = owner();
    return id ? SETTINGS_PREFIX + encodeURIComponent(id) : "";
  }
  function enabled() {
    const key = storageKey();
    if (!key) return false;
    try { return window.localStorage?.getItem(key) !== "off"; }
    catch (_) { return false; }
  }
  function paintSettings() {
    const signedIn = !!owner();
    if (root) root.hidden = !signedIn;
    if (toggle) {
      toggle.setAttribute("aria-checked", String(signedIn && enabled()));
      toggle.disabled = !signedIn;
    }
    if (note) note.textContent = t("skill-auto-local-setting");
  }
  function setEnabled(value) {
    const key = storageKey();
    if (!key) return;
    try { window.localStorage?.setItem(key, value ? "on" : "off"); }
    catch (_) { return; }
    paintSettings();
    window.dispatchEvent(new CustomEvent("padiem:skill-auto-change"));
  }
  function make(tag, cls, textKey) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (textKey) {
      node.dataset.skillLocale = textKey;
      node.textContent = t(textKey);
    }
    return node;
  }
  function addButton(key, action) {
    const button = make("button", "account-skill-action", key);
    button.type = "button";
    button.addEventListener("click", action);
    return button;
  }
  const skip = () => ({ mode: "off" });

  function awaitChoice(article, found, signal, currentOwner) {
    const host = article?.querySelector?.(".assistant-body");
    if (!host || !Array.isArray(found.matches) || !found.matches.length) return Promise.resolve(skip());
    return new Promise(resolve => {
      const card = make("section", "account-skill-choice");
      const heading = make("h3", "", "skill-reference-choose-title");
      const note = make("p", "", "skill-reference-choose-note");
      const buttons = make("div", "account-skill-actions");
      let settled = false;
      const finish = answer => {
        if (settled) return;
        settled = true;
        card.remove();
        signal?.removeEventListener?.("abort", abort);
        window.removeEventListener?.("padiem:account-changed", switchAccount);
        resolve(answer);
      };
      const abort = () => finish(skip());
      const switchAccount = () => finish(skip());
      for (const match of found.matches) {
        if (!SKILL_ID.test(match?.skill_id || "")) continue;
        const option = addButton("skill-reference-choose", () => {
          if (owner() !== currentOwner) return finish(skip());
          finish({ mode: "select", skill_id: match.skill_id,
                   name: match.name, version: match.version });
        });
        option.textContent = match.name || t("skill-reference-choose");
        buttons.appendChild(option);
      }
      buttons.appendChild(addButton("skill-reference-no", () => finish(skip())));
      card.append(heading, note, buttons);
      host.insertBefore(card, host.firstChild);
      signal?.addEventListener?.("abort", abort, { once: true });
      window.addEventListener?.("padiem:account-changed", switchAccount, { once: true });
      if (signal?.aborted) abort();
    });
  }

  async function prepareTurn(article, messages, context, signal) {
    if (context?.accountSkillOff || !enabled() || signal?.aborted) return skip();
    const currentOwner = owner();
    const latest = [...(Array.isArray(messages) ? messages : [])].reverse()
      .find(item => item?.role === "user" && typeof item.content === "string");
    if (!currentOwner || !latest?.content?.trim()) return skip();
    let result;
    try {
      const url = "/api/claw/skills/matches?query=" + encodeURIComponent(latest.content);
      const response = await fetch(url, {
        credentials: "same-origin", cache: "no-store",
        headers: { Accept: "application/json" }, signal,
      });
      result = await response.json().catch(() => null);
      if (!response.ok || result?.ok !== true) return skip();
    } catch (_) {
      return skip();
    }
    if (signal?.aborted || owner() !== currentOwner || !enabled()) return skip();
    if (result.mode === "auto" && SKILL_ID.test(result.selected?.skill_id || "")) {
      return { mode: "select", skill_id: result.selected.skill_id,
               name: result.selected.name, version: result.selected.version };
    }
    if (result.mode === "choose") return awaitChoice(article, result, signal, currentOwner);
    return skip();
  }

  function renderUsed(article, reference, onExclude) {
    if (!reference || !SKILL_ID.test(reference.skill_id || "") || !article?.isConnected) return;
    const host = article.querySelector(".assistant-body");
    if (!host || host.querySelector(".account-skill-used")) return;
    const currentOwner = owner();
    if (!currentOwner) return;
    const row = make("div", "account-skill-used");
    const label = make("span", "account-skill-used-label");
    label.textContent = t("skill-reference-used", { name: reference.name || "" });
    const exclude = addButton("skill-reference-exclude", async () => {
      if (exclude.disabled || currentOwner !== owner()) return;
      exclude.disabled = true;
      try { await onExclude(); }
      finally { exclude.disabled = false; }
    });
    row.append(label, exclude);
    host.insertBefore(row, host.firstChild);
  }

  function updateLocale() {
    document.querySelectorAll("[data-skill-locale]").forEach(node => {
      node.textContent = t(node.dataset.skillLocale);
    });
    paintSettings();
  }
  toggle?.addEventListener("click", () => setEnabled(!enabled()));
  window.addEventListener("padiem:auth-state", paintSettings);
  window.addEventListener("padiem:account-changed", paintSettings);
  window.addEventListener("padiem:localechange", updateLocale);
  updateLocale();
  window.PadiemSkillReference = Object.freeze({
    enabled, setEnabled, prepareTurn, renderUsed,
  });
})();
