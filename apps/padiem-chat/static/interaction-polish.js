(() => {
  "use strict";

  const form = document.getElementById("composerForm");
  const input = document.getElementById("messageInput");
  const sendButton = document.getElementById("sendButton");
  const cancelButton = document.getElementById("cancelStreamButton");
  const attachmentInput = document.getElementById("attachmentFileInput");
  const attachmentButton = document.getElementById("attachmentButton");
  const documentStarter = document.getElementById("documentStarterButton");
  const removeAttachment = document.getElementById("removeAttachment");
  const attachmentTray = document.getElementById("attachmentTray");
  const attachmentChipList = document.getElementById("attachmentChipList");
  const runtimeNote = document.getElementById("runtimeNote");
  const messageList = document.getElementById("messageList");
  const composerWrap = form ? form.closest(".composer-wrap") : null;
  if (!form || !input || !sendButton || !cancelButton || !attachmentInput || !attachmentButton || !runtimeNote || !messageList) return;

  const phases = Object.freeze({
    IDLE: "idle",
    ATTACHMENT_LOADING: "attachment_loading",
    PREPARING: "preparing",
    STREAMING: "streaming",
    CANCELLING: "cancelling",
  });
  const terminalStates = new Set(["completed", "failed", "cancelled", "timed_out"]);
  const requestPhases = new Set([phases.PREPARING, phases.STREAMING, phases.CANCELLING]);
  const COMPOSER_MIN_HEIGHT = 50;
  const COMPOSER_MAX_HEIGHT = 180;
  const MIN_CONVERSATION_CLEARANCE = 230;
  const COMPOSER_CLEARANCE_GAP = 64;
  let phase = phases.IDLE;
  let attachmentLoading = false;
  let terminalSettling = false;

  function copy(ko, en) {
    return (document.documentElement.lang || "ko").toLowerCase().startsWith("en") ? en : ko;
  }

  function ensureStyles() {
    if (document.querySelector("link[data-interaction-polish-styles]")) return;
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = "./interaction-polish.css";
    link.dataset.interactionPolishStyles = "true";
    document.head.appendChild(link);
  }

  function ensureStatus() {
    let status = document.getElementById("composerInteractionStatus");
    if (status) return status;
    status = document.createElement("p");
    status.id = "composerInteractionStatus";
    status.className = "composer-interaction-status";
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    status.setAttribute("aria-atomic", "true");
    status.hidden = true;
    runtimeNote.parentElement.insertBefore(status, runtimeNote);
    return status;
  }

  const statusNode = ensureStatus();
  ensureStyles();

  // #5014: If the reader was already at the newest turn, keep it visible when
  // the composer or software keyboard grows. Never jump someone reading back.
  let followingLatestTurn = true;
  function updateFollowPreference() {
    if (window.innerWidth > 920) return;
    const bottom = Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
    followingLatestTurn = bottom - window.scrollY < 140;
  }
  function keepLatestTurnVisible() {
    if (window.innerWidth > 920 || !followingLatestTurn || messageList.hidden ||
        !messageList.querySelector(".message")) return;
    requestAnimationFrame(() => {
      if (!followingLatestTurn) return;
      const bottom = Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
      window.scrollTo({ top: bottom, behavior: "instant" });
    });
  }

  function syncComposerClearance() {
    if (!composerWrap) return;
    const height = composerWrap.getBoundingClientRect().height;
    const clearance = Math.max(
      MIN_CONVERSATION_CLEARANCE,
      Math.ceil((Number.isFinite(height) ? height : 0) + COMPOSER_CLEARANCE_GAP)
    );
    document.documentElement.style.setProperty("--padiem-composer-clearance", `${clearance}px`);
    composerWrap.dataset.conversationClearance = String(clearance);
    keepLatestTurnVisible();
  }

  function resizeComposerInput() {
    let nextHeight;
    if (window.PadiemConversationComposer?.resizeTextarea) {
      nextHeight = window.PadiemConversationComposer.resizeTextarea(input, {
        minHeight: COMPOSER_MIN_HEIGHT, maxHeight: COMPOSER_MAX_HEIGHT
      });
    } else {
      input.style.height = "auto";
      const contentHeight = Math.max(COMPOSER_MIN_HEIGHT, input.scrollHeight || COMPOSER_MIN_HEIGHT);
      nextHeight = Math.min(COMPOSER_MAX_HEIGHT, contentHeight);
      input.style.height = `${nextHeight}px`;
      input.style.overflowY = contentHeight > COMPOSER_MAX_HEIGHT ? "auto" : "hidden";
    }
    form.dataset.composerExpanded = nextHeight > COMPOSER_MIN_HEIGHT + 4 ? "true" : "false";
    queueMicrotask(syncComposerClearance);
  }

  function visualKeyboardInset() {
    const viewport = window.visualViewport;
    if (!viewport) return 0;
    const inset = window.innerHeight - viewport.height - viewport.offsetTop;
    if (!Number.isFinite(inset)) return 0;
    return Math.max(0, Math.round(inset));
  }

  function syncVisualViewport() {
    const viewport = window.visualViewport;
    const inset = visualKeyboardInset();
    const viewportHeight = viewport && Number.isFinite(viewport.height)
      ? Math.max(1, Math.round(viewport.height))
      : Math.max(1, window.innerHeight);
    document.documentElement.style.setProperty("--padiem-visual-keyboard-inset", `${inset}px`);
    document.documentElement.style.setProperty("--padiem-visual-viewport-height", `${viewportHeight}px`);
    if (composerWrap) composerWrap.dataset.keyboardInset = String(inset);
    syncComposerClearance();
    keepLatestTurnVisible();
  }

  function phaseText(next) {
    if (next === phases.ATTACHMENT_LOADING) return copy("파일을 안전하게 확인하고 있습니다.", "Checking the file before attaching it.");
    // #5559: the waiting state is the status card above the answer, so the
    // composer does not repeat it under the input.
    if (next === phases.PREPARING) return "";
    if (next === phases.STREAMING) return copy("답변을 전달하고 있습니다. 필요하면 취소할 수 있습니다.", "Delivering the response. You can cancel if needed.");
    if (next === phases.CANCELLING) return copy("답변 만들기를 취소하고 있습니다.", "Cancelling response generation.");
    return "";
  }

  function setPhase(next) {
    if (!Object.values(phases).includes(next)) return;
    const changed = phase !== next;
    phase = next;
    form.dataset.interactionPhase = next;
    form.setAttribute("aria-busy", next === phases.IDLE ? "false" : "true");
    statusNode.dataset.phase = next;
    const message = phaseText(next);
    statusNode.textContent = message;
    statusNode.hidden = next === phases.IDLE || !message;
    if (changed) {
      document.dispatchEvent(new CustomEvent("padiem:interaction-phase", {
        detail: { phase: next },
      }));
    }
  }

  function latestAssistant() {
    const items = messageList.querySelectorAll(".assistant-message");
    return items.length ? items[items.length - 1] : null;
  }

  function restoreComposerControls() {
    const requestBusy = !cancelButton.hidden || (input.disabled && !attachmentLoading);
    attachmentButton.disabled = requestBusy;
    if (documentStarter) documentStarter.disabled = requestBusy;
    if (removeAttachment) removeAttachment.disabled = requestBusy;
    if (!requestBusy) sendButton.disabled = false;
  }

  function guardAttachmentControls() {
    if (!attachmentLoading) return;
    attachmentButton.disabled = true;
    if (documentStarter) documentStarter.disabled = true;
    if (removeAttachment) removeAttachment.disabled = true;
    sendButton.disabled = true;
  }

  function focusComposer() {
    if (input.disabled) return;
    const dialog = document.activeElement && document.activeElement.closest ? document.activeElement.closest("dialog") : null;
    if (dialog && dialog.open) return;
    queueMicrotask(() => {
      if (!input.disabled && input.isConnected) input.focus();
    });
  }

  function normalizeTerminalCopy(article, state) {
    if (!article) return;
    article.dataset.terminalActionsSafe = state === "completed" ? "true" : "false";
    if (state !== "timed_out") return;
    const box = article.querySelector(".error-box");
    if (!box) return;
    const heading = box.querySelector("strong");
    const body = box.querySelector("p");
    // #9632 후속: 서버가 원인별 고정 문구로 구분한 멈춤 표시는 덮어쓰지 않는다.
    const bodyText = body ? body.textContent || "" : "";
    const stalled = bodyText.startsWith("모델 응답이 멈췄습니다");
    if (heading) heading.textContent = stalled
      ? copy("모델 응답이 멈췄습니다.", "The response stalled.")
      : copy("답이 늦었습니다.", "The response timed out.");
    if (body) body.textContent = stalled
      ? copy("다시 시도하면 이어서 받습니다.", "Try again to continue.")
      : copy(
          "정해진 시간 안에 답이 완료되지 않았습니다. 다시 시도할 수 있습니다.",
          "The response did not finish in time. You can try again."
        );
  }

  function handleLifecycle(event) {
    const article = event.target instanceof Element ? event.target.closest(".assistant-message") : null;
    const state = event.detail && typeof event.detail.state === "string" ? event.detail.state : "";
    if (!article) return;
    if (state === "streaming") {
      article.dataset.terminalActionsSafe = "false";
      queueMicrotask(syncRequestFromDom);
      return;
    }
    if (!terminalStates.has(state)) return;
    normalizeTerminalCopy(article, state);
    terminalSettling = true;
    setPhase(phases.IDLE);
    cancelButton.setAttribute("aria-busy", "false");
    cancelButton.textContent = copy("취소", "Cancel");
    window.setTimeout(() => {
      syncRequestFromDom();
      resizeComposerInput();
      focusComposer();
    }, 0);
  }

  function syncRequestFromDom() {
    if (attachmentLoading) {
      guardAttachmentControls();
      return;
    }

    const requestBusy = !cancelButton.hidden || input.disabled;
    if (terminalSettling) {
      if (!requestBusy) {
        terminalSettling = false;
        setPhase(phases.IDLE);
        restoreComposerControls();
      }
      return;
    }

    if (!requestBusy) {
      if (requestPhases.has(phase)) setPhase(phases.IDLE);
      restoreComposerControls();
      return;
    }
    if (phase === phases.CANCELLING) return;

    const article = latestAssistant();
    const preparing = Boolean(article && article.querySelector(".typing"));
    setPhase(preparing ? phases.PREPARING : phases.STREAMING);
  }

  function finishAttachment(success) {
    if (!attachmentLoading) return;
    attachmentLoading = false;
    setPhase(phases.IDLE);
    restoreComposerControls();
    if (success) focusComposer();
    else if (attachmentButton.isConnected) attachmentButton.focus();
  }

  function maybeFinishAttachment() {
    if (!attachmentLoading) return;
    const chips = attachmentChipList ? attachmentChipList.querySelectorAll(".attachment-chip") : [];
    const lastChip = chips.length ? chips[chips.length - 1] : null;
    const failed = runtimeNote.dataset.state === "error"
      || Boolean(lastChip && lastChip.classList.contains("attachment-chip-invalid"));
    if (failed) finishAttachment(false);
    else if (lastChip) finishAttachment(true);
  }

  attachmentInput.addEventListener("change", () => {
    const files = attachmentInput.files || [];
    if (!files.length) return;
    attachmentLoading = true;
    setPhase(phases.ATTACHMENT_LOADING);
    guardAttachmentControls();
  }, true);

  input.addEventListener("input", () => {
    resizeComposerInput();
    queueMicrotask(() => {
      if (attachmentLoading) guardAttachmentControls();
      else syncRequestFromDom();
    });
  });

  form.addEventListener("submit", () => {
    queueMicrotask(resizeComposerInput);
  });

  cancelButton.addEventListener("click", () => {
    if (cancelButton.hidden) return;
    setPhase(phases.CANCELLING);
    cancelButton.disabled = true;
    cancelButton.setAttribute("aria-disabled", "true");
    cancelButton.setAttribute("aria-busy", "true");
    cancelButton.textContent = copy("취소 중…", "Cancelling…");
  }, true);

  messageList.addEventListener("click", (event) => {
    const retry = event.target instanceof Element ? event.target.closest(".retry-button") : null;
    if (!retry || retry.disabled) return;
    retry.disabled = true;
    retry.setAttribute("aria-disabled", "true");
    retry.setAttribute("aria-busy", "true");
    retry.textContent = copy("다시 시도 중…", "Retrying…");
    queueMicrotask(syncRequestFromDom);
  }, true);

  messageList.addEventListener("padiem:message-lifecycle", handleLifecycle);

  window.addEventListener("scroll", updateFollowPreference, { passive: true });
  const requestObserver = new MutationObserver(() => {
    syncRequestFromDom();
    keepLatestTurnVisible();
  });
  requestObserver.observe(cancelButton, { attributes: true, attributeFilter: ["hidden", "disabled"] });
  requestObserver.observe(input, { attributes: true, attributeFilter: ["disabled"] });
  requestObserver.observe(messageList, { childList: true, subtree: true });

  const attachmentObserver = new MutationObserver(() => queueMicrotask(maybeFinishAttachment));
  attachmentObserver.observe(runtimeNote, { childList: true, subtree: true, attributes: true, attributeFilter: ["data-state"] });
  attachmentObserver.observe(attachmentTray, { attributes: true, attributeFilter: ["hidden"] });
  if (attachmentChipList) attachmentObserver.observe(attachmentChipList, { childList: true });

  if (composerWrap && typeof ResizeObserver === "function") {
    const composerObserver = new ResizeObserver(() => syncComposerClearance());
    composerObserver.observe(composerWrap);
  }
  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", syncVisualViewport);
    window.visualViewport.addEventListener("scroll", syncVisualViewport);
  }
  window.addEventListener("resize", syncVisualViewport);
  window.addEventListener("orientationchange", syncVisualViewport);

  window.addEventListener("padiem:localechange", () => {
    if (phase !== phases.IDLE) statusNode.textContent = phaseText(phase);
    if (phase === phases.CANCELLING) cancelButton.textContent = copy("취소 중…", "Cancelling…");
  });

  window.PadiemChatInteractionPresentation = Object.freeze({
    phases,
    currentPhase() { return phase; },
    terminalStates: Object.freeze(Array.from(terminalStates)),
    resizeComposerInput,
    syncComposerClearance,
    syncVisualViewport,
    visualKeyboardInset,
  });

  form.dataset.interactionPhase = phases.IDLE;
  form.setAttribute("aria-busy", "false");
  resizeComposerInput();
  syncVisualViewport();
  syncRequestFromDom();
})();
