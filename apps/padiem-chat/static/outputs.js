(() => {
  "use strict";

  const outputsNavButton = document.getElementById("outputsNavButton");
  const outputsBadge = document.getElementById("outputsBadge");
  // 저장한 답변 목록은 라이브러리의 '저장한 답변' 탭 안에 산다(#4462 메뉴
  // 단순화는 유지). 예전 사이드바용 id 대신 라이브러리 탭 DOM을 쓴다.
  const outputsSection = document.getElementById("librarySavedSection");
  const outputsList = document.getElementById("librarySavedList");
  // #5882: 목록은 페이지로 이어진다. 서버가 준 다음 위치가 있으면 끝에 "더 보기".
  let outputsNextCursor = null;
  let outputsLoadingMore = false;
  const outputsEmpty = document.getElementById("librarySavedEmpty");
  const outputDialog = document.getElementById("savedOutputDialog");
  const outputDialogClose = document.getElementById("savedOutputClose");
  const outputTitleInput = document.getElementById("savedOutputTitleInput");
  const outputContent = document.getElementById("savedOutputContent");
  const outputStatus = document.getElementById("savedOutputStatus");
  const outputCopyButton = document.getElementById("savedOutputCopy");
  const outputDownloadButton = document.getElementById("savedOutputDownload");
  const outputRenameButton = document.getElementById("savedOutputRename");
  const outputDeleteButton = document.getElementById("savedOutputDelete");
  const messageList = document.getElementById("messageList");
  const loginButton = document.getElementById("loginButton");

  if (!outputDialog || !messageList) return;
  // #4462: the sidebar saved-answers button/section are removed from the
  // visible IA. Every sidebar touch below is optional so the saved-answer
  // data, dialog, per-answer save buttons and /api/outputs contract keep
  // working without a sidebar list surface.

  let outputsReady = false;
  let outputs = [];
  let activeOutput = null;
  let loadInFlight = false;
  let savedOpenPending = false;
  let lastAuthenticated = false;
  let outputsGeneration = 0;
  const MAX_OUTPUT_TITLE_CHARS = 100; // tier-limit-keep: 2 저장한 답변 제목 DB CHECK 100자

  function setStatus(text, state = "normal") {
    outputStatus.textContent = text || "";
    outputStatus.dataset.state = state;
  }

  function titleFromText(text) {
    const firstLine = String(humanizeA2uiText(text) || "").split(/\r?\n/, 1)[0].replace(/\s+/g, " ").trim();
    return (firstLine || "저장한 답변").slice(0, MAX_OUTPUT_TITLE_CHARS);
  }

  function safeFilename(title) {
    const cleaned = String(title || "Padiem Chat 답변")
      .replace(/[\\/:*?"<>|\u0000-\u001f]/g, " ")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 80); // tier-limit-keep: 3 다운로드 파일명 수신·호환성 보호
    return `${cleaned || "Padiem Chat 답변"}.txt`;
  }

  function answerCopyApi() {
    const api = window.PadiemAnswerCopy || window.SharedAnswerCopy;
    return api && typeof api.copyText === "function" ? api : null;
  }

  function copyText(text) {
    const api = answerCopyApi();
    if (!api) return Promise.resolve(false);
    try {
      return Promise.resolve(api.copyText(text)).then((copied) => copied === true, () => false);
    } catch (_) {
      return Promise.resolve(false);
    }
  }

  function downloadText(text, title) {
    const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = safeFilename(title);
    anchor.hidden = true;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    URL.revokeObjectURL(url);
  }

  function lifecycleApi() {
    return window.PadiemChatLifecycle || { isCompleted() { return false; } };
  }

  function removeAnswerActions(article) {
    stopArticleTts(article);
    article.querySelectorAll(".answer-actions").forEach((actions) => actions.remove());
    delete article.dataset.outputActions;
  }

  function updateSaveButtons() {
    // 수아 11-24: the save entry lives in the answer's existing "기타(···)"
    // menu. It appears only when the saved-answers store is usable for this
    // signed-in owner; copy/download stay as they were.
    document.querySelectorAll(".answer-save").forEach((button) => {
      const article = button.closest(".assistant-message");
      const eligible = outputsReady && !!article && lifecycleApi().isCompleted(article);
      button.hidden = !eligible;
      button.disabled = !eligible || button.dataset.saved === "true";
    });
  }

  function disableOutputs() {
    outputsReady = false;
    outputs = [];
    if (outputsNavButton) {
      outputsNavButton.hidden = true;
      outputsNavButton.disabled = true;
      outputsNavButton.setAttribute("aria-disabled", "true");
    }
    if (outputsBadge) outputsBadge.textContent = "로그인 후";
    if (outputsSection) outputsSection.hidden = true;
    if (outputsList) outputsList.replaceChildren();
    if (outputsEmpty) outputsEmpty.hidden = true;
    updateSaveButtons();
    if (outputDialog.open) outputDialog.close();
    activeOutput = null;
  }

  function renderOutputs() {
    if (outputsList) outputsList.replaceChildren();
    if (outputsSection) outputsSection.hidden = false;
    if (outputsEmpty) outputsEmpty.hidden = outputs.length !== 0;
    if (!outputsList) {
      if (outputsBadge) outputsBadge.textContent = outputs.length ? String(outputs.length) : "비어 있음";
      return;
    }
    outputs.forEach((item) => {
      if (!item || typeof item.id !== "string" || typeof item.title !== "string") return;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "recent-item output-item";
      button.className += " library-item library-item-openable";
      button.dataset.outputId = item.id;
      button.textContent = displayedOutputTitle(item.title, "") || "저장한 답변";
      button.setAttribute("aria-current", activeOutput && activeOutput.id === item.id ? "true" : "false");
      button.addEventListener("click", () => openOutput(item.id));
      outputsList.appendChild(button);
    });
    if (outputsNextCursor) {
      const more = document.createElement("button");
      more.type = "button";
      more.className = "recent-item output-more";
      more.className += " library-item library-item-openable";
      more.id = "outputsMore";
      more.textContent = "더 보기";
      more.disabled = outputsLoadingMore;
      more.addEventListener("click", () => { void loadMoreOutputs(); });
      outputsList.appendChild(more);
    }
    if (outputsBadge) outputsBadge.textContent = outputs.length ? String(outputs.length) : "비어 있음";
  }

  async function loadOutputs() {
    if (loadInFlight) return outputsReady;
    loadInFlight = true;
    const generation = outputsGeneration;
    try {
      const response = await fetch("/api/outputs", { headers: { "Accept": "application/json" }, cache: "no-store" });
      const data = await response.json().catch(() => null);
      if (generation !== outputsGeneration) return false;
      if (!response.ok || !data || !Array.isArray(data.outputs)) throw new Error("saved outputs unavailable");
      outputs = data.outputs.filter((item) => item && typeof item.id === "string" && typeof item.title === "string");
      outputsNextCursor = typeof data.next_cursor === "string" && data.next_cursor ? data.next_cursor : null;
      outputsReady = true;
      if (outputsNavButton) {
        outputsNavButton.hidden = false;
        outputsNavButton.disabled = false;
        outputsNavButton.setAttribute("aria-disabled", "false");
      }
      renderOutputs();
      updateSaveButtons();
      return true;
    } catch (_) {
      if (generation !== outputsGeneration) return false;
      disableOutputs();
      return false;
    } finally {
      if (generation === outputsGeneration) {
        loadInFlight = false;
        if (savedOpenPending) {
          savedOpenPending = false;
          if (isAuthenticated()) void loadOutputs();
        }
      }
    }
  }

  async function loadMoreOutputs() {
    if (!outputsNextCursor || outputsLoadingMore) return false;
    const cursor = outputsNextCursor;
    const generation = outputsGeneration;
    outputsLoadingMore = true;
    renderOutputs();
    try {
      const response = await fetch(
        `/api/outputs?cursor=${encodeURIComponent(cursor)}`,
        { headers: { "Accept": "application/json" }, cache: "no-store" },
      );
      const data = await response.json().catch(() => null);
      if (generation !== outputsGeneration) return false;
      if (response.status === 400) {
        // 만료·위조 커서: 다시 시도하지 않고 멈춘다.
        outputsNextCursor = null;
        setStatus("목록을 이어 볼 수 없어요. 목록을 다시 열어 주세요.", "error");
        return false;
      }
      if (!response.ok || !data || !Array.isArray(data.outputs)) return false;
      const seen = new Set(outputs.map((item) => item.id));
      outputs = outputs.concat(data.outputs.filter((item) => item && typeof item.id === "string"
        && typeof item.title === "string" && !seen.has(item.id)));
      outputsNextCursor = typeof data.next_cursor === "string" && data.next_cursor ? data.next_cursor : null;
      return true;
    } catch (_) {
      return false;
    } finally {
      if (generation === outputsGeneration) {
        outputsLoadingMore = false;
        renderOutputs();
      }
    }
  }

  function humanizeA2uiText(text) {
    const raw = String(text == null ? "" : text);
    if (!raw || raw.indexOf("```") === -1) return raw;
    const lines = raw.split("\n");
    const out = [];
    let cursor = 0;
    let changed = false;
    while (cursor < lines.length) {
      const open = lines[cursor].match(/^\s*```([A-Za-z0-9_+.#-]*)\s*$/);
      if (!open || String(open[1]).toLowerCase() !== "a2ui") {
        out.push(lines[cursor]);
        cursor += 1;
        continue;
      }
      const body = [];
      let end = cursor + 1;
      while (end < lines.length && !/^\s*```\s*$/.test(lines[end])) {
        body.push(lines[end]);
        end += 1;
      }
      if (end < lines.length) end += 1;
      const api = typeof window !== "undefined" ? window.PadiemA2ui : null;
      let plain = null;
      if (api && typeof api.plainText === "function") {
        try { plain = api.plainText(body.join("\n")); } catch (_) { plain = null; }
      }
      const fallbackApi = typeof window !== "undefined" ? window.PadiemA2uiFallback : null;
      if (!plain && fallbackApi && typeof fallbackApi.text === "function") {
        try { plain = fallbackApi.text(body.join("\n")); } catch (_) { plain = null; }
      }
      if (plain) out.push(plain);
      else out.push(localeText("a2ui-fallback-failed", "카드를 보여 주지 못했어요. 다시 부탁해 주세요."));
      changed = true;
      cursor = end;
    }
    return changed ? out.join("\n") : raw;
  }

  function displayedOutputTitle(title, content) {
    const raw = typeof title === "string" ? title : "";
    return /```a2ui/i.test(raw) ? titleFromText(content) : raw;
  }

  function answerText(article) {
    const content = article.querySelector(".assistant-content");
    if (!content || content.querySelector(".typing") || content.querySelector(".error-box")) return "";
    // A completed answer carries its raw markdown source once, in the inert
    // template the rich renderer left behind; the visible rich blocks hold the
    // same text, so reading the DOM directly would duplicate it.
    const source = content.querySelector("template.rich-response-source");
    if (source && source.content && typeof source.content.textContent === "string" && source.content.textContent.trim()) {
      return humanizeA2uiText(source.content.textContent.trim());
    }
    const paragraph = Array.from(content.children).find((node) => node.tagName === "P");
    return paragraph && typeof paragraph.textContent === "string" ? humanizeA2uiText(paragraph.textContent.trim()) : "";
  }

  function localeText(key, fallback, variables = null) {
    try {
      if (window.__padiemLocale && typeof window.__padiemLocale.text === "function") {
        const value = window.__padiemLocale.text(key, variables);
        if (value && value !== key) return value;
      }
    } catch (_) {}
    return fallback;
  }

  function feedbackButton(button, successText, originalText) {
    button.textContent = successText;
    window.setTimeout(() => {
      if (button.isConnected && button.dataset.saved !== "true") button.textContent = originalText;
    }, 1200);
  }

  function flashTitle(button, key, fallback) {
    const tooltip = window.PadiemSharedTooltip;
    const original = button.getAttribute("data-padiem-tooltip") || button.title || "";
    const next = localeText(key, fallback);
    if (tooltip && typeof tooltip.label === "function") {
      // The confirmation rides the shared chip, not a native browser title.
      tooltip.label(button, next);
      window.setTimeout(() => {
        if (button.isConnected) tooltip.label(button, original);
      }, 1200);
      return;
    }
    button.title = next;
    window.setTimeout(() => {
      if (button.isConnected) button.title = original;
    }, 1200);
  }

  function iconButton(cls, glyph, labelKey, labelFallback) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = cls;
      const label = localeText(labelKey, labelFallback);
      button.setAttribute("aria-label", label);
      button.setAttribute("title", label);
      // Owner 2026-10-20: the hint uses the shared PADIEM chip tooltip, so
      // the browser's own dark popup never appears beside it.
      button.setAttribute("data-padiem-tooltip", label);
      button.dataset.localeAriaLabel = labelKey;
      button.dataset.localeTitle = labelKey;
    const icon = document.createElement("span");
    icon.className = "answer-action-glyph";
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = glyph;
    button.appendChild(icon);
    return button;
  }

  function regenerateApi() {
    const hook = window.PadiemChatRegenerate;
    return hook && typeof hook.regenerate === "function" ? hook : null;
  }

  function ttsApi() {
    const lib = window.PadiemVoiceTTSOutput;
    if (!lib || typeof lib.create !== "function" || typeof lib.supported !== "function") return null;
    try {
      return lib.supported() ? lib : null;
    } catch (_) {
      return null;
    }
  }

  function shareAvailable() {
    try {
      if (typeof navigator !== "undefined" && typeof navigator.share === "function") return true;
      return Boolean(answerCopyApi());
    } catch (_) {
      return false;
    }
  }

  function stopArticleTts(article) {
    if (article && article.dataset) article.dataset.ttsSpeaking = "false";
    const waiting = article && article._ttsWaiting ? article._ttsWaiting : null;
    if (waiting) {
      waiting.active = false;
      clearTimeout(waiting.timer);
      try { window.speechSynthesis.removeEventListener("voiceschanged", waiting.onVoices); } catch (_) {}
      article._ttsWaiting = null;
    }
    const player = article && article._ttsPlayer ? article._ttsPlayer : null;
    if (player) {
      try { player.stopOutput(); } catch (_) {}
      article._ttsPlayer = null;
    }
    const button = article ? article.querySelector(".answer-action.answer-listen") : null;
    if (button) {
      button.setAttribute("aria-pressed", "false");
      const label = localeText("answer-listen", "음성 듣기");
      button.setAttribute("aria-label", label);
      window.PadiemSharedTooltip?.label?.(button, label);
    }
  }

  function toggleArticleTts(article, button, text) {
    if (article._ttsPlayer) {
      stopArticleTts(article);
      return;
    }
    // #5559: the answer carries one playback control. The M3 auto-speech has
    // no button of its own, so this action stops it instead of starting a
    // second reading of the same answer.
    if (article && article.dataset && article.dataset.ttsSpeaking === "true") {
      window.PadiemVoiceAnswer?.stop?.();
      article.dataset.ttsSpeaking = "false";
      return;
    }
    const lib = ttsApi();
    if (!lib) return;
    const lang = (document.documentElement.lang || "ko").toLowerCase().startsWith("en") ? "en-US" : "ko-KR";
    const player = lib.create({
      lang,
      onEnd: () => stopArticleTts(article),
      onError: () => stopArticleTts(article),
    });
    article._ttsPlayer = player;
    // A native user click is mandatory; voice-list readiness must not trigger
    // speech unless the same explicit request is still active.
    player.start();
    function matchingVoiceReady() {
      try {
        return player.availableVoices().some((voice) =>
          voice && String(voice.lang || "").toLowerCase().split("-")[0] === lang.toLowerCase().split("-")[0]);
      } catch (_) { return false; }
    }
    function playWhenReady() {
      if (article._ttsPlayer !== player) return;
      if (!player.speakText(text)) {
        stopArticleTts(article);
        flashTitle(button, "answer-listen", "?? ?? ??");
        return;
      }
      const label = localeText("answer-listen-stop", "?? ??");
      button.setAttribute("aria-pressed", "true");
      button.setAttribute("aria-label", label);
      window.PadiemSharedTooltip?.label?.(button, label);
    }
    if (matchingVoiceReady()) {
      playWhenReady();
      return;
    }
    // Chromium/Edge often populate getVoices() asynchronously after load.
    // Retry the explicit click at most once when voiceschanged arrives. The
    // pending request can always be cancelled by pressing the same button.
    const synth = window.speechSynthesis;
    if (!synth || typeof synth.addEventListener !== "function") {
      stopArticleTts(article);
      flashTitle(button, "answer-listen", "?? ?? ??");
      return;
    }
    const wait = {active: true, timer: null, onVoices: null};
    article._ttsWaiting = wait;
    function clearWait() {
      if (!wait.active) return false;
      wait.active = false;
      clearTimeout(wait.timer);
      try { synth.removeEventListener("voiceschanged", wait.onVoices); } catch (_) {}
      if (article._ttsWaiting === wait) article._ttsWaiting = null;
      return article._ttsPlayer === player;
    }
    wait.onVoices = () => {
      if (!wait.active || !matchingVoiceReady()) return;
      if (clearWait()) playWhenReady();
    };
    synth.addEventListener("voiceschanged", wait.onVoices);
    wait.timer = setTimeout(() => {
      if (clearWait()) {
        stopArticleTts(article);
        flashTitle(button, "answer-listen", "?? ?? ??");
      }
    }, 3000);
    button.setAttribute("aria-pressed", "false");
    button.setAttribute("aria-label", "?? ?? ?, ?? ??? ??");
    window.PadiemSharedTooltip?.label?.(button, "?? ?? ?, ?? ??? ??");
    // Close the race in which getVoices() becomes populated immediately
    // before the voiceschanged handler was attached.
    wait.onVoices();
  }

  async function shareArticleText(button, text, title) {
    try {
      if (typeof navigator !== "undefined" && typeof navigator.share === "function") {
        await navigator.share({ title, text });
        flashTitle(button, "answer-shared", "공유했습니다");
        return;
      }
    } catch (error) {
      if (error && error.name === "AbortError") return;
    }
    const copied = await copyText(text);
    flashTitle(button, copied ? "copied" : "copy-failed", copied ? "복사됨" : "복사 실패");
  }

  function enhanceAssistantMessage(article) {
    if (!(article instanceof Element)) return;
    if (!lifecycleApi().isCompleted(article)) {
      removeAnswerActions(article);
      return;
    }
    if (article.dataset.outputActions === "true") return;
    const text = answerText(article);
    if (!text) return;
    const body = article.querySelector(".assistant-body");
    if (!body) return;

    const actions = document.createElement("div");
    actions.className = "answer-actions";
    actions.setAttribute("aria-label", localeText("answer-actions", "답변 작업"));

    // Owner 2026-10-20: the answer shows the moment it completed, with the
    // same format, size and colour as the user turn time. A turn with no
    // known completion time shows no time at all; none is invented.
    const completedAt = article.dataset.completedAt || "";
    if (completedAt) {
      const completed = new Date(completedAt);
      if (!Number.isNaN(completed.getTime())) {
        const clock = document.createElement("time");
        clock.className = "answer-action-time";
        const stamp = `${String(completed.getHours()).padStart(2, "0")}:${String(completed.getMinutes()).padStart(2, "0")}`;
        clock.textContent = stamp;
        clock.setAttribute("datetime", completed.toISOString());
        clock.setAttribute("data-padiem-tooltip", stamp);
        actions.appendChild(clock);
      }
    }

    // Exactly five functions in Glass icon style. No rating controls.
    // A button is rendered only when its capability actually exists.
    const copy = iconButton("answer-action answer-copy", "⧉", "answer-copy", "복사");
    copy.addEventListener("click", async () => {
      if (!lifecycleApi().isCompleted(article)) return;
      const copied = await copyText(text);
      flashTitle(copy, copied ? "copied" : "copy-failed", copied ? "복사됨" : "복사 실패");
    });
    actions.appendChild(copy);

    const regen = regenerateApi();
    if (regen) {
      const again = iconButton("answer-action answer-regenerate", "↻", "answer-regenerate", "다시 만들기");
      again.addEventListener("click", () => {
        if (!lifecycleApi().isCompleted(article)) return;
        if (!regen.regenerate(article)) {
          flashTitle(again, "answer-regenerating", "답변 만드는 중");
        }
      });
      actions.appendChild(again);
    }

    if (ttsApi()) {
      const listen = iconButton("answer-action answer-listen", "♪", "answer-listen", "음성 듣기");
      listen.setAttribute("aria-pressed", "false");
      listen.addEventListener("click", () => {
        if (!lifecycleApi().isCompleted(article)) return;
        toggleArticleTts(article, listen, text);
      });
      actions.appendChild(listen);
    }

    if (shareAvailable()) {
      const share = iconButton("answer-action answer-share", "↗", "answer-share", "공유");
      share.addEventListener("click", () => {
        if (!lifecycleApi().isCompleted(article)) return;
        void shareArticleText(share, text, titleFromText(text));
      });
      actions.appendChild(share);
    }

    const more = iconButton("answer-action answer-more", "···", "answer-more", "기타");
    more.setAttribute("aria-expanded", "false");
    const moreMenu = document.createElement("span");
    moreMenu.className = "answer-more-menu";
    moreMenu.hidden = true;
    const download = document.createElement("button");
    download.type = "button";
    download.className = "answer-action answer-download";
    download.textContent = localeText("answer-txt-download", "텍스트 파일로 내려받기");
    download.dataset.localeKey = "answer-txt-download";
    download.addEventListener("click", () => {
      if (lifecycleApi().isCompleted(article)) downloadText(text, titleFromText(text));
    });
    moreMenu.appendChild(download);
    more.addEventListener("click", () => {
      moreMenu.hidden = !moreMenu.hidden;
      more.setAttribute("aria-expanded", moreMenu.hidden ? "false" : "true");
    });
    actions.append(more, moreMenu);

    const saveLabel = localeText("answer-save", "저장한 답변으로 저장");
    const save = document.createElement("button");
    save.type = "button";
    save.className = "answer-action answer-save";
    save.textContent = saveLabel;
    save.hidden = !outputsReady;
    save.disabled = !outputsReady;
    save.addEventListener("click", async () => {
      if (!lifecycleApi().isCompleted(article) || !outputsReady || save.dataset.saved === "true") return;
      save.disabled = true;
      const generation = outputsGeneration;
      try {
        const response = await fetch("/api/outputs", {
          method: "POST",
          headers: { "Content-Type": "application/json", "Accept": "application/json" },
          body: JSON.stringify({ title: titleFromText(text), content: text }),
        });
        const data = await response.json().catch(() => null);
        if (generation !== outputsGeneration) return;
        if (!response.ok || !data || !data.output) {
          const message = data && data.error && typeof data.error.message === "string" ? data.error.message : "답변을 저장하지 못했습니다.";
          throw new Error(message);
        }
        save.dataset.saved = "true";
        save.textContent = localeText("saved-state", "저장됨");
        save.disabled = true;
        await loadOutputs();
      } catch (_) {
        if (generation !== outputsGeneration) return;
        save.disabled = false;
        feedbackButton(save, localeText("save-failed", "저장 실패"), saveLabel);
      }
    });

    // 수아 11-24: the save entry belongs beside "TXT 다운로드" in the existing
    // "기타(···)" menu instead of being a hidden row-level button.
    moreMenu.appendChild(save);
    body.appendChild(actions);
    article.dataset.outputActions = "true";
  }

  function enhanceAllAnswers() {
    messageList.querySelectorAll(".assistant-message").forEach(enhanceAssistantMessage);
  }

  async function openOutput(id) {
    if (!outputsReady) return;
    const generation = outputsGeneration;
    try {
      const response = await fetch(`/api/outputs/${encodeURIComponent(id)}`, { headers: { "Accept": "application/json" }, cache: "no-store" });
      const data = await response.json().catch(() => null);
      if (generation !== outputsGeneration) return;
      if (!response.ok || !data || !data.output || typeof data.output.content !== "string") throw new Error("저장한 답변을 불러오지 못했습니다.");
      activeOutput = data.output;
      if (typeof activeOutput.content === "string") activeOutput.content = humanizeA2uiText(activeOutput.content);
      activeOutput.title = displayedOutputTitle(activeOutput.title, activeOutput.content);
      outputTitleInput.value = typeof activeOutput.title === "string" ? activeOutput.title : "저장한 답변";
      outputContent.textContent = activeOutput.content;
      outputDeleteButton.disabled = false;
      outputRenameButton.disabled = false;
      setStatus("");
      renderOutputs();
      outputDialog.showModal();
      outputTitleInput.focus();
    } catch (error) {
      if (generation !== outputsGeneration) return;
      setStatus(error instanceof Error ? error.message : "저장한 답변을 불러오지 못했습니다.", "error");
    }
  }

  function closeOutput() {
    if (outputDialog.open) outputDialog.close();
    activeOutput = null;
    outputDeleteButton.disabled = false;
    outputRenameButton.disabled = false;
    setStatus("");
    renderOutputs();
  }

  async function renameOutput() {
    if (!activeOutput || !outputsReady) return;
    const generation = outputsGeneration;
    const title = outputTitleInput.value.replace(/\s+/g, " ").trim();
    if (!title || title.length > MAX_OUTPUT_TITLE_CHARS) {
      setStatus("제목은 1자 이상 100자 이하로 입력해 주세요.", "error");
      return;
    }
    outputRenameButton.disabled = true;
    try {
      const response = await fetch(`/api/outputs/${encodeURIComponent(activeOutput.id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        body: JSON.stringify({ title }),
      });
      const data = await response.json().catch(() => null);
      if (generation !== outputsGeneration) return;
      if (!response.ok || !data || !data.output) throw new Error("제목을 바꾸지 못했습니다.");
      activeOutput = data.output;
      outputTitleInput.value = activeOutput.title;
      setStatus("제목을 저장했습니다.");
      await loadOutputs();
    } catch (error) {
      if (generation !== outputsGeneration) return;
      setStatus(error instanceof Error ? error.message : "제목을 바꾸지 못했습니다.", "error");
    } finally {
      outputRenameButton.disabled = false;
    }
  }

  function showTrashNotice(outputId, title) {
    // #9911: the composer note is hidden in the default glass frame, so the
    // dialog's own status line carries the undo notice while the dialog stays
    // open on the trashed answer.
    outputStatus.textContent = localeText(
      "saved-output-trashed",
      "‘{name}’ 답변을 휴지통으로 옮겼습니다.",
      { name: title },
    );
    outputStatus.dataset.state = "normal";
    const undo = document.createElement("button");
    undo.type = "button";
    undo.textContent = localeText("saved-output-undo", "되돌리기");
    undo.addEventListener("click", async () => {
      undo.disabled = true;
      try {
        const response = await fetch(`/api/outputs/${encodeURIComponent(outputId)}/restore`, {
          method: "POST",
          headers: { "Accept": "application/json" },
          cache: "no-store",
        });
        const data = await response.json().catch(() => null);
        if (!response.ok || !data || data.restored !== true) {
          throw new Error(localeText("saved-output-trash-failed", "휴지통 작업을 완료하지 못했습니다. 다시 시도해 주세요."));
        }
        closeOutput();
        await loadOutputs();
      } catch (error) {
        outputStatus.textContent = error instanceof Error
          ? error.message
          : localeText("saved-output-trash-failed", "휴지통 작업을 완료하지 못했습니다. 다시 시도해 주세요.");
        outputStatus.dataset.state = "error";
        undo.disabled = false;
        outputStatus.appendChild(undo);
      }
    });
    outputStatus.appendChild(undo);
  }

  async function deleteOutput() {
    if (!activeOutput || !outputsReady) return;
    const generation = outputsGeneration;
    const deletingId = activeOutput.id;
    const deletingTitle = activeOutput.title;
    const confirmed = await window.PadiemConfirmDialog.confirm({
      title: localeText("saved-output-delete-title", "저장한 답변을 삭제할까요?"),
      message: localeText(
        "saved-output-delete-message",
        "‘{name}’ 답변을 휴지통으로 옮깁니다. 30일 뒤 자동으로 삭제됩니다.",
        { name: deletingTitle },
      ),
      cancelLabel: localeText("cancel", "취소"),
      confirmLabel: localeText("delete", "삭제"),
    });
    if (!confirmed) return;
    if (generation !== outputsGeneration) return;
    outputDeleteButton.disabled = true;
    try {
      const response = await fetch(`/api/outputs/${encodeURIComponent(deletingId)}`, { method: "DELETE", headers: { "Accept": "application/json" } });
      const data = await response.json().catch(() => null);
      if (generation !== outputsGeneration) return;
      if (!response.ok || !data || data.deleted !== true) {
        throw new Error(localeText("saved-output-delete-failed", "저장한 답변을 삭제하지 못했습니다."));
      }
      const trashed = data.trashed === true;
      if (trashed) {
        activeOutput = null;
        await loadOutputs();
        showTrashNotice(deletingId, deletingTitle);
      } else {
        closeOutput();
        await loadOutputs();
      }
    } catch (error) {
      if (generation !== outputsGeneration) return;
      setStatus(error instanceof Error ? error.message : localeText("saved-output-delete-failed", "저장한 답변을 삭제하지 못했습니다."), "error");
    } finally {
      outputDeleteButton.disabled = activeOutput === null;
      outputRenameButton.disabled = activeOutput === null;
    }
  }

  if (outputsNavButton) outputsNavButton.addEventListener("click", () => {
    if (outputsReady && outputsSection) outputsSection.scrollIntoView({ block: "nearest", behavior: "smooth" });
  });
  // Library.js publishes this when the '저장한 답변' tab opens. Reload from the
  // owner-scoped API so a tab opened after a save shows the current list.
  window.addEventListener("padiem:library-saved-open", () => {
    if (!isAuthenticated()) disableOutputs();
    else if (loadInFlight) savedOpenPending = true;
    else void loadOutputs();
  });
  outputDialogClose.addEventListener("click", closeOutput);
  outputDialog.addEventListener("cancel", (event) => { event.preventDefault(); closeOutput(); });
  outputCopyButton.addEventListener("click", async () => {
    if (!activeOutput) return;
    const copied = await copyText(activeOutput.content);
    setStatus(copied ? "답변을 복사했습니다." : "복사하지 못했습니다.", copied ? "normal" : "error");
  });
  outputDownloadButton.addEventListener("click", () => { if (activeOutput) downloadText(activeOutput.content, activeOutput.title); });
  outputRenameButton.addEventListener("click", renameOutput);
  outputDeleteButton.addEventListener("click", deleteOutput);

  const messageObserver = new MutationObserver(enhanceAllAnswers);
  messageObserver.observe(messageList, { childList: true, subtree: true });
  messageList.addEventListener("padiem:message-lifecycle", enhanceAllAnswers);

  function normalizeAuthProjection() {
    if (!loginButton) return false;
    const raw = loginButton.textContent.trim();
    const accountState = loginButton.closest(".sidebar-account")?.dataset.accountState || "";
    let projectedState = loginButton.dataset.authenticated;
    if (raw === "로그아웃" || raw === "Log out") projectedState = "true";
    else if (raw === "로그인" || raw === "Log in" || raw === "다시 로그인" || raw === "Sign in again") projectedState = "false";
    if (projectedState && loginButton.dataset.authenticated !== projectedState) {
      loginButton.dataset.authenticated = projectedState;
    }
    const authenticated = loginButton.dataset.authenticated === "true" && loginButton.disabled === false;
    const locale = window.__padiemLocale;
    if (locale && typeof locale.text === "function") {
      const expired = accountState === "expired";
      // #5479: an unreachable auth status is not "login not configured"; the
      // button stays reachable and says that the status could not be read.
      const unreachable = accountState === "unreachable";
      const unavailable = accountState === "unavailable" || loginButton.disabled;
      const nextText = locale.text(expired ? "sign-in-again" : authenticated ? "logout" : "login");
      const nextTitle = locale.text(
        expired
          ? "expired-title"
          : unreachable
            ? "login-unreachable-title"
            : unavailable
              ? "login-unavailable-title"
              : authenticated
                ? "logout-title"
                : "login-title"
      );
      if (loginButton.textContent !== nextText) loginButton.textContent = nextText;
      if (loginButton.title !== nextTitle) loginButton.title = nextTitle;
    }
    return authenticated;
  }

  function isAuthenticated() {
    const session = window.PadiemAuthSession?.get();
    const current = session ? session.authenticated : normalizeAuthProjection();
    if (current) lastAuthenticated = true;
    else if (session || (loginButton && loginButton.dataset.authenticated === "false")) lastAuthenticated = false;
    return current;
  }

  function preserveAuthenticatedLocaleProjection() {
    if (!lastAuthenticated || !loginButton || loginButton.disabled) {
      normalizeAuthProjection();
      return;
    }
    if (loginButton.dataset.authenticated !== "true") loginButton.dataset.authenticated = "true";
    normalizeAuthProjection();
  }

  let outputsSession = null;
  function applyOutputsSession() {
    const session = window.PadiemAuthSession?.get();
    const next = session || { authenticated: isAuthenticated(), ownerKey: "" };
    if (outputsSession && outputsSession.authenticated === next.authenticated
        && outputsSession.ownerKey === next.ownerKey) return;
    outputsSession = next;
    lastAuthenticated = next.authenticated;
    // A pending read must not restore another owner's list or dialog.
    outputsGeneration += 1;
    loadInFlight = false;
    savedOpenPending = false;
    outputsLoadingMore = false;
    outputsNextCursor = null;
    disableOutputs();
    if (next.authenticated) {
      // #9565 PR1: 부팅 첫 읽기는 첫 화면 뒤로. 출력 화면을 바로 열면 열기 경로가 loadOutputs를 부른다.
      (window.PadiemBootIdle || { run: (fn) => fn() }).run(() => void loadOutputs());
    }
  }

  window.addEventListener("padiem:auth-state", applyOutputsSession);
  applyOutputsSession();
  if (loginButton) {
    window.addEventListener("padiem:localechange", preserveAuthenticatedLocaleProjection);
  }

  enhanceAllAnswers();
})();
