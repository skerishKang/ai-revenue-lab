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
    const text = english()
      ? `${name} grade. Tuned for complex tasks and everyday work.`
      : `${name} 등급이에요. 복잡한 작업과 일상 업무에 맞춰 자동으로 골라요.`;
    banner.textContent = text;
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
      model.replaceChildren(...data.models.map((item, index) => {
        const fullLabel = index === 0 ? item.label + " (등급 기본)" : item.label;
        const option = new Option(shortModelLabel(item.label, index === 0), index === 0 ? "" : item.ref);
        option.dataset.fullLabel = fullLabel;
        option.dataset.shortLabel = option.textContent;
        option.title = fullLabel;
        return option;
      }));
      syncModelTooltip();
      model.value = data.models[0].ref === selection?.model ? "" : selection?.model || "";
      length.min = policy.input_default ?? "";
      length.max = policy.input_max ?? "";
      length.value = selection?.input_chars ?? policy.input_default ?? "";
      $("conversationInputRange").textContent = policy.input_max === null ? ""
        : policy.input_default?.toLocaleString("ko-KR") + "–" + policy.input_max?.toLocaleString("ko-KR") + "자";
      setHidden(model, data.models.length < 2);
      setHidden(length, policy.input_default === null || policy.input_max <= policy.input_default);
    } else {
      model.disabled = true;
      length.disabled = true;
    }
    const choices = policy.depth_choices || [];
    depth.replaceChildren(...choices.map((choice) => new Option(depthLabels[choice] || choice, choice)));
    const wantedDepth = selection?.depth || policy.depth_default || choices[0] || "";
    if (wantedDepth && !choices.includes(wantedDepth)) {
      depth.appendChild(new Option(depthLabels[wantedDepth] || wantedDepth, wantedDepth));
    }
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

  async function refresh({ preserveDraft = false } = {}) {
    const ticket = ++fetchGeneration;
    const cid = currentId(), tier = currentTier();
    if (custom() || window.PadiemAuthSession?.get?.()?.authenticated !== true) {
      data = selection = null;
      display();
      return;
    }
    await saveQueue;
    try {
      const response = await fetch(url(tier, cid), { credentials: "same-origin", cache: "no-store" });
      if (!response.ok) throw new Error("conversation_options_unavailable");
      const next = await response.json();
      if (ticket !== fetchGeneration || currentTier() !== tier || currentId() !== cid) return;
      data = next;
      const draftPolicy = selectedPolicy();
      const matches = draftPolicy && selection?.basis === draftPolicy.basis;
      selection = preserveDraft && !cid && matches && selection?.tier === tier ? selection : next.selection;
      display();
    } catch {
      if (ticket !== fetchGeneration) return;
      data = selection = null;
      display();
    }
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
    data = selection = null;
    error.hidden = true;
    display();
    void refresh();
  });
  window.addEventListener("padiem:auth-state", () => {
    data = selection = null;
    error.hidden = true;
    display();
    void refresh();
  });
  window.addEventListener("padiem:tierchange", () => {
    data = selection = null;
    display();
    void refresh();
  });
  window.addEventListener("padiem:capabilitychange", () => {
    placeByokSection();
    if (custom() === customActive) return;
    customActive = custom();
    void refresh({ preserveDraft: true });
  });
  window.addEventListener("focus", () => void refresh({ preserveDraft: true }));
  window.addEventListener("padiem:gradechange", syncGradeBanner);
  window.addEventListener("padiem:admin-presence", syncGradeBanner);
  if (typeof window.addEventListener === "function") {
    window.addEventListener("padiem:open-byok-settings", openByokSettings);
  }

  window.PadiemConversationOptions = Object.freeze({
    addToRequest(payload, contextSnapshot) {
      contextSnapshot.conversationOptionsDraft = null;
      if (!data?.models?.length || !selection || selection.tier !== payload.tier || payload.custom || custom()) return;
      if (contextSnapshot.conversationId !== currentId()) return;
      // #9653: send the depth the picker shows, concretely. The selection
      // may still carry a null-for-default depth (older stored value); the
      // visible select value is what the user sees and what must be applied.
      const shownDepth = depth?.value || "";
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
      void refresh({ preserveDraft: true });
    },
    syncBanner: syncGradeBanner,
  });
  void refresh();
})();
