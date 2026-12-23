/* Per-conversation preferences for the shared Chat and Claw composer.
 * #9569: 입력창 칩은 등급 칩 하나뿐이다. 등급 패널(#modePresentationPanel)
 * 맨 위에 내 등급 표시(고르는 것 아님)가 있고 생각 깊이를 고른다. 회원
 * 메뉴에는 모델 고르기와 입력 길이가 들어가지 않고, 서버도 회원 세션에
 * 모델 이름·참조를 보내지 않는다(show_models). 관리자 세션의 같은 메뉴에
 * "모델 고르기 >"와 입력 길이가 더 있다. 대화별 저장 방식은 그대로다. */
(() => {
  "use strict";

  const root = document.getElementById("conversationModelOptions");
  if (!root) return;
  const $ = (id) => document.getElementById(id);
  const model = $("conversationModel");
  const depth = $("conversationDepth");
  const length = $("conversationInputLength");
  const notice = $("conversationOptionsNotice");
  const error = $("conversationOptionsStatus");
  const modelField = root.querySelector("[data-conversation-model-field]");
  const lengthField = root.querySelector("[data-conversation-length-field]");
  const chipDepth = $("conversationChipDepth");
  const tierPill = document.querySelector(".composer-tier-trigger");
  const english = () => document.documentElement.lang === "en";
  const depthLabels = { off: "끔", normal: "보통", deep: "깊게" };
  const gradeNames = {
    ko: { free: "Padiem Free", plus: "Padiem Plus", pro: "Padiem Pro", max: "Padiem Max", admin: "관리자" },
    en: { free: "Padiem Free", plus: "Padiem Plus", pro: "Padiem Pro", max: "Padiem Max", admin: "Admin" },
  };
  const currentId = () => window.PadiemChatConversationState?.getConversationId?.() || null;
  const currentTier = () => window.PadiemTierSelection?.get?.() || "free";
  const custom = () => Boolean(window.PadiemCustomSelection?.get?.());
  let data;
  let selection;
  let fetchGeneration = 0;
  let loadedKey = "";
  let optionsRead = null;
  let saveQueue = Promise.resolve();
  let customActive = custom();

  function url(tier, cid) {
    const query = new URLSearchParams({ tier });
    if (cid) query.set("conversation_id", cid);
    return "/api/chat/conversation-options?" + query;
  }

  function selectedPolicy() {
    return data?.models?.find((row) => row.ref && selection?.model && row.ref === selection.model)
      || data?.models?.[0];
  }

  function showModels() {
    return data?.show_models === true;
  }

  function depthName(value) {
    return depthLabels[value] || value || "";
  }

  function syncChip() {
    if (!chipDepth) return;
    const policy = selectedPolicy();
    const value = depth.value || selection?.depth || policy?.depth_default || "";
    const name = depthName(value);
    chipDepth.textContent = name;
    chipDepth.hidden = !name;
    if (tierPill) {
      const grade = currentTier();
      const label = gradeNames[english() ? "en" : "ko"][grade] || grade;
      tierPill.setAttribute("aria-label", name ? `${label} · ${name}` : label);
    }
  }

  // Pill label composition shared with product-capabilities: a verified
  // administrator on a member tier reads role + short grade, never grade alone.
  window.PadiemTierPillLabel = Object.freeze({
    compose(selectedTier) {
      const label = gradeNames[english() ? "en" : "ko"][selectedTier] || "";
      if (selectedTier === "admin" || window.PadiemTierSelection?.isAdministrator?.() !== true) return label;
      const short = { free: "Free", plus: "Plus", pro: "Pro", max: "Max" }[selectedTier] || selectedTier;
      return short === "Max" ? (english() ? "Admin" : "관리자") : `${english() ? "Admin" : "관리자"} → ${short}`;
    },
  });

  function setHidden(control, hidden) {
    const label = control.closest("label");
    if (label) label.hidden = hidden;
    control.disabled = hidden;
  }

  function openByokSettings() {
    window.PadiemTierSelection?.close?.();
    const dialog = document.getElementById("settingsDialog");
    if (dialog && !dialog.open) {
      if (typeof dialog.showModal === "function") dialog.showModal();
      else dialog.setAttribute("open", "");
      window.dispatchEvent(new CustomEvent("padiem:settings-open"));
    }
    const section = document.getElementById("byokSettingsSection");
    if (section) section.scrollIntoView({ block: "start" });
    document.getElementById("modeCustomTitle")?.focus({ preventScroll: true });
  }

  // The BYOK form lives in the settings window; the popover keeps one link.
  let byokObserver = null;
  function placeByokSection() {
    const host = document.getElementById("byokSettingsHost");
    const section = document.querySelector("section.mode-custom-section");
    if (host && section && section.parentElement !== host) host.appendChild(section);
    const panel = document.getElementById("modePresentationPanel");
    if (!panel) return;
    let link = panel.querySelector("#modeByokSettingsLink");
    if (!link) {
      link = document.createElement("button");
      link.type = "button";
      link.className = "mode-byok-settings-link";
      link.style.color = "var(--accent-strong)";
      link.style.minHeight = "44px";
      link.style.display = "inline-flex";
      link.style.alignItems = "center";
      link.style.gap = "6px";
      link.id = "modeByokSettingsLink";
      link.dataset.byokSettingsLink = "true";
      link.addEventListener("click", openByokSettings);
      const icon = document.createElement("span");
      icon.setAttribute("aria-hidden", "true");
      const svgNs = "http://www.w3.org/2000/svg";
      const svg = document.createElementNS(svgNs, "svg");
      svg.setAttribute("width", "14");
      svg.setAttribute("height", "14");
      svg.setAttribute("viewBox", "0 0 24 24");
      svg.setAttribute("fill", "none");
      svg.setAttribute("stroke", "currentColor");
      svg.setAttribute("stroke-width", "2");
      svg.setAttribute("stroke-linecap", "round");
      svg.setAttribute("stroke-linejoin", "round");
      const keyPath = document.createElementNS(svgNs, "path");
      keyPath.setAttribute("d", "M2 18v3c0 .6.4 1 1 1h4v-3h3v-3h2l1.4-1.4a6.5 6.5 0 1 0-4-4Z");
      const keyDot = document.createElementNS(svgNs, "circle");
      keyDot.setAttribute("cx", "16.5");
      keyDot.setAttribute("cy", "7.5");
      keyDot.setAttribute("r", ".5");
      keyDot.setAttribute("fill", "currentColor");
      svg.append(keyPath, keyDot);
      icon.append(svg);
      const label = document.createElement("span");
      label.className = "mode-byok-settings-label";
      link.append(icon, label);
      const truth = panel.querySelector("[data-mode-truth]");
      if (truth) truth.after(link); else panel.appendChild(link);
    }
    // #9637: without a saved key the popover shows only the settings line.
    const hasKey = window.PadiemCustomSelection?.hasCredential?.() === true;
    const label = link.querySelector(".mode-byok-settings-label");
    if (label) label.textContent = hasKey
      ? (english() ? "My API key (BYOK) in Settings →" : "내 API 키(BYOK) 설정 →")
      : (english() ? "Register your API key in Settings →" : "설정에서 키 등록 →");
    if (host && section && section.parentElement === host && panel.querySelector("#modeByokSettingsLink")) {
      byokObserver?.disconnect();
    }
  }

  if (typeof MutationObserver === "function" && document.body) {
    byokObserver = new MutationObserver(() => placeByokSection());
    byokObserver.observe(document.body, { childList: true, subtree: true });
  }

  function place() {
    const tierPanel = document.getElementById("modePresentationPanel");
    if (tierPanel) {
      // #9601 follow-up: options sit right under the grade list (title →
      // grade → model/depth → notice), never above the list.
      const list = tierPanel.querySelector(".mode-option-list");
      if (list) {
        if (root.parentElement !== tierPanel) list.after(root);
        else if (list.nextElementSibling !== root) list.after(root);
      } else if (root.parentElement !== tierPanel) tierPanel.appendChild(root);
    }
    placeByokSection();
  }

  function syncGradeBanner() {
    const panel = document.getElementById("modePresentationPanel");
    if (!panel) return;
    let banner = panel.querySelector("[data-my-grade]");
    if (!banner) {
      banner = document.createElement("div");
      banner.className = "mode-my-grade";
      banner.dataset.myGrade = "true";
      banner.setAttribute("role", "note");
      panel.prepend(banner);
    }
    const grade = currentTier();
    const names = gradeNames[english() ? "en" : "ko"];
    const name = names[grade] || grade;
    const administrator = window.PadiemTierSelection?.isAdministrator?.() === true;
    // #9601 follow-up: administrators are shown as administrators only (never
    // a member grade), in two lines. Members keep the grade wording.
    if (administrator) {
      banner.replaceChildren(
        document.createTextNode(english() ? "Administrator." : "관리자예요."),
        document.createElement("br"),
        document.createTextNode(english()
          ? "You can choose any registered model and thinking depth."
          : "등록된 모든 모델과 생각 깊이를 고를 수 있어요."),
      );
      return;
    }
    // #10292: one line says the name is a plan grade (how much you can use),
    // never a model or provider name; the grade name itself stays as it is.
    const key = "tier-my-grade";
    const localized = window.__padiemLocale?.text?.(key, { name });
    banner.textContent = localized && localized !== key
      ? localized
      : (english()
        ? `${name} is your grade. It is the plan grade that sets how much you can use.`
        : `${name} 등급이에요. 쓸 수 있는 양이 정해진 요금 등급이에요.`);
  }

  // #9814 후속(#9660): 늦은 응답으로 다시 그릴 때 선택지 목록이 같으면 기존
  // option 요소를 그대로 둔다. 새로 만들면 펼쳐진 드롭다운과 확장된 라벨이
  // 풀린다. 목록이 실제로 바뀔 때만 항목을 재사용하며 순서를 맞춘다.
  function reconcileOptions(select, entries) {
    const current = [...select.options];
    const same = current.length === entries.length && entries.every((entry, index) => {
      const option = current[index];
      return option.value === entry.value
        && (option.dataset.fullLabel || "") === (entry.fullLabel || "")
        && (option.dataset.shortLabel || "") === (entry.shortLabel || "")
        && (entry.fullLabel !== undefined || entry.shortLabel !== undefined
          || option.textContent === entry.label);
    });
    if (same) return;
    const byValue = new Map();
    for (const option of current) {
      if (!byValue.has(option.value)) byValue.set(option.value, option);
    }
    const next = entries.map((entry) => {
      let option = byValue.get(entry.value);
      if (option) byValue.delete(entry.value);
      else option = new Option(entry.label, entry.value);
      option.textContent = entry.label;
      if (entry.fullLabel !== undefined) option.dataset.fullLabel = entry.fullLabel;
      if (entry.shortLabel !== undefined) option.dataset.shortLabel = entry.shortLabel;
      if (entry.title !== undefined) option.title = entry.title;
      return option;
    });
    const keep = new Set(next);
    for (const option of [...select.options]) {
      if (!keep.has(option)) option.remove();
    }
    for (const option of next) select.appendChild(option);
  }

  function display() {
    const policy = selectedPolicy();
    syncGradeBanner();
    if (!policy || custom()) {
      root.hidden = true;
      place();
      syncChip();
      return;
    }
    const adminMenu = showModels();
    // 모델 고르기와 입력 길이는 관리자 메뉴에서만 보인다. 회원 세션은
    // 서버가 이름·참조·길이 범위를 보내지 않으므로 칸 자체가 없다.
    if (modelField) modelField.hidden = !adminMenu;
    if (lengthField) lengthField.hidden = !adminMenu;
    if (adminMenu) {
      reconcileOptions(model, data.models.map((item, index) => {
        const fullLabel = index === 0 ? item.label + " (등급 기본)" : item.label;
        const shortLabel = shortModelLabel(item.label, index === 0);
        return {
          value: index === 0 ? "" : item.ref,
          label: shortLabel,
          fullLabel,
          shortLabel,
          title: fullLabel,
        };
      }));
      syncModelTooltip();
      model.value = data.models[0].ref === selection?.model ? "" : selection?.model || "";
      length.min = policy.input_default ?? "";
      length.max = policy.input_max ?? "";
      if (document.activeElement !== length) {
        length.value = selection?.input_chars ?? policy.input_default ?? "";
      }
      $("conversationInputRange").textContent = policy.input_max === null ? ""
        : policy.input_default?.toLocaleString("ko-KR") + "–" + policy.input_max?.toLocaleString("ko-KR") + "자";
      setHidden(model, data.models.length < 2);
      setHidden(length, policy.input_default === null || policy.input_max <= policy.input_default);
    } else {
      model.disabled = true;
      length.disabled = true;
    }
    const choices = policy.depth_choices || [];
    const wantedDepth = selection?.depth || policy.depth_default || choices[0] || "";
    const depthEntries = choices.map((choice) => ({
      value: choice, label: depthLabels[choice] || choice,
    }));
    if (wantedDepth && !choices.includes(wantedDepth)) {
      depthEntries.push({ value: wantedDepth, label: depthLabels[wantedDepth] || wantedDepth });
    }
    reconcileOptions(depth, depthEntries);
    depth.value = wantedDepth;
    const synthesizedDepth = wantedDepth !== "" && !choices.includes(wantedDepth);
    setHidden(depth, depth.options.length === 0
      || (choices.length < 2 && !adminMenu && !synthesizedDepth));
    const depthUnsupported = $("conversationDepthUnsupported");
    if (depthUnsupported) {
      depthUnsupported.hidden = depth.options.length !== 0;
      depthUnsupported.textContent = english()
        ? "This model does not support thinking depth control."
        : "이 모델은 생각 깊이를 고를 수 없어요.";
    }
    root.hidden = depth.disabled && error.hidden && (!adminMenu || (model.disabled && length.disabled)) && depth.options.length !== 0;
    updateNotice();
    syncChip();
    place();
  }

  function updateNotice() {
    const policy = selectedPolicy();
    if (!policy) { notice.hidden = true; return; }
    const deepNotice = !depth.disabled && depth.value === "deep" && policy.depth_default !== "deep";
    const lengthNotice = showModels() && !length.disabled && length.valueAsNumber > policy.input_default;
    notice.hidden = !deepNotice && !lengthNotice;
  }

  async function refresh({ preserveDraft = false, force = false } = {}) {
    const cid = currentId(), tier = currentTier();
    const key = tier + "|" + (cid || "");
    if (custom() || window.PadiemAuthSession?.get?.()?.authenticated !== true) {
      data = selection = null;
      loadedKey = "";
      display();
      return;
    }
    // #261223: the same owner-scoped address on one screen load shares one
    // answer. A conversation reset announces the same (tier, no-id) pair that
    // boot already answered, so do not open a second read for it; a new
    // conversation id still reads its own options.
    if (!force && data && selection && loadedKey === key) {
      if (preserveDraft) display();
      return;
    }
    if (!force && optionsRead && optionsRead.key === key) {
      await optionsRead.promise;
      return;
    }
    const ticket = ++fetchGeneration;
    const run = (async () => {
      await saveQueue;
      if (ticket !== fetchGeneration) return;
      try {
        const response = await fetch(url(tier, cid), { credentials: "same-origin", cache: "no-store" });
        if (!response.ok) throw new Error("conversation_options_unavailable");
        const next = await response.json();
        if (ticket !== fetchGeneration || currentTier() !== tier || currentId() !== cid) return;
        data = next;
        loadedKey = key;
        const draftPolicy = selectedPolicy();
        const matches = draftPolicy && selection?.basis === draftPolicy.basis;
        // #9814 후속: 같은 계정·같은 권한 재확인에서는 저장 안 한 선택(생각
        // 깊이·등급 선택)을 지우지 않는다. 저장 중인 PUT은 위 saveQueue 대기로
        // 끝난 뒤라, 서버가 돌려준 선택으로 덮을 필요가 없다.
        selection = preserveDraft && matches && selection?.tier === tier ? selection : next.selection;
        display();
      } catch {
        if (ticket !== fetchGeneration) return;
        data = selection = null;
        loadedKey = "";
        display();
      }
    })();
    const shared = run.finally(() => {
      if (optionsRead && optionsRead.promise === shared) optionsRead = null;
    });
    optionsRead = { key, promise: shared };
    return shared;
  }

  function persist(cid, chosen) {
    if (!cid || !chosen) return;
    saveQueue = saveQueue.then(async () => {
      try {
        const response = await fetch(url(chosen.tier, cid), {
          method: "PUT",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(chosen),
        });
        if (!response.ok) throw new Error("conversation_options_save_failed");
        const next = await response.json();
        if (currentId() === cid && currentTier() === chosen.tier && selection === chosen) {
          error.hidden = true;
          data = next;
          selection = next.selection;
          display();
        }
      } catch {
        if (currentId() === cid && currentTier() === chosen.tier && (!selection || selection === chosen)) {
          error.textContent = "이 대화의 옵션을 저장하지 못했어요. 다시 선택해 주세요.";
          error.hidden = false;
        }
      }
    });
  }

  function change(patch) {
    selection = { ...selection, tier: currentTier(), ...patch };
    display();
    persist(currentId(), selection);
  }

  // #9637: closed select shows the short name (provider mark stays in the
  // open list); the full name rides along as the select tooltip.
  function shortModelLabel(label, isDefault) {
    const base = String(label || "").replace(/\s*\([^)]*\)\s*$/, "").trim();
    return isDefault ? `${base} (기본)` : base;
  }
  function setModelOptionsExpanded(expanded) {
    [...model.options].forEach((option) => {
      option.textContent = expanded
        ? option.dataset.fullLabel || option.textContent
        : option.dataset.shortLabel || option.textContent;
    });
  }
  function syncModelTooltip() {
    const selected = model.options[model.selectedIndex];
    model.title = selected?.dataset.fullLabel || "";
  }

  if (model) {
    model.addEventListener("focus", () => setModelOptionsExpanded(true));
    model.addEventListener("blur", () => setModelOptionsExpanded(false));
    model.addEventListener("change", () => {
      setModelOptionsExpanded(false);
      const policy = data.models.find((row) => row.ref === model.value) || data.models[0];
      change({ model: model.value || null, basis: policy.basis, depth: null, input_chars: null });
      syncModelTooltip();
    });
  }
  depth.addEventListener("change", () => change({ depth: depth.value || null }));
  length.addEventListener("input", updateNotice);
  length.addEventListener("change", () => {
    change({ input_chars: length.validity.valid && Number.isSafeInteger(length.valueAsNumber) ? length.valueAsNumber : null });
  });
  window.addEventListener("padiem:conversation-state", () => {
    const key = currentTier() + "|" + (currentId() || "");
    if (!data || !selection || loadedKey !== key) data = selection = null;
    error.hidden = true;
    display();
    void refresh();
  });
  // #9814 후속(#9548): 인증 재확인이 같은 계정·같은 권한을 확인한 것이면
  // 선택을 지우지 않는다. 지우면 패널이 숨었다 다시 그려져 펼침과 스크롤
  // 위치가 풀리고, 저장 안 한 생각 깊이도 기본값으로 돌아간다. 계정이나
  // 권한(등급·관리자 여부)이 실제로 바뀔 때만 기본값으로 되돌린다.
  function authSnapshot() {
    const session = window.PadiemAuthSession?.get?.();
    if (!session) return null;
    const administrator = window.PadiemTierSelection?.isAdministrator?.() === true;
    return [
      session.ownerKey || "",
      session.authenticated === true ? "in" : "out",
      administrator ? "admin" : "member",
      currentTier(),
    ].join("|");
  }
  let authIdentity = authSnapshot();
  window.addEventListener("padiem:auth-state", () => {
    const nextIdentity = authSnapshot();
    if (authIdentity !== null && nextIdentity === authIdentity) {
      void refresh({ preserveDraft: true, force: true });
      return;
    }
    authIdentity = nextIdentity;
    data = selection = null;
    loadedKey = "";
    error.hidden = true;
    display();
    void refresh();
  });
  window.addEventListener("padiem:tierchange", () => {
    authIdentity = authSnapshot();
    data = selection = null;
    loadedKey = "";
    display();
    void refresh({ force: true });
  });
  window.addEventListener("padiem:capabilitychange", () => {
    placeByokSection();
    if (custom() === customActive) return;
    customActive = custom();
    void refresh({ preserveDraft: true });
  });
  window.addEventListener("focus", () => void refresh({ preserveDraft: true, force: true }));
  window.addEventListener("padiem:gradechange", syncGradeBanner);
  window.addEventListener("padiem:admin-presence", syncGradeBanner);
  window.addEventListener("padiem:localechange", syncGradeBanner);
  if (typeof window.addEventListener === "function") {
    window.addEventListener("padiem:open-byok-settings", openByokSettings);
  }

  window.PadiemConversationOptions = Object.freeze({
    addToRequest(payload, contextSnapshot) {
      contextSnapshot.conversationOptionsDraft = null;
      if (!data?.models?.length || !selection || payload.custom || custom()) return;
      if (contextSnapshot.conversationId !== currentId()) return;
      // #9653: send the depth the picker shows, concretely. The selection
      // may still carry a null-for-default depth (older stored value); the
      // visible select value is what the user sees and what must be applied.
      const shownDepth = depth?.value || "";
      if (selection.tier !== payload.tier) {
        // The picker display follows the server-resolved grade, which can
        // carry a different tier name than the pill in the payload. Skipping
        // the attach here drops conversation_options entirely: on an
        // existing conversation the server falls back to the stored
        // selection (which is what is shown), but a NEW conversation has
        // nothing stored, so the shown depth would never be sent or saved
        // and the turn would silently apply the grade default instead.
        // Send the shown depth concretely and let the server resolve it
        // against the effective grade row, exactly as it already does for
        // a picked tier name that differs from the effective grade.
        if (contextSnapshot.conversationId || !shownDepth) return;
        const mismatchSelection = { tier: payload.tier, depth: shownDepth };
        payload.conversation_options = { ...mismatchSelection };
        contextSnapshot.conversationOptionsDraft = mismatchSelection;
        return;
      }
      if (shownDepth) selection = { ...selection, depth: shownDepth };
      payload.conversation_options = { ...selection };
      if (!contextSnapshot.conversationId) contextSnapshot.conversationOptionsDraft = selection;
    },
    saveForNewConversation(cid, contextSnapshot) {
      if (typeof cid !== "string" || !cid) return;
      const draft = contextSnapshot.conversationOptionsDraft;
      if (!draft) return;
      contextSnapshot.conversationOptionsDraft = null;
      persist(cid, draft);
    },
    afterTurn() {
      void refresh({ preserveDraft: true, force: true });
    },
    preparePanel() {
      // The options can load before the panel exists. Mount the existing
      // controls before the open path moves keyboard focus into the panel.
      place();
      syncGradeBanner();
    },
  });
  void refresh();
})();
