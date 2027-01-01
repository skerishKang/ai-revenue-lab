// #7216 R5 - conversation section (moved out of the app.js closure).
// No behavior, copy, DOM id or event name change. Shared state and DOM refs are
// read/written only through the deps getters/setters. app.js keeps the same-named
// one-line forwarders.
(() => {
  "use strict";
  window.PadiemChatConversationModule = {
    create(deps) {
      // #7812 R5 B5: attachment/hint state used only by this module; create()
      // owns it without reading deps (rule (a)).
      const attachmentTray = document.getElementById("attachmentTray");
      const attachmentChipList = document.getElementById("attachmentChipList");
      let attachmentKeyCounter = 0;
      // Short-lived overlay, not a new composer row.
      const composerInlineHint = document.getElementById("composerInlineHint");
      let composerInlineHintTimer = null;
  function wireComposerEvents({submitPrompt, cancelActiveStream, documentStarterButton}) {
    const {input, sendButton, form, cancelStreamButton, attachmentButton, attachmentFileInput} = deps;
    input.addEventListener("input", (event) => updateComposer(event));
    // #3084: Korean IME regression protection. While a Hangul/IME composition is
    // active the browser still reports key === "Enter" for the candidate-confirm
    // key, so submitting on it would send a half-composed word. The guard below
    // is the shared pure decision (claw-local-handoff.js) plus an explicit
    // composition tracker for engines that omit event.isComposing.
    const localHandoffModule = window.PadiemClawLocalHandoff;
    // All three products load the canonical keyboard guard. The historic
    // handoff guard remains for isolated older fixture/browser pages.
    const composerInputModule = window.PadiemConversationComposer || localHandoffModule;
    const composerComposition = composerInputModule
      ? composerInputModule.createCompositionGuard()
      : null;
    input.addEventListener("compositionstart", () => composerComposition?.start());
    input.addEventListener("compositionupdate", () => composerComposition?.update());
    input.addEventListener("compositionend", () => composerComposition?.end());
    input.addEventListener("keydown", (event) => {
      const shouldSubmit = composerInputModule
        ? composerInputModule.shouldSubmitOnEnter(event, composerComposition)
        : false; // Never submit Hangul IME text with an unavailable guard.
      if (!shouldSubmit) return;
      event.preventDefault();
      if (!sendButton.disabled) form.requestSubmit();
    });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      // #3531: the shared composer always submits to the general Claw
      // conversation, in every shell state. The quotation/document workflow
      // runs only via the manual form's own explicit draft submit button;
      // a generic request must never auto-enter it through the composer.
      // #4647: the meeting workbench consumes its own explicit meeting-setup
      // command from its own capture-phase listener on this same form, so this
      // handler keeps no shell-state fork and every other prompt is unaffected.
      submitPrompt(input.value);
    });
    cancelStreamButton.addEventListener("click", cancelActiveStream);
    attachmentButton.addEventListener("click", () => { if (deps.inFlight) return;
      if (window.PadiemComposerPcPick?.open?.(attachmentButton, { onLocal: () => attachmentFileInput.click(), onPcFile: (file) => { void addAttachmentFiles([file]); } }) !== true) attachmentFileInput.click(); });
    documentStarterButton.addEventListener("click", () => { if (!deps.inFlight) attachmentFileInput.click(); });
    wireDocumentFormats();
    attachmentFileInput.addEventListener("change", () => {
      const files = Array.from(attachmentFileInput.files || []);
      if (files.length) void addAttachmentFiles(files);
    });
    // #261102: drag and drop also attaches several files at once.
    const composerForm = document.getElementById("composerForm");
    if (composerForm) {
      composerForm.addEventListener("dragover", (event) => {
        if (deps.inFlight) return;
        event.preventDefault();
        if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
      });
      composerForm.addEventListener("drop", (event) => {
        if (deps.inFlight) return;
        event.preventDefault();
        const files = event.dataTransfer ? Array.from(event.dataTransfer.files || []) : [];
        if (files.length) void addAttachmentFiles(files);
      });
    }
  }
  function wireDocumentFormats() {
    const documentFormatsToggle = document.getElementById("documentFormatsToggle");
    const documentFormatsPanel = document.getElementById("documentFormatsPanel");
    if (documentFormatsToggle && documentFormatsPanel) {
      documentFormatsToggle.addEventListener("click", () => {
        const show = documentFormatsPanel.hidden;
        documentFormatsPanel.hidden = !show;
        documentFormatsToggle.setAttribute("aria-expanded", show ? "true" : "false");
      });
      document.addEventListener("click", (event) => {
        if (documentFormatsPanel.hidden || (event.target.closest && event.target.closest(".document-starter-shell"))) return;
        documentFormatsPanel.hidden = true;
        documentFormatsToggle.setAttribute("aria-expanded", "false");
      });
    }
  }
  function attachmentCopy() {
    return deps.attachmentCapabilities.copy(document.documentElement.lang);
  }
  function showComposerInlineHint(key, progress = false) {
    if (!composerInlineHint) return;
    if (composerInlineHintTimer !== null) window.clearTimeout(composerInlineHintTimer);
    composerInlineHintTimer = null;
    if (!key) {
      composerInlineHint.hidden = true;
      composerInlineHint.textContent = "";
      return;
    }
    composerInlineHint.textContent = deps.uiT(key);
    composerInlineHint.dataset.tone = progress ? "progress" : "notice";
    composerInlineHint.hidden = false;
    // #261223: progress stays until its owner clears it; a notice leaves by itself.
    if (progress) return;
    composerInlineHintTimer = window.setTimeout(() => {
      composerInlineHint.hidden = true;
      composerInlineHint.textContent = "";
      composerInlineHintTimer = null;
    }, 3000);
  }
  function updateComposer() {
    // Empty clicks are allowed; submitPrompt() already ignores blank or busy submissions.
    deps.sendButton.disabled = false;
    deps.input.disabled = deps.inFlight;
    deps.attachmentButton.disabled = deps.inFlight;
    attachmentChipList?.querySelectorAll(".attachment-remove").forEach((button) => {
      button.disabled = deps.inFlight;
    });
    deps.editProjectButton.disabled = deps.inFlight;
    deps.exitProjectButton.disabled = deps.inFlight;
    deps.cancelStreamButton.hidden = !deps.inFlight;
    deps.cancelStreamButton.disabled = !deps.inFlight;
    deps.cancelStreamButton.setAttribute("aria-disabled", deps.inFlight ? "false" : "true");
    // #5561: the primary action slot shows the voice waveform for an empty
    // composer and the send arrow once there is text. The composer is the
    // authority for the input value, so it asks the voice module to re-read it.
    window.PadiemVoiceMenu?.syncPrimaryAction?.();
    if (window.PadiemConversationComposer?.resizeTextarea) {
      window.PadiemConversationComposer.resizeTextarea(deps.input, { maxHeight: 180 });
    } else {
      deps.input.style.height = "auto";
      deps.input.style.height = `${Math.min(deps.input.scrollHeight, 180)}px`;
    }
  }
  function showConversation({ preserveClaw = false, restoreSaved = false } = {}) {
    // #9658: turns shown from here belong to the submitting lane's screen.
    deps.conversationState?.setOwnerProduct?.(preserveClaw ? deps.PRODUCT_CLAW : deps.PRODUCT_CHAT);
    const conversationPanel = deps.messageList.closest(".conversation");
    // #2505: a Chat send moves to the Chat lane. The switch happens before the
    // landing rule is read, and it keeps the shared conversation.
    if (!preserveClaw) deps.switchConversationProduct(deps.PRODUCT_CHAT);
    const startingOnLanding = !restoreSaved
      && !deps.emptyState.hidden
      && deps.messageList.childElementCount === 0
      && (deps.shell.dataset.state === "home"
        || (preserveClaw && deps.shell.dataset.state === "claw"));
    const continuingLanding = !restoreSaved
      && conversationPanel?.dataset.continuousThread === "true";
    // #9632 점검 후속: 첫 턴의 인라인 랜딩은 유지하되, 대화가 이미 있으면
    // 첫 화면 카드는 숨긴다. 카드가 대화 위아래에 남지 않게 한다.
    const keepLanding = (startingOnLanding || continuingLanding)
      && deps.messageList.childElementCount === 0;
    if (conversationPanel) {
      if (keepLanding) conversationPanel.dataset.continuousThread = "true";
      else delete conversationPanel.dataset.continuousThread;
    }
    deps.emptyState.hidden = !keepLanding;
    deps.messageList.hidden = false;
    // #3931: Keep an in-flight Claw conversation in the Claw workspace.
    // Saved Chat conversations and ordinary Chat sends still use Chat.
    if (!preserveClaw) {
      deps.shell.dataset.state = "chat";
      // Switching from Claw to ordinary Chat must not carry the Claw
      // execution-history disclosure into a customer conversation.
      // Do not erase the server-owned history, only reset this view.
      for (const id of ["clawRunHistoryDisclosure", "clawRunHistory",
                        "clawApprovedDisclosure", "clawApprovedMemory"]) {
        const node = document.getElementById(id);
        if (!node) continue;
        node.hidden = true;
        if (node.tagName === "DETAILS") node.open = false;
      }
    } else if (restoreSaved && typeof document.getElementById === "function") {
      for (const id of ["clawRunHistoryDisclosure", "clawApprovedDisclosure"]) {
        const node = document.getElementById(id);
        if (node && node.tagName === "DETAILS") node.open = false;
      }
    }
    deps.setNavActive();
  }
  function addUserMessage(text, attachment, options) {
    const restored = Boolean(options && options.restored);
    const fragment = document.getElementById("userMessageTemplate").content.cloneNode(true);
    const bubble = fragment.querySelector(".message-bubble");
    bubble.textContent = text;
    const attachmentItems = Array.isArray(attachment) ? attachment : (attachment ? [attachment] : []);
    for (const item of attachmentItems) {
      const meta = document.createElement("span");
      meta.className = "message-attachment-meta";
      const label = item.type === "image" ? deps.uiT("attachment-photo") : deps.uiT("attachment-document");
      meta.textContent = `${label} · ${item.name} · ${deps.formatBytes(item.byteSize)}`;
      bubble.appendChild(meta);
    }
    // Plan 4 (Glass only, shown via CSS): profile chip mirrors the signed-in
    // account name at send time; hidden account (signed out) drops the chip.
    const chip = fragment.querySelector(".user-profile-chip");
    const avatar = fragment.querySelector(".user-avatar");
    if (chip) {
      const name = deps.accountName && !deps.accountName.hidden ? deps.accountName.textContent.trim() : "";
      if (name) {
        chip.textContent = name;
        // The small person glyph becomes the account-name initial in the
        // same 32x32 plate the Padiem "P" avatar uses.
        if (avatar) avatar.textContent = deps.accountInitial(name);
      } else {
        chip.remove();
      }
    }
    // Owner 2026-10-20: the stamp belongs to the live turn. A restored
    // conversation carries no stored per-message time, so no time is
    // invented for it.
    const clock = fragment.querySelector(".user-action-time");
    if (clock) {
      if (restored) {
        clock.remove();
      } else {
        const now = new Date();
        const stamp = deps.formatClockTime(now);
        clock.textContent = stamp;
        clock.setAttribute("datetime", now.toISOString());
        clock.setAttribute("data-padiem-tooltip", stamp);
      }
    }
    const copyBtn = fragment.querySelector(".user-action-copy");
    if (copyBtn) {
      copyBtn.setAttribute("aria-label", deps.uiT("answer-copy"));
      copyBtn.setAttribute("data-padiem-tooltip", deps.uiT("answer-copy"));
      copyBtn.addEventListener("click", () => {
        const done = copyBtn.querySelector("span") || copyBtn;
        const prev = done.textContent;
        const flash = () => { done.textContent = "✓"; setTimeout(() => { done.textContent = prev; }, 900); };
        const plain = bubble ? bubble.textContent : text;
        /* #4488: shared clipboard path; legacy branches stay only as the
         * fallback when the shared script is unavailable. */
        const shared = window.PadiemAnswerCopy || window.SharedAnswerCopy;
        if (shared && typeof shared.copyText === "function") {
          shared.copyText(plain).then((ok) => { if (ok) flash(); });
        } else if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(plain).then(flash, () => {});
        } else {
          const ta = document.createElement("textarea");
          ta.value = plain;
          document.body.appendChild(ta);
          ta.select();
          try { document.execCommand("copy"); flash(); } catch (e) {}
          ta.remove();
        }
      });
    }
    const editBtn = fragment.querySelector(".user-action-edit");
    if (editBtn) {
      editBtn.setAttribute("data-padiem-tooltip", editBtn.getAttribute("aria-label") || "");
      editBtn.addEventListener("click", () => {
        deps.input.value = text;
        deps.input.focus();
        deps.input.dispatchEvent(new Event("input", { bubbles: true }));
      });
    }
    // One shared chip tooltip for every hint on this turn.
    window.PadiemSharedTooltip?.bind?.(fragment);
    deps.messageList.appendChild(fragment);
  }
  function renderAnswer(article, result) {
    const content = article.querySelector(".assistant-content");
    content.replaceChildren();
    deps.renderWebGroundingNotice(content, result.notice, result.metadata);
    // #5573: the live PC scope notice is its own line above the answer.
    window.PadiemChatPcScopeNotice?.render?.(content, window.PadiemChatPcScopeNotice?.value?.(result));
    const paragraph = document.createElement("p");
    // #9615 2차: 완료 경로도 화면 표면에 푸터를 남기지 않는다. 서버가
    // turn_status 필드를 실어주면 상태 칩으로만 보인다.
    paragraph.textContent = window.PadiemChatLifecycle?.stripTurnStatusFooter
      ? window.PadiemChatLifecycle.stripTurnStatusFooter(result.answer)
      : result.answer;
    content.appendChild(paragraph);
    window.PadiemAnswerNotice?.renderSave?.(content, result);
    window.PadiemChatLifecycle?.renderTurnStateChip?.(article, result);
    if (Number.isInteger(result.project_files_used) && result.project_files_used > 0) {
      const used = document.createElement("small");
      used.className = "reference-note";
      used.textContent = deps.uiT("project-files-used", { count: result.project_files_used });
      content.appendChild(used);
    }
    const skillTitle = result.skill && result.skill.id !== "auto" && typeof result.skill.title === "string" ? result.skill.title : "";
    // The brand (Padiem Chat / Padiem Claw) stays in [data-assistant-product].
    // The repetitive runtime line is removed: only a truthful non-default
    // state (mock preview) or an explicit skill title is shown.
    const runtimeLabel = result.runtime === "mock" ? deps.uiT("mock-response") : "";
    const answerLabel = skillTitle ? (runtimeLabel ? `${runtimeLabel} · ${skillTitle}` : skillTitle) : runtimeLabel;
    article.querySelector("[data-runtime-label]").textContent = answerLabel;
    // A completed answer carries no runtime status: the chip is released
    // instead of staying on "answer preparing".
    window.PadiemChatLifecycle?.applyRuntimeLabel?.(article, answerLabel, "status");
    if (Array.isArray(result.memory_proposals)) {
      window.PadiemChatMemoryReview?.render?.(result.memory_proposals);
    }
    PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.COMPLETED);
  }
  function renderStreamError(article, message, retryMessages, retrySkill, retryContext, clawGeneralRequest = false, lifecycle = deps.MESSAGE_LIFECYCLE.FAILED, clawFailure = null, errorCode = "", connectionFailure = false) {
    const content = article.querySelector(".assistant-content");
    const typing = content.querySelector(".typing");
    if (typing) typing.remove();
    if (connectionFailure) {
      const statusLabel = deps.failureStatusLabel(lifecycle);
      article.querySelector("[data-runtime-label]").textContent = statusLabel;
      // A failure is a real status: the chip stays visible with its own copy.
      window.PadiemChatLifecycle?.applyRuntimeLabel?.(article, statusLabel, "status");
    } else {
      // PR1.1 (다): only a real connection failure wears the header label.
      // A server-reported failure reads once in the answer copy and the turn
      // chip, so the preparing pill is released instead of relabelled.
      const marker = article.querySelector("[data-runtime-label]");
      if (marker) marker.textContent = "";
      window.PadiemChatLifecycle?.applyRuntimeLabel?.(article, "", "status");
    }
    const buttonOnly = !message && contentHasBodyText(content);
    const box = deps.buildRetryBox(message, article, retryMessages, retrySkill, null, retryContext, clawGeneralRequest, undefined, clawFailure, buttonOnly);
    content.appendChild(box);
    const saveNotice = retryContext && typeof retryContext.saveNotice === "string" ? retryContext.saveNotice : "";
    if (retryContext && typeof retryContext === "object") delete retryContext.saveNotice;
    if (saveNotice.trim()) {
      const note = Object.assign(document.createElement("p"), { className: "reference-note partial-answer-notice", textContent: saveNotice });
      note.setAttribute("role", "status");
      content.appendChild(note);
    }
    PadiemChatLifecycle.set(article, lifecycle);
    deps.revealErrorState(article);
  }
  // PR1.1 (다): an answer copy already on screen (the server failure notice
  // sent as the delta) is the one failure sentence. The error box then adds
  // only its retry button; without a body it keeps its heading and message.
  function contentHasBodyText(content) {
    if (!content || !content.childNodes) return false;
    return [...content.childNodes].some((node) => {
      if (node.classList?.contains("error-box") || node.classList?.contains("typing")) return false;
      return Boolean((node.textContent || "").trim());
    });
  }
  function clearAttachment() {
    for (const item of deps.selectedAttachments) {
      if (item.previewUrl) URL.revokeObjectURL(item.previewUrl);
    }
    deps.selectedAttachments = [];
    deps.attachmentFileInput.value = "";
    deps.renderAttachmentChips();
    deps.setNote(deps.idleNote());
    deps.updateComposer();
  }
  function attachmentCountLimit() {
    const configured = window.PadiemAttachmentCapabilities?.maxPerMessage;
    if (configured === null && window.PadiemAttachmentCapabilities?.countLimitKnown) return null;
    return Number.isSafeInteger(configured) && configured >= 1
      ? Math.min(configured, 10) : 5;
  }
  function attachmentTrayNote() {
    const valid = deps.selectedAttachments.filter((item) => !item.invalid);
    if (!valid.length) return deps.idleNote();
    // #6126: a .hwp name whose bytes are a real HWPX (ZIP) package is read as
    // HWPX, so the tray note follows the actual media type, not only the name.
    if (valid.some((item) => item.mediaType === "application/hwp+zip"
        || String(item.name || "").toLowerCase().endsWith(".hwpx"))) {
      return deps.uiT("attachment-hwpx-note");
    }
    if (valid.some((item) => item.fileLane === true)) return deps.uiT("attachment-stored-note");
    return valid.length === 1 && valid[0].type === "image"
      ? deps.uiT("attachment-image-note")
      : deps.uiT("attachment-document-note");
  }
  function removeAttachmentItem(item) {
    if (deps.inFlight) return;
    const index = deps.selectedAttachments.indexOf(item);
    if (index < 0) return;
    if (item.previewUrl) URL.revokeObjectURL(item.previewUrl);
    deps.selectedAttachments.splice(index, 1);
    deps.renderAttachmentChips();
    deps.setNote(attachmentTrayNote());
    deps.updateComposer();
  }
  function renderAttachmentChips() {
    if (deps.attachmentButton) {
      if (deps.selectedAttachments.length) {
        deps.attachmentButton.dataset.padiemTooltipMuted = "true";
        window.PadiemSharedTooltip?.hide?.();
      } else {
        delete deps.attachmentButton.dataset.padiemTooltipMuted;
      }
    }
    if (!attachmentChipList) return;
    attachmentChipList.replaceChildren();
    if (!deps.selectedAttachments.length) {
      attachmentTray.hidden = true;
      return;
    }
    // The chip row belongs to the multi-attachment tray: one entry per file,
    // removal button included. Single-attachment thumbnail code (pre-#1727)
    // is gone; per-file notes live in attachmentTrayNote().
    for (const item of deps.selectedAttachments) {
      const chip = document.createElement("li");
      chip.className = "attachment-chip" + (item.invalid ? " attachment-chip-invalid" : "");
      const icon = document.createElement("span");
      icon.className = "attachment-chip-icon";
      icon.setAttribute("aria-hidden", "true");
      icon.textContent = item.type === "image"
        ? "IMG"
        : (deps.extensionOf(item.name).replace(".", "").toUpperCase() || "DOC");
      const copy = document.createElement("div");
      copy.className = "attachment-chip-copy";
      const name = document.createElement("strong");
      name.textContent = item.name;
      const detail = document.createElement("small");
      detail.textContent = item.invalid ? (item.error || deps.uiT("file-read-failed")) : deps.formatBytes(item.byteSize);
      copy.append(name, detail);
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "attachment-remove";
      remove.textContent = "×";
      remove.setAttribute("data-locale-aria-label", "attachment-remove");
      remove.setAttribute("aria-label", deps.uiT("attachment-remove"));
      remove.disabled = deps.inFlight;
      remove.addEventListener("click", () => deps.removeAttachmentItem(item));
      chip.append(icon, copy, remove);
      attachmentChipList.appendChild(chip);
    }
    attachmentTray.hidden = false;
  }
  async function addAttachmentFiles(files) {
    // #261102 multi-attachment: picking or dropping several files at once
    // turns each file into an independent chip. A per-file refusal (e.g. the
    // legacy hwp guidance) shows on that chip only, and only valid chips
    // reach the send payload.
    const list = Array.from(files || []);
    if (!list.length) return;
    if (!window.PadiemAttachmentCapabilities?.countLimitKnown && window.PadiemAttachmentCapabilities?.maxPerMessage == null) {
      await window.PadiemFileLane?.available?.();
    }
    const limit = deps.attachmentCountLimit();
    for (const file of list) {
      const validCount = deps.selectedAttachments.filter((item) => !item.invalid).length;
      try {
        if (limit !== null && validCount >= limit) {
          throw new Error(deps.uiT("attachment-count-limit", { count: limit }));
        }
        let next;
        // #6126: an uploaded .hwp is judged by its own bytes, not its name.
        // The older OLE2 binary Hangul format is refused with the save-as-
        // HWPX guidance on this chip only; a mislabeled file whose bytes are
        // a real HWPX (ZIP) package keeps working as HWPX below.
        const hwpFamily = deps.extensionOf(file.name) === ".hwp"
          ? (await deps.binaryDocuments?.headerFamily?.(file)) || null
          : null;
        if (hwpFamily === "ole") throw new Error(deps.uiT("hwp-legacy-guidance"));
        const useFileLane = window.PadiemFileLane?.shouldUse(file);
        const fileLaneAvailable = useFileLane && await window.PadiemFileLane.available();
        if (useFileLane && fileLaneAvailable) {
          next = window.PadiemFileLane.pending(file);
        } else if (useFileLane && window.PadiemFileLane.isBinary(file)) {
          throw new Error(deps.uiT("file-lane-unavailable"));
        } else if (deps.ALLOWED_IMAGE_TYPES.has(file.type)) next = await deps.selectImage(file);
        else if (hwpFamily === "zip" && deps.binaryDocuments?.hwpxMedia) next = await deps.binaryDocuments.read(file, { mediaType: deps.binaryDocuments.hwpxMedia });
        else if (deps.binaryDocuments && typeof deps.binaryDocuments.canRead === "function" && deps.binaryDocuments.canRead(file)) next = await deps.binaryDocuments.read(file);
        else next = await deps.readDocumentFile(file);
        if (window.PadiemFileLane?.keepsText?.(file) && !next.text.includes("\uFFFD")
            && await window.PadiemFileLane.available()) {
          next = { ...window.PadiemFileLane.pending(file), text: next.text };
        }
        // Photos and original documents read by the browser fit only one
        // request frame, so a single attachment alone is allowed. Multiple
        // documents (tus/text) combine freely.
        // #8442: file-lane items upload per file (PadiemFileLane.upload) and
        // never share a request frame, so they are outside the raw-only
        // limit. The per-message count cap (max_per_message via
        // attachmentCountLimit) above still bounds them, and a photo or
        // browser-read document is still refused when anything else is
        // already attached (and vice versa).
        const rawByteAttachment = Boolean(next.file) && next.fileLane !== true;
        const mixedWithExisting = validCount > 0;
        if (mixedWithExisting && (rawByteAttachment
            || deps.selectedAttachments.some((item) => !item.invalid && item.file && item.fileLane !== true))) {
          throw new Error(deps.uiT("attachment-raw-single"));
        }
        attachmentKeyCounter += 1;
        deps.selectedAttachments.push({ ...next, key: `att-${attachmentKeyCounter}` });
      } catch (error) {
        attachmentKeyCounter += 1;
        deps.selectedAttachments.push({
          key: `att-${attachmentKeyCounter}`,
          invalid: true,
          type: "document",
          name: file && file.name ? file.name : "file",
          byteSize: file && typeof file.size === "number" ? file.size : 0,
          error: globalThis.__padiemLocale?.errorMessage?.(error, deps.uiT("file-read-failed")) || (error instanceof Error && error.message ? error.message : deps.uiT("file-read-failed")),
        });
      }
    }
    deps.attachmentFileInput.value = "";
    deps.renderAttachmentChips();
    deps.setNote(attachmentTrayNote());
    deps.updateComposer();
  }
  function attachmentPayload(list) {
    const items = (Array.isArray(list) ? list : list ? [list] : [])
      .filter((item) => item && !item.invalid);
    if (!items.length) return undefined;
    return items.map((item) => {
      if (item.fileId) return { type: "file", file_id: item.fileId };
      if (item.file) {
        return { type: item.type, name: item.name, media_type: item.mediaType, file: item.file };
      }
      return { type: item.type, name: item.name, media_type: item.mediaType, text: item.text };
    });
  }
  function safeLocalUiMessage(error, fallback) {
    if (error?.uiMessageSafe) return error.message;
    const localFileErrors = [deps.attachmentCopy().unsupportedFormat, deps.uiT("empty-document"),
      deps.uiT("document-read-failed"), deps.uiT("binary-document")];
    return error instanceof Error && localFileErrors.includes(error.message) ? error.message : fallback;
  }
  function resetConversationView(preserveProject = true) {
    deps.conversationEpoch += 1;
    deps.lastCompletedAnswerRequest = null;
    if (deps.activeRequestController) {
      deps.activeRequestCancelReason = "conversation_reset";
      deps.activeRequestController.abort();
      deps.activeRequestController = null;
      deps.activeRequestArticle = null;
    }
    deps.activeClawRunId = null;
    deps.inFlight = false;
    // #2505: a new conversation always starts a new one, on either screen: the
    // single shared conversation is cleared. Server-owned records are never
    // deleted here.
    deps.conversationState.setProduct?.(deps.conversationProduct);
    deps.conversationState.reset();
    if (!preserveProject) {
      deps.activeProject = null;
      deps.activeProjectFileCount = 0;
    }
    deps.clearAttachment();
    deps.messageList.replaceChildren();
    deps.messageList.hidden = true;
    delete deps.messageList.closest(".conversation")?.dataset.continuousThread;
    deps.clawArtifactShownFor = "";
    deps.conversationArtifactContext?.clear?.();
    deps.emptyState.hidden = false;
    deps.shell.dataset.state = "home";
    if (typeof document.getElementById === "function") {
      for (const id of ["clawRunHistoryDisclosure", "clawRunHistory",
                        "clawApprovedDisclosure", "clawApprovedMemory", "clawMemoryReview"]) {
        const node = document.getElementById(id);
        if (!node) continue;
        node.hidden = true;
        if (node.tagName === "DETAILS") node.open = false;
      }
    }
    window.PadiemChatMemoryReview?.sync?.();
    // One shared follow state for Chat and Claw: a new conversation starts
    // from "latest" and hides the jump control.
    window.__padiemConversationMotion?.reset?.();
    // Leaving for home drops any pending Claw execute recovery timer/state.
    deps.clearClawRecovery({ syncControls: true });
    deps.clearClawWait();
    deps.setNavActive();
    deps.input.value = "";
    deps.renderProjectState();
    deps.updateComposer();
    deps.closeSidebar();
    deps.input.focus();
  }
  function resetConversation(preserveProject = true) {
    if (deps.conversationProduct === deps.PRODUCT_CLAW && deps.shell.dataset.state === "claw") {
      // Moving to Chat must still start a new conversation: the view reset
      // clears the shared id/messages, or the next turn appends to the old one.
      deps.switchConversationProduct(deps.PRODUCT_CHAT);
      deps.resetConversationView(preserveProject);
      deps.shell.dataset.state = "chat";
      return;
    }
    deps.resetConversationView(preserveProject);
  }
  function approvalDecisionErrorMessage(data, response) {
    const code = data && data.error && typeof data.error.code === "string" ? data.error.code : "";
    const status = response ? response.status : 0;
    if (code === "unauthorized" || status === 401) return deps.clawT("claw-error-auth-needed");
    if (code === "canonical_b54_session_unavailable") return deps.clawT("claw-error-execute-forbidden");
    if (code === "approval_not_available" || status === 404) return deps.clawT("claw-approval-not-available");
    return deps.clawT("claw-approval-error");
  }
  function approvedMemoryErrorMessage(data, response) {
    const code = data && data.error && typeof data.error.code === "string" ? data.error.code : "";
    const status = response ? response.status : 0;
    if (code === "explicit_approval_required") return deps.clawT("claw-memory-error-approval");
    if (code === "invalid_proposal" || code === "invalid_payload" || code === "forbidden_owner_field") return deps.clawT("claw-memory-error-invalid");
    if (code === "invalid_edit") return deps.clawT("claw-memory-error-invalid-edit");
    if (code === "unauthorized" || status === 401) return deps.clawT("claw-memory-error-auth");
    if (code === "approved_memory_unavailable" || code === "approved_memory_write_failed" || code === "approved_memory_read_failed" || status === 503) return deps.clawT("claw-memory-error-unavailable");
    if (code === "approved_memory_not_found" || status === 404) return deps.clawT("claw-memory-error-not-found");
    return deps.clawT("claw-memory-error-generic");
  }
  function lifecycleForError(error) {
    return error && error.code === "upstream_timeout" ? deps.MESSAGE_LIFECYCLE.TIMED_OUT : deps.MESSAGE_LIFECYCLE.FAILED;
  }
  function addAssistantShell(label, runtimeState) {
    const fragment = document.getElementById("assistantMessageTemplate").content.cloneNode(true);
    const article = fragment.querySelector(".assistant-message");
    // #3931: identify the product whose conversation is currently rendered.
    // The shared deps.shell is not evidence that a Claw run came from Chat.
    const productLabel = article.querySelector("[data-assistant-product]");
    if (productLabel) productLabel.textContent = deps.shell.dataset.state === "claw" ? "Padiem Claw" : "Padiem Chat";
    article.querySelector("[data-runtime-label]").textContent = label;
    window.PadiemChatLifecycle?.applyRuntimeLabel?.(article, label, runtimeState || "preparing");
    deps.messageList.appendChild(fragment);
    PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.STREAMING);
    return article;
  }
  function markdownAnswerBody(article, text, fallbackNode = null) {
    const rich = window.PadiemRichResponse;
    if (rich && typeof rich.render === "function") {
      const body = document.createElement("div");
      body.className = "rich-response";
      if (rich.render(body, text)) {
        if (article) article.dataset.richResponse = "true";
        return body;
      }
    }
    if (fallbackNode) {
      fallbackNode.textContent = text;
      return fallbackNode;
    }
    const paragraph = document.createElement("p");
    paragraph.textContent = text;
    return paragraph;
  }
  function answerParagraph(content) {
    if (!content || !content.children) return null;
    const ignored = ["web-grounding-notice", "reference-note", "pc-scope-notice", "claw-recovery-truth"];
    return Array.from(content.children).find((node) => {
      if (!node || node.tagName !== "P") return false;
      const classes = typeof node.className === "string" ? node.className.split(/\s+/) : [];
      return !ignored.some((name) => classes.includes(name));
    }) || null;
  }
  function showPartialContinuationError(article, message) {
    const content = article && article.querySelector ? article.querySelector(".assistant-content") : null;
    if (!content || !message) return;
    let note = content.querySelector(".partial-answer-error");
    if (!note) {
      note = document.createElement("p");
      note.className = "reference-note partial-answer-error";
      note.setAttribute("role", "status");
      content.appendChild(note);
    }
    note.textContent = message;
  }
  function wirePartialContinuation(article, answerBody, initialText, conversationId, parent, cleanupNodes) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "retry-button continue-button";
    button.textContent = deps.uiT("partial-answer-continue");
    button.addEventListener("click", async () => {
      button.disabled = true;
      let result = null;
      try {
        result = await deps.requestAnswer([], null, null, {}, false, false,
          { article, paragraph: answerBody, initialText, conversationId });
      } catch (error) {
        result = { completed: false, error };
      }
      const completed = result === true || (result && result.completed === true);
      // 다음 이어서 받기는 지금까지 받은 글 뒤에 붙는다.
      if (typeof result?.text === "string" && result.text) initialText = result.text;
      window.PadiemAnswerNotice?.renderSave?.(article.querySelector(".assistant-content"), result);
      if (completed && article.isConnected) {
        (cleanupNodes || []).forEach((node) => node?.remove?.());
        window.PadiemChatLifecycle?.set?.(article, deps.MESSAGE_LIFECYCLE.COMPLETED);
      } else if (article.isConnected) {
        button.disabled = false;
        button.removeAttribute("aria-disabled");
        button.removeAttribute("aria-busy");
        button.textContent = deps.uiT("partial-answer-continue");
        const cause = result && result.error ? result.error
          : result instanceof Error ? result : null;
        const message = cause && cause.message ? cause.message : "";
        if (message) {
          showPartialContinuationError(article,
            globalThis.__padiemLocale?.errorMessage?.(cause, deps.uiT("stream-continue-failed")) || cause.message);
        }
      }
    });
    parent.appendChild(button);
    return button;
  }
  window.PadiemAnswerNotice?.use?.(
    { uiT: (key) => deps.uiT(key), answerParagraph, markdownAnswerBody, wirePartialContinuation });
  function renderStoredAssistant(text, stored, retry = null) {
    const article = addAssistantShell(deps.uiT("stored-conversation"), "status");
    // #9632 후속: 실패로 저장된 턴은 실패 상태와 다시 시도 버튼으로 보인다.
    if (stored && stored.failed === true && retry && Array.isArray(retry.messages)) {
      const content = article.querySelector(".assistant-content");
      content.appendChild(buildRetryBox(
        text, article, retry.messages, null, null, retry.context || {}, false,
      ));
      PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.FAILED);
      return article;
    }
    // #9673: 다시 시도는 받은 일부를 이어 쓰지 않고 같은 질문의 답을 새로 만든다.
    if (stored && stored.partial === true) {
      const content = article.querySelector(".assistant-content");
      let partialText = text;
      if (window.PadiemChatLifecycle?.stripTurnStatusFooter) {
        partialText = window.PadiemChatLifecycle.stripTurnStatusFooter(partialText);
      }
      const paragraph = markdownAnswerBody(article, partialText);
      content.appendChild(paragraph);
      const note = document.createElement("p");
      note.className = "reference-note partial-answer-notice";
      note.setAttribute("role", "status");
      note.textContent = deps.uiT("partial-answer-cut");
      content.appendChild(note);
      if (retry && Array.isArray(retry.messages)) {
        const retryBox = content.appendChild(buildRetryBox(
          text, article, retry.messages, null, null, retry.context || {}, false,
          undefined, null, true,
        ));
        // #9591 2단계: 저장소가 이어 쓰기를 받는 턴에만 이어서 받기 단추가 보인다.
        const continueConversationId = retry.context && typeof retry.context.conversationId === "string"
          ? retry.context.conversationId : null;
        if (stored.continuable === true && continueConversationId
            && typeof deps.requestAnswer === "function") {
          wirePartialContinuation(article, paragraph, partialText, continueConversationId, retryBox, [note, retryBox]);
        }
      }
      PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.COMPLETED);
      return article;
    }
    // 11-03 audit: the chip named what it is without saying why it is there.
    // The hint rides the shared tooltip, so a hover, a keyboard focus and a
    // tap all read the same one line.
    const chip = article.querySelector("[data-runtime-label]");
    if (chip) {
      chip.dataset.localeTitle = "stored-conversation-hint";
      window.PadiemSharedTooltip?.label?.(chip, deps.uiT("stored-conversation-hint"));
    }
    // A restored turn shows a time only when the store actually carries one.
    // Older records have no per-message time, and none is invented for them.
    const storedAt = stored && typeof stored.completed_at === "string" ? stored.completed_at : "";
    if (storedAt) article.dataset.completedAt = storedAt;
    const content = article.querySelector(".assistant-content");
    const paragraph = document.createElement("p");
    // #9615: the turn-status footer is machine-readable only. A stored answer
    // never shows it on reopen.
    if (window.PadiemChatLifecycle?.stripTurnStatusFooter) {
      text = window.PadiemChatLifecycle.stripTurnStatusFooter(text);
    }
    paragraph.textContent = text;
    content.appendChild(paragraph);
    // #9824 후속: 저장된 출처가 있으면 실시간 답과 같은 목록으로 다시 보인다.
    if (stored && Array.isArray(stored.sources) && stored.sources.length
      && window.PadiemSearchSources && typeof window.PadiemSearchSources.render === "function") {
      window.PadiemSearchSources.render(article, stored.sources);
    }
    PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.COMPLETED);
  }
  function renderWebGroundingNotice(content, notice, metadata) {
    const code = metadata && metadata.web_grounding_error;
    const key = code === "web_grounding_no_evidence" ? "web-grounding-no-evidence-notice"
      : ["web_grounding_auth_error", "web_grounding_unavailable"].includes(code) ? "web-grounding-unavailable-notice" : null;
    if (!key || typeof notice !== "string") return;
    let note = content.querySelector(".web-grounding-notice");
    if (!note) {
      note = document.createElement("p");
      note.className = "web-grounding-notice reference-note";
      note.setAttribute("role", "status");
      content.prepend(note);
    }
    note.dataset.localeKey = key;
    note.textContent = deps.uiT(key);
  }
  const CLAW_BOUNDED_REFUSAL_COPY = Object.freeze({
    // Owner decision 2026-11-05: a guest Claw request is refused with 401
    // login_required; the UI names the login step instead of a generic error.
    tier_unavailable: Object.freeze({ message: "claw-general-model-unavailable", hint: "claw-general-model-unavailable-note" }),
    login_required: Object.freeze({ message: "claw-error-auth-needed", hint: "claw-login-required-note" }),
    // #7960: the Chat session is live but the shared B54 canonical session has
    // expired, so a PC command cannot resolve its owner; the copy keeps the same
    // re-login walk the server message states instead of a generic retry sentence.
    chat_pc_b54_session_expired: Object.freeze({ message: "claw-b54-session-expired", hint: "claw-b54-session-expired-note" }),
  });
  function clawBoundedRefusalCopy(code) {
    const entry = typeof code === "string" && Object.hasOwn(CLAW_BOUNDED_REFUSAL_COPY, code)
      ? CLAW_BOUNDED_REFUSAL_COPY[code]
      : null;
    if (!entry) return null;
    return Object.freeze({ message: deps.uiT(entry.message), hint: deps.uiT(entry.hint) });
  }
  function clawGeneralFailure(code) {
    if (code === "input_too_long") {
      return { message: "보낼 수 있는 입력 길이를 넘었어요.", hint: "핵심만 남기거나 여러 메시지로 나눠 보내 주세요." };
    }
    if (code === "conversation_options_unavailable") {
      return { message: "대화 옵션을 확인하지 못했어요.", hint: "잠시 후 다시 시도해 주세요." };
    }
    const bounded = clawBoundedRefusalCopy(code);
    if (bounded) return bounded;
    return Object.freeze({
      message: window.PadiemClawRecoveryTruth?.copy?.("unknown", document.documentElement.lang)
        || deps.uiT("claw-general-check-runs"),
      hint: deps.uiT("claw-general-check-runs"),
    });
  }
  function clawRetryableEngineFailure() {
    return Object.freeze({
      message: deps.uiT("claw-error-generic"),
      retryable: true,
    });
  }
  clawGeneralFailure.retryableEngineFailure = clawRetryableEngineFailure;
  function buildRetryBox(message, article, retryMessages, retrySkill, retryAttachment, retryContext, clawGeneralRequest = false, actionLabel = deps.uiT("retry"), clawFailure = null, buttonOnly = false) {
    const box = document.createElement("div");
    box.className = "error-box";
    const strong = document.createElement("strong");
    strong.textContent = deps.uiT("answer-load-failed");
    const p = document.createElement("p");
    p.textContent = globalThis.__padiemLocale?.errorMessage?.(message, deps.uiT("try-again")) || (typeof message === "string" && message ? message : deps.uiT("try-again"));
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "retry-button";
    retry.textContent = actionLabel;
    // #3566: the general Claw P01 lane may already have dispatched before a
    // terminal Engine error. Do not offer a one-click replay (even manual)
    // until the operator checks existing results. Ordinary Chat retains its
    // established retry behavior; this guard is Claw-general only.
    if (clawGeneralRequest) {
      const hint = document.createElement("p");
      hint.textContent = deps.uiT("claw-general-check-runs");
      // A provable pre-dispatch refusal has no run to check, so its next step is
      // a different model rather than the existing run-history guidance.
      if (clawFailure && clawFailure.hint) hint.textContent = clawFailure.hint;
      // #3935: navigation only. This button opens the existing owner-scoped
      // GET /api/claw/runs history and never replays the failed P01 POST.
      const openRuns = document.createElement("button");
      openRuns.type = "button";
      openRuns.className = "claw-inbox-retry claw-check-runs-button";
      openRuns.textContent = deps.uiT("claw-general-open-runs");
      openRuns.disabled = deps.authState.authenticated !== true;
      openRuns.addEventListener("click", () => {
        if (deps.authState.authenticated !== true) return;
        // #9658: run history lives in the Library now (it used to open on the
        // Claw start screen). Navigate there, the same destination the
        // manual-execute failure hint links to; never replay the request.
        document.getElementById("filesNavButton")?.click();
      });
      box.append(strong, p, hint, openRuns);
      return box;
    }
    retry.addEventListener("click", async () => {
      article.remove();
      // #2505: the retry replays the request on the product that made it, with
      // the one shared conversation id.
      deps.conversationState.setProduct?.(retryContext.product || deps.conversationProduct);
      deps.conversationState.setConversationId(retryContext.conversationId);
      deps.activeProject = retryContext.project;
      deps.renderProjectState();
      // #9591: 저장된 턴의 재시도는 스킬 스냅샷이 없어 서버 기본 모드를 보낸다(null 거부 방지).
      const success = await deps.requestAnswer(retryMessages, retrySkill || "auto", retryAttachment, retryContext, clawGeneralRequest, true);
      if (success && deps.selectedAttachments === retryAttachment) deps.clearAttachment();
    }, { once: true });
    // PR1.1 (다): with the failure copy already in the body, the box is only
    // the retry affordance; repeating the heading there said the same thing.
    if (buttonOnly) box.append(retry);
    else box.append(strong, p, retry);
    return box;
  }
  function revealErrorState(article) {
    article.scrollIntoView({ block: "center", behavior: "auto" });
  }
  const FAILURE_CODE_PATTERN = /^[a-z][a-z0-9_]{0,63}$/;
  function failureCodeNote(errorCode, label) {
    if (typeof errorCode !== "string" || !FAILURE_CODE_PATTERN.test(errorCode)) return null;
    const note = document.createElement("small");
    note.className = "error-code";
    note.textContent = deps.uiT("error-code-reference") + ": " + errorCode;
    return note;
  }
  function failureStatusLabel(lifecycle) {
    return lifecycle === deps.MESSAGE_LIFECYCLE.TIMED_OUT ? deps.uiT("timeout") : deps.uiT("connection-error");
  }
  function renderError(article, message, retryMessages, retrySkill, retryAttachment, retryContext, clawGeneralRequest = false, lifecycle = deps.MESSAGE_LIFECYCLE.FAILED, clawFailure = null, errorCode = "") {
    const content = article.querySelector(".assistant-content");
    // PR1.1 (다): same one-sentence rule as the stream path. This renderer
    // serves transport failures, so its header label stays; the reference
    // code note is gone from every box (the frame still carries the code).
    const buttonOnly = !message && contentHasBodyText(content);
    if (!buttonOnly) content.replaceChildren();
    const statusLabel = failureStatusLabel(lifecycle);
    article.querySelector("[data-runtime-label]").textContent = statusLabel;
    // A failure is a real status: the chip stays visible with its own copy.
    window.PadiemChatLifecycle?.applyRuntimeLabel?.(article, statusLabel, "status");
    const box = buildRetryBox(message, article, retryMessages, retrySkill, retryAttachment, retryContext, clawGeneralRequest, undefined, clawFailure, buttonOnly);
    content.appendChild(box);
    PadiemChatLifecycle.set(article, lifecycle);
    revealErrorState(article);
  }
  function renderCancelled(article, retryMessages, retrySkill, retryContext, clawGeneralRequest = false) {
    const content = article.querySelector(".assistant-content");
    const typing = content.querySelector(".typing");
    if (typing) typing.remove();
    const cancelledCopy = deps.uiT(window.PadiemWaitingGuidance?.unsent?.(article) ? "answer-cancelled-unsent" : "generation-cancelled-copy");
    article.querySelector("[data-runtime-label]").textContent = deps.uiT("generation-cancelled");
    window.PadiemChatLifecycle?.applyRuntimeLabel?.(article, deps.uiT("generation-cancelled"), "status");
    if (clawGeneralRequest) {
      content.appendChild(buildRetryBox(cancelledCopy, article, retryMessages, retrySkill, null, retryContext, clawGeneralRequest, deps.uiT("regenerate")));
      PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.CANCELLED);
      revealErrorState(article);
      return;
    }
    const existingParagraph = answerParagraph(content);
    const partialText = existingParagraph?.textContent || "";
    let answerBody = existingParagraph;
    if (partialText.trim()) {
      answerBody = markdownAnswerBody(article, partialText, existingParagraph);
      if (answerBody !== existingParagraph) existingParagraph.replaceWith(answerBody);
    }
    const note = document.createElement("p");
    note.className = "reference-note partial-answer-notice";
    note.setAttribute("role", "status");
    note.textContent = partialText ? deps.uiT("partial-answer-stopped") : cancelledCopy;
    content.appendChild(note);
    const actions = document.createElement("div");
    const regenerateBox = buildRetryBox("", article, retryMessages, retrySkill, null, retryContext, false, deps.uiT("regenerate"), null, true);
    regenerateBox.classList.remove("error-box");
    actions.appendChild(regenerateBox);
    const conversationId = retryContext && typeof retryContext.conversationId === "string" && retryContext.conversationId
      ? retryContext.conversationId
      : deps.conversationState?.getConversationId?.() || null;
    if (partialText && conversationId && typeof deps.requestAnswer === "function") {
      wirePartialContinuation(article, answerBody, partialText, conversationId, actions, [note, actions]);
    }
    content.appendChild(actions);
    PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.CANCELLED);
    revealErrorState(article);
  }
  const CUSTOM_AUTH_FAILURE_CODE = "custom_provider_auth_failed";
  function handleCustomRequestFailure(error) {
    const code = error && typeof error.code === "string" ? error.code : "";
    if (code === "custom_credential_required" || code === CUSTOM_AUTH_FAILURE_CODE) {
      window.PadiemCustomSelection?.open?.();
      void window.PadiemCustomSelection?.refresh?.();
      return;
    }
    if (code === "unauthorized" && window.PadiemCustomSelection?.get?.()) {
      window.PadiemCustomSelection?.open?.();
      void deps.loadAuthStatus();
    }
  }
      return {
        lifecycleForError,
        addAssistantShell,
        renderStoredAssistant,
        renderWebGroundingNotice,
        clawBoundedRefusalCopy,
        clawGeneralFailure,
        buildRetryBox,
        revealErrorState,
        failureCodeNote,
        failureStatusLabel,
        renderError,
        renderCancelled,
        handleCustomRequestFailure,
        wireComposerEvents,
        wireDocumentFormats,
        attachmentCopy,
        showComposerInlineHint,
        updateComposer,
        showConversation,
        addUserMessage,
        renderAnswer,
        renderStreamError,
        clearAttachment,
        attachmentCountLimit,
        attachmentTrayNote,
        removeAttachmentItem,
        renderAttachmentChips,
        addAttachmentFiles,
        attachmentPayload,
        safeLocalUiMessage,
        resetConversationView,
        resetConversation,
        approvalDecisionErrorMessage,
        approvedMemoryErrorMessage,
      };
    },
  };
})();
