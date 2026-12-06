/* Per-conversation preferences for the shared Chat and Claw composer. */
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
  // #9556: 모델 고르기 칩과 팝오버. 등급 칩 옆에 같은 칩 모양으로 붙고,
  // 누르면 열린 메뉴 안에서 모델·생각 깊이·입력 길이를 고른다.
  const trigger = $("conversationModelTrigger");
  const triggerLabel = $("conversationModelTriggerLabel");
  const panel = $("conversationModelPanel");
  // 폰(620px 이하)은 자리가 좁아 칩을 하나만 둔다: 모델 고르기 칸을 등급
  // 패널(#modePresentationPanel)로 옮겨 한 메뉴에서 등급·모델·생각 깊이를
  // 고르게 한다. 자리는 옮길 뿐 저장 방식·서버 API는 그대로다.
  const phone = window.matchMedia("(max-width: 620px)");
  const currentId = () => window.PadiemChatConversationState?.getConversationId?.() || null;
  const currentTier = () => window.PadiemTierSelection?.get?.() || "free";
  const custom = () => Boolean(window.PadiemCustomSelection?.get?.());
  const labels = { off: "끔", normal: "보통", deep: "깊게" };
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
    return data?.models?.find((row) => row.ref && row.ref === selection?.model) || data?.models?.[0];
  }

  function setHidden(control, hidden) {
    control.closest("label").hidden = hidden;
    control.disabled = hidden;
  }

  function place() {
    if (!panel) return;
    const tierPanel = document.getElementById("modePresentationPanel");
    if (phone.matches && tierPanel) {
      if (root.parentElement !== tierPanel) {
        // 등급 목록 바로 뒤에 붙여 한 메뉴 위쪽에서 등급·모델·생각 깊이가
        // 함께 보이게 한다(맨 뒤에 붙으면 스크롤을 넘겨야 한다).
        const list = tierPanel.querySelector(".mode-option-list");
        if (list) list.after(root); else tierPanel.appendChild(root);
      }
    } else if (root.parentElement !== panel) {
      panel.appendChild(root);
    }
    if (trigger) trigger.hidden = Boolean(phone.matches) || root.hidden;
  }

  function syncTrigger() {
    if (!trigger || !triggerLabel) return;
    const policy = selectedPolicy();
    const chosen = selection?.model
      ? data?.models?.find((row) => row.ref === selection.model)
      : data?.models?.[0];
    const name = chosen ? chosen.label : (policy ? policy.label : "");
    triggerLabel.textContent = name;
    trigger.hidden = Boolean(phone.matches) || root.hidden;
  }

  function closePanel({ restoreFocus = false } = {}) {
    if (!panel || panel.hidden) return;
    panel.hidden = true;
    if (trigger) trigger.setAttribute("aria-expanded", "false");
    if (restoreFocus) trigger.focus();
  }

  function openPanel() {
    if (!panel || root.hidden) return;
    place();
    panel.hidden = false;
    if (trigger) trigger.setAttribute("aria-expanded", "true");
    const first = panel.querySelector("select:not(:disabled), input:not(:disabled)");
    if (first) first.focus();
  }

  if (trigger && panel) {
    trigger.addEventListener("click", () => {
      if (panel.hidden) openPanel(); else closePanel({ restoreFocus: true });
    });
    trigger.addEventListener("keydown", (event) => {
      if (event.key === "Escape") closePanel({ restoreFocus: true });
    });
    panel.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        closePanel({ restoreFocus: true });
      }
    });
    document.addEventListener("pointerdown", (event) => {
      if (!panel || panel.hidden) return;
      if (panel.contains(event.target) || trigger.contains(event.target)) return;
      closePanel();
    });
    if (typeof phone.addEventListener === "function") {
      phone.addEventListener("change", () => {
        place();
        closePanel();
        display();
      });
    }
  }

  function display() {
    const policy = selectedPolicy();
    if (!policy || custom()) {
      root.hidden = true;
      place();
      return;
    }
    model.replaceChildren(...data.models.map((item, index) =>
      new Option(index === 0 ? item.label + " (등급 기본)" : item.label, index === 0 ? "" : item.ref)));
    model.value = data.models[0].ref === selection?.model ? "" : selection?.model || "";
    depth.replaceChildren(...policy.depth_choices.map((choice) => new Option(labels[choice], choice)));
    depth.value = selection?.depth || policy.depth_default || "";
    length.min = policy.input_default ?? "";
    length.max = policy.input_max ?? "";
    length.value = selection?.input_chars ?? policy.input_default ?? "";
    $("conversationInputRange").textContent = policy.input_max === null ? ""
      : policy.input_default?.toLocaleString("ko-KR") + "–" + policy.input_max?.toLocaleString("ko-KR") + "자";

    setHidden(model, data.models.length < 2);
    setHidden(depth, policy.depth_choices.length < 2);
    setHidden(length, policy.input_default === null || policy.input_max <= policy.input_default);
    root.hidden = model.disabled && depth.disabled && length.disabled && error.hidden;
    if (root.hidden) closePanel();
    updateNotice();
    syncTrigger();
    place();
  }

  function updateNotice() {
    const policy = selectedPolicy();
    notice.hidden = (!policy || depth.disabled || depth.value !== "deep" || policy.depth_default === "deep")
      && (length.disabled || length.valueAsNumber <= policy?.input_default);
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

  model.addEventListener("change", () => {
    const policy = data.models.find((row) => row.ref === model.value) || data.models[0];
    change({ model: model.value || null, basis: policy.basis, depth: null, input_chars: null });
  });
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
    if (custom() === customActive) return;
    customActive = custom();
    void refresh({ preserveDraft: true });
  });
  window.addEventListener("focus", () => void refresh({ preserveDraft: true }));

  window.PadiemConversationOptions = Object.freeze({
    addToRequest(payload, contextSnapshot) {
      contextSnapshot.conversationOptionsDraft = null;
      if (!data?.models?.length || !selection || selection.tier !== payload.tier || payload.custom || custom()) return;
      if (contextSnapshot.conversationId !== currentId()) return;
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
  });
  void refresh();
})();
