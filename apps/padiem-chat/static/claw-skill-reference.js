/* #8981 PR3. A browser may decline a reference; it cannot grant skill authority. */
(() => {
  "use strict";
  const SKILL_ID = /^skl_[0-9a-f]{32}$/;
  const SETTINGS_API = "/api/claw/skills";
  const root = document.getElementById("accountSkillAutoReferenceSection");
  const toggle = document.getElementById("accountSkillAutoReferenceToggle");
  const note = document.getElementById("accountSkillAutoReferenceNote");
  let selectedOwner = "";
  let loaded = false;
  let allowReference = false;
  let hasSavedSkills = null;
  let ownerEpoch = 0;
  let loading = null;
  let updating = false;

  const t = (key, vars) => window.__padiemLocale?.text?.(key, vars) || key;
  function owner() {
    const current = window.PadiemAuthSession?.get?.();
    return current?.authenticated === true && typeof current.ownerKey === "string"
      ? current.ownerKey : "";
  }
  // 로그인·화면 열기 때 이미 읽은 인증 답 안의 스킬 참고 상태를 쓴다. 요청을 더 보내지 않는다.
  function applyAuthSummary() {
    const id = owner();
    if (!id || selectedOwner !== id) return false;
    const data = window.PadiemAuthStatusRead?.last?.()?.data;
    const summary = data?.authenticated === true ? data.account_skill_reference : null;
    if (!summary || typeof summary.auto_reference_enabled !== "boolean"
        || typeof summary.has_saved_skills !== "boolean") return false;
    const email = data.user && typeof data.user.email === "string"
      ? data.user.email.trim() : "";
    if (email && email !== id) return false;
    allowReference = summary.auto_reference_enabled;
    hasSavedSkills = summary.has_saved_skills;
    loaded = true;
    return true;
  }
  function syncOwner() {
    const id = owner();
    if (id !== selectedOwner) {
      selectedOwner = id;
      ownerEpoch += 1;
      loaded = false;
      allowReference = false;
      hasSavedSkills = null;
      loading = null;
      updating = false;
      if (id) applyAuthSummary();
    }
    return id;
  }
  function enabled() {
    return Boolean(syncOwner() && loaded && allowReference);
  }
  function paintSettings() {
    const signedIn = Boolean(syncOwner());
    if (root) root.hidden = !signedIn;
    if (toggle) {
      toggle.setAttribute("aria-checked", String(signedIn && enabled()));
      toggle.disabled = !signedIn || !loaded || updating;
    }
    if (note) note.textContent = t(
      signedIn && !loaded ? "skill-auto-unavailable" : "skill-auto-local-setting",
    );
  }
  async function refreshSetting(options) {
    const force = Boolean(options && options.force);
    const id = syncOwner();
    if (!id) { paintSettings(); return false; }
    if (!force && loaded) return enabled();
    if (loading) return loading;
    const epoch = ownerEpoch;
    const pending = (async () => {
      try {
        const response = await fetch(SETTINGS_API + "?view=preferences", {
          credentials: "same-origin", cache: "no-store",
          headers: { Accept: "application/json" },
        });
        const data = await response.json().catch(() => null);
        if (!response.ok || data?.ok !== true
            || typeof data.auto_reference_enabled !== "boolean") {
          return loaded ? enabled() : false;
        }
        if (syncOwner() !== id || ownerEpoch !== epoch) return false;
        allowReference = data.auto_reference_enabled;
        if (typeof data.has_saved_skills === "boolean") hasSavedSkills = data.has_saved_skills;
        loaded = true;
        return enabled();
      } catch (_) {
        return loaded ? enabled() : false; // Unknown preference never grants automatic use.
      } finally {
        if (selectedOwner === id && ownerEpoch === epoch) {
          loading = null;
          paintSettings();
        }
      }
    })();
    loading = pending;
    return pending;
  }
  async function setEnabled(value) {
    if (typeof value !== "boolean" || !syncOwner()) return false;
    if (!loaded) await refreshSetting();
    const id = selectedOwner;
    if (!loaded || id !== owner() || updating) return false;
    updating = true;
    paintSettings();
    try {
      const response = await fetch(SETTINGS_API, {
        method: "PATCH", credentials: "same-origin", cache: "no-store",
        headers: { Accept: "application/json", "Content-Type": "application/json" },
        body: JSON.stringify({ auto_reference_enabled: value }),
      });
      const data = await response.json().catch(() => null);
      if (!response.ok || data?.ok !== true
          || data.auto_reference_enabled !== value || syncOwner() !== id) {
        return false;
      }
      ownerEpoch += 1;
      loading = null;
      allowReference = value;
      if (typeof data.has_saved_skills === "boolean") hasSavedSkills = data.has_saved_skills;
      loaded = true;
      window.dispatchEvent(new CustomEvent("padiem:skill-auto-change"));
      return true;
    } catch (_) {
      return false;
    } finally {
      if (selectedOwner === id) {
        updating = false;
        paintSettings();
      }
    }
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
    if (context?.accountSkillOff || signal?.aborted) return skip();
    const id = syncOwner();
    if (!id) return skip();
    const epoch = ownerEpoch;
    if (!loaded) {
      // 한 번도 못 읽은 계정만 지금처럼 설정을 먼저 기다린다.
      const setting = refreshSetting(), untilStopped = signal && window.PadiemAuthStatusRead?.untilStopped;
      const usable = await (untilStopped ? untilStopped(setting, signal, () => { loading = null; }) : setting);
      if (!usable || signal?.aborted) return skip();
      if (owner() !== id || ownerEpoch !== epoch) return skip();
    }
    if (!allowReference || hasSavedSkills === false) return skip();
    const currentOwner = id;
    const latest = [...(Array.isArray(messages) ? messages : [])].reverse()
      .find(item => item?.role === "user" && typeof item.content === "string");
    if (!currentOwner || !latest?.content?.trim()) return skip();
    let result;
    try {
      const url = "/api/claw/skills?query=" + encodeURIComponent(latest.content);
      const response = await fetch(url, {
        credentials: "same-origin", cache: "no-store",
        headers: { Accept: "application/json" }, signal,
      });
      result = await response.json().catch(() => null);
      if (!response.ok || result?.ok !== true) return skip();
    } catch (_) {
      return skip();
    }
    if (signal?.aborted || owner() !== currentOwner || ownerEpoch !== epoch) return skip();
    if (typeof result.auto_reference_enabled === "boolean"
        || typeof result.has_saved_skills === "boolean") {
      allowReference = typeof result.auto_reference_enabled === "boolean"
        ? result.auto_reference_enabled : allowReference;
      hasSavedSkills = typeof result.has_saved_skills === "boolean"
        ? result.has_saved_skills : hasSavedSkills;
      loaded = true;
      paintSettings();
    }
    if (!enabled()) return skip();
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

  function syncFromAuth() {
    syncOwner();
    if (selectedOwner) applyAuthSummary();
    paintSettings();
  }
  function dropPreRead() {
    ownerEpoch += 1;
    loaded = false;
    allowReference = false;
    hasSavedSkills = null;
    loading = null;
  }
  function refreshAfterSkillChange() {
    if (!syncOwner()) { paintSettings(); return; }
    dropPreRead();
    paintSettings();
    void refreshSetting({ force: true });
  }
  function onAccountChanged() {
    // 계정이 바뀌면 미리 읽은 값과 앞 계정의 늦은 답을 버린다.
    syncOwner();
    dropPreRead();
    syncFromAuth();
    if (selectedOwner && !loaded) void refreshSetting({ force: true });
  }
  function refreshWhenVisible() {
    if (document.visibilityState !== "visible") return;
    const id = syncOwner();
    if (!id || loading) return;
    // 질문은 이 읽기를 기다리지 않는다. 실패하면 전에 읽은 값을 그대로 쓴다.
    void refreshSetting({ force: true });
  }
  function updateLocale() {
    document.querySelectorAll("[data-skill-locale]").forEach(node => {
      node.textContent = t(node.dataset.skillLocale);
    });
    paintSettings();
  }
  toggle?.addEventListener("click", () => { void setEnabled(!enabled()); });
  document.getElementById("settingsButton")?.addEventListener("click", () => {
    void refreshSetting({ force: true }); // 설정 화면을 열 때 최신 값을 읽는다.
  });
  window.addEventListener("padiem:auth-state", syncFromAuth);
  window.addEventListener("padiem:account-changed", onAccountChanged);
  window.addEventListener("padiem:skill-saved", refreshAfterSkillChange);
  window.addEventListener("padiem:account-skill-changed", refreshAfterSkillChange);
  document.addEventListener?.("visibilitychange", refreshWhenVisible);
  window.addEventListener("padiem:localechange", updateLocale);
  updateLocale();
  syncFromAuth();
  window.PadiemSkillReference = Object.freeze({
    enabled, setEnabled, refreshSetting, prepareTurn, renderUsed,
  });
})();
