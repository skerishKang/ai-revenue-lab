// #7809 T2: saved conversation, submit, and regenerate entry decisions.
(() => {
  "use strict";
  window.PadiemChatEntryModule = {
    create(deps) {
      let pendingHistoryReference = null;
  // The newest click decides which conversation is shown. An older open whose answer
  // arrives late, or after the member sent a message, is dropped without painting.
  let newestOpen = 0;
  async function openSavedConversation(id) {
    if (!deps.authState.authenticated || deps.inFlight) return;
    const epoch = deps.authViewEpoch;
    const thisOpen = newestOpen += 1;
    try {
      const response = await fetch(`/api/conversations/${encodeURIComponent(id)}`, { headers: { "Accept": "application/json", "Accept-Language": globalThis.__padiemLocale?.getCurrent?.() === "en" ? "en" : "ko" }, cache: "no-store" });
      const data = await response.json().catch(() => null);
      if (!response.ok || !data || !data.conversation || !Array.isArray(data.conversation.messages)) throw new Error(deps.uiT("conversation-load-failed"));
      const savedProjectId = typeof data.conversation.project_id === "string" ? data.conversation.project_id : null;
      const restoredProject = savedProjectId ? await deps.ensureProject(savedProjectId) : null;
      if (savedProjectId && !restoredProject) throw new Error(deps.uiT("conversation-project-load-failed"));
      // Paint the list early, but preserve the existing canonical Claw lane
      // classification when the user opens a row before its labels arrive.
      // The list asks about the rows it draws; a conversation opened from anywhere
      // else asks about itself, so its lane never depends on what the list showed.
      const labels = typeof deps.ensureClawConversationLabels === "function"
        ? deps.ensureClawConversationLabels(epoch, id) : deps.clawConversationLabelsRead;
      if (labels && labels.epoch === epoch) await labels.promise;
      if (epoch !== deps.authViewEpoch || !deps.authState.authenticated) return false;
      if (thisOpen !== newestOpen) return false;
      deps.clearAttachment();
      // #2505: the saved thread is the ONE conversation, so it is loaded into
      // the shared store. A thread that has Claw turns still opens on the Claw
      // screen (its last lane), and the other screen shows the same record.
      const isVerifiedClawThread = deps.clawConversationIds.has(data.conversation.id);
      const targetProduct = isVerifiedClawThread ? deps.PRODUCT_CLAW : deps.PRODUCT_CHAT;
      deps.messageList.replaceChildren();
      deps.messageList.hidden = true;
      deps.conversationState.resetProduct?.(targetProduct);
      deps.conversationState.setProduct?.(targetProduct);
      deps.conversationState?.setOwnerProduct?.(targetProduct);
      deps.conversationProduct = targetProduct;
      deps.conversationState.setConversationId(data.conversation.id, targetProduct);
      deps.activeProject = restoredProject;
      deps.activeProjectFileCount = 0;
      deps.renderProjectState();
      if (deps.activeProject) deps.refreshActiveProjectFileCount();
      if (isVerifiedClawThread) deps.openClawWorkspace();
      deps.showConversation({ preserveClaw: isVerifiedClawThread, restoreSaved: true });
      deps.syncApprovedMemoryVisibility();
      deps.syncClawRunHistoryVisibility();
      deps.conversationArtifactContext?.show?.(data.conversation.id);
      if (isVerifiedClawThread) deps.clawArtifactShownFor = data.conversation.id;
      const historyItems = data.conversation.messages.filter(
        (item) => item && typeof item.content === "string" && ["user", "assistant"].includes(item.role),
      );
      historyItems.forEach((item, index) => {
        if (item.role === "user") deps.addUserMessage(item.content, null, { restored: true });
        if (item.role === "assistant") {
          // #9632 후속: 실패로 저장된 턴은 그 턴까지의 메시지로 한 번 다시 보낸다.
          const retry = item.failed === true || item.partial === true ? {
            messages: historyItems.slice(0, index).map((entry) => ({ role: entry.role, content: entry.content })),
            context: { product: targetProduct, conversationId: data.conversation.id, project: restoredProject },
          } : null;
          deps.renderStoredAssistant(item.content, item, retry);
        }
        // #9632 후속: 실패 안내 문구는 지난 답이 아니므로 모델 맥락에 넣지 않는다.
        // #9591: 부분 답도 지난 답이 아니다. 사용자 질문은 유지한다.
        if (!(item.role === "assistant" && (item.failed === true || item.partial === true))) {
          deps.conversationState.appendMessage({ role: item.role, content: item.content }, targetProduct);
        }
      });
      // #5895: keep showing a PC turn that is still running on the server, and
      // restore the thread once its stored answer lands.
      void deps.resumeUnfinishedPcRun(data.conversation.id);
      // A restored conversation opens on its newest turn with follow resumed,
      // on the same shared Chat/Claw control.
      window.__padiemConversationMotion?.resume?.();
      deps.closeSidebar();
      deps.input.focus();
      return true;
    } catch (error) {
      if (thisOpen !== newestOpen) return false;
      deps.setNote(globalThis.__padiemLocale?.errorMessage?.(error, deps.uiT("conversation-load-failed"))
        || (error instanceof Error && error.message ? error.message : deps.uiT("conversation-load-failed")), "error");
      return false;
    }
  }
  function clawGeneralRequestActive() {
    // #9663 stage 4: the manual document form is gone, so the general Claw
    // lane is active whenever the Claw screen is.
    return deps.shell.dataset.state === "claw";
  }
  function storedRegenerateRequest(article) {
    const stored = deps.lastCompletedAnswerRequest;
    if (!stored || stored.article !== article) return null;
    if (!article || !article.isConnected) return null;
    if (!window.PadiemChatLifecycle || !window.PadiemChatLifecycle.isCompleted(article)) return null;
    if (deps.inFlight) return null;
    const list = document.getElementById("messageList");
    const items = list ? list.querySelectorAll(".assistant-message") : [];
    if (!items.length || items[items.length - 1] !== article) return null;
    return stored;
  }
  async function submitPrompt(text, selectedSkill) {
    const prompt = text.trim();
    if (!prompt || deps.inFlight) return;
    if (!deps.requireSessionForModelUse()) return;
    newestOpen += 1;
    // The one-turn reference is consumed only after existing submit gates.
    // Ordinary two-argument callers keep their routing contract unchanged.
    const historyReference = window.PadiemHistorySummary?.consume?.() ?? null;
    // #3539: snapshot the canonical lane before changing presentation;
    // #3931: keep a general Claw request in the same Claw conversation.
    // Neither UI state nor the selected model ID may authorize fallback.
    const clawGeneralRequest = clawGeneralRequestActive();
    // Chat/Claw separation: the lane decides the product. The conversation id, the turn
    // store and the skill all come from that product's own slot, so a Claw
    // request never carries the Chat conversation id and a Chat request never
    // carries the Claw one. This is an immutable submit-time snapshot.
    const product = clawGeneralRequest ? deps.PRODUCT_CLAW : deps.PRODUCT_CHAT;
    deps.conversationState.setProduct?.(product);
    if (selectedSkill) deps.conversationState.setSkill(selectedSkill);
    const attachmentSnapshot = deps.selectedAttachments;
    const contextSnapshot = { product, conversationId: deps.conversationState.getConversationId(product), project: deps.activeProject };
    if (historyReference && /^chat_[0-9a-f]{32}$/.test(historyReference.id)) {
      contextSnapshot.historyReference = { id: historyReference.id, title: String(historyReference.title || "") };
    }
    // PADIEM Custom is text-only on both Chat and Claw. Refuse attachments
    // here, with the typed prompt preserved.
    const customSelected = Boolean(window.PadiemCustomSelection?.get?.());
    if (customSelected && attachmentSnapshot.length) {
      deps.setNote(deps.uiT("custom-text-only"), "error");
      return;
    }
    // #6828: grade-only Claw execution. The grade travels as `tier` and the
    // server resolves the grade route; no per-request model id is ever sent.
    contextSnapshot.selectedModelId = "";
    deps.showConversation({ preserveClaw: clawGeneralRequest });
    deps.addUserMessage(prompt, attachmentSnapshot);
    deps.input.value = "";
    // #5561: the composer is empty again, so the primary action slot returns
    // to the voice waveform.
    deps.updateComposer();
    const outbound = deps.conversationState.outboundWithUser(prompt);
    const success = await deps.requestAnswer(outbound, deps.conversationState.getSkill(), attachmentSnapshot, contextSnapshot, clawGeneralRequest);
    if (success && deps.selectedAttachments === attachmentSnapshot) deps.clearAttachment();
  }
      // The selected source is consumed by this ONE explicit new submit.
      // Ordinary future Chat/Claw turns have no history_reference selector.
      function useHistorySummary(id, title) {
        if (typeof id !== "string" || !/^chat_[0-9a-f]{32}$/.test(id)) return;
        pendingHistoryReference = { id, title };
        return submitPrompt(
          document.documentElement.lang === "en"
            ? "Summarize the selected previous conversation as a reference and use it to continue helping with that topic."
            : "선택한 지난 대화를 요약해서 참고하고, 그 주제를 이어서 도와주세요.",
        );
      }
      function renderHistorySummarySource(article, verified) {
        if (!verified || !/^chat_[0-9a-f]{32}$/.test(verified.id)) return;
        const host = article?.querySelector(".assistant-body");
        if (!host || host.querySelector(".history-reference-used")) return;
        const box = document.createElement("p");
        box.className = "history-reference-used reference-note";
        const label = document.createElement("span");
        label.textContent = document.documentElement.lang === "en"
          ? "Previous conversation summary (reference): "
          : "지난 대화 요약(참고): ";
        const link = document.createElement("a");
        link.href = "./?conversation_id=" + encodeURIComponent(verified.id);
        link.textContent = verified.title || (document.documentElement.lang === "en" ? "Open source conversation" : "출처 대화 열기");
        link.addEventListener("click", (event) => {
          event.preventDefault();
          void openSavedConversation(verified.id); // canonical server-scoped loader
        });
        box.append(label, link);
        host.appendChild(box);
      }
      window.PadiemHistorySummary = Object.freeze({
        use: useHistorySummary, render: renderHistorySummarySource,
        consume: () => {
          const selected = pendingHistoryReference;
          pendingHistoryReference = null;
          return selected;
        },
      });
      return { openSavedConversation, clawGeneralRequestActive, storedRegenerateRequest, submitPrompt };
    },
  };
})();
