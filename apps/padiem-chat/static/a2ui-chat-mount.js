/* A2UI pilot mount (#9655). Draws a fenced a2ui block of a finished Chat
   answer as a card by default; ?a2ui=off turns it off. No renderer, invalid
   JSON or any reported problem: the original code block stays exactly as
   rich-response.js drew it. A card action event only returns its short
   answer as the next user message through the existing composer send path;
   the card itself never executes an action. */
(() => {
  "use strict";

  const messageList = document.getElementById("messageList");
  if (!messageList) return;
  const answersByHost = new WeakMap();

  function enabled() {
    try {
      return new URLSearchParams(window.location.search).get("a2ui") !== "off";
    } catch (_) {
      return true;
    }
  }

  function copyText(text) {
    const api = window.PadiemAnswerCopy || window.SharedAnswerCopy;
    return api && typeof api.copyText === "function" ? api.copyText(text) : false;
  }

  function lifecycleApi() {
    return window.PadiemChatLifecycle || { states: { COMPLETED: "completed" } };
  }

  function conversationState() {
    return window.PadiemChatConversationState || null;
  }

  function activeConversationId() {
    const state = conversationState();
    return state && typeof state.getConversationId === "function" ? state.getConversationId() || "" : "";
  }

  function readPath(data, path) {
    if (typeof path !== "string" || path[0] !== "/" || !data || typeof data !== "object") return undefined;
    let cursor = data;
    const parts = path.slice(1).split("/");
    for (const part of parts) {
      const key = part.replace(/~1/g, "/").replace(/~0/g, "~");
      if (!Object.prototype.hasOwnProperty.call(cursor, key)) return undefined;
      cursor = cursor[key];
      if (cursor === null || typeof cursor !== "object") return undefined;
    }
    return cursor;
  }

  function resolveText(value, data) {
    if (typeof value === "string") return value;
    if (value && typeof value === "object" && typeof value["@path"] === "string") {
      const resolved = readPath(data, value["@path"]);
      return resolved === undefined || resolved === null ? "" : String(resolved);
    }
    return "";
  }

  // Every short answer this card can send, read from its own JSON so a
  // reopened conversation can disable a card whose next user message is it.
  function collectAnswers(messages) {
    const answers = new Set();
    const byComponent = new Map();
    const surfaces = new Map();
    messages.forEach((message) => {
      if (!message || typeof message !== "object") return;
      const created = message.createSurface;
      if (created && typeof created.surfaceId === "string") {
        const components = new Map();
        (Array.isArray(created.components) ? created.components : []).forEach((item) => {
          if (item && typeof item.id === "string") components.set(item.id, item);
        });
        surfaces.set(created.surfaceId, {
          data: created.dataModel && typeof created.dataModel === "object" ? created.dataModel : {},
          components,
        });
      }
      const updated = message.updateComponents;
      if (updated && surfaces.has(updated.surfaceId) && Array.isArray(updated.components)) {
        const surface = surfaces.get(updated.surfaceId);
        updated.components.forEach((item) => {
          if (item && typeof item.id === "string") surface.components.set(item.id, item);
        });
      }
    });
    surfaces.forEach((surface) => {
      surface.components.forEach((def, id) => {
        if (!def || def.component !== "Button" || !def.action || !def.action.event) return;
        const event = typeof def.action.event === "object" ? def.action.event : {};
        let answer = resolveText(event.userMessage, surface.data);
        if (!answer && typeof def.child === "string") {
          const label = surface.components.get(def.child);
          if (label && label.component === "Text") answer = resolveText(label.text, surface.data);
        }
        answer = answer.trim();
        if (!answer) return;
        answers.add(answer);
        byComponent.set(id, answer);
      });
    });
    return { answers, byComponent };
  }

  function nextUserText(article) {
    let node = article.nextElementSibling;
    while (node) {
      if (node.classList && node.classList.contains("user-message")) {
        const bubble = node.querySelector(".message-bubble") || node;
        return (bubble.textContent || "").trim();
      }
      if (node.classList && node.classList.contains("assistant-message")) return "";
      node = node.nextElementSibling;
    }
    return "";
  }

  function disableCard(host) {
    host.dataset.a2uiAnswered = "true";
    host.querySelectorAll("button").forEach((button) => {
      button.disabled = true;
      button.setAttribute("aria-disabled", "true");
    });
  }

  function refreshAnswered() {
    messageList.querySelectorAll(".a2ui-host").forEach((host) => {
      if (host.dataset.a2uiAnswered === "true") return;
      const entry = answersByHost.get(host);
      const article = host.closest(".assistant-message");
      if (!entry || !article) return;
      const reply = nextUserText(article);
      if (reply && entry.answers.has(reply)) disableCard(host);
    });
  }

  async function sendAnswer(answer, cardConversationId) {
    const state = conversationState();
    if (cardConversationId && state && typeof state.getConversationId === "function"
      && state.getConversationId() !== cardConversationId) {
      const opener = window.PadiemChatConversationOpener;
      if (opener && typeof opener.open === "function") {
        try {
          await opener.open(cardConversationId);
        } catch (_) {}
      }
      if (state.getConversationId() !== cardConversationId && typeof state.setConversationId === "function") {
        state.setConversationId(cardConversationId);
      }
    }
    const input = document.getElementById("messageInput");
    const form = document.getElementById("composerForm");
    if (!input || !form) return;
    input.value = answer;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    if (typeof form.requestSubmit === "function") form.requestSubmit();
    else form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
  }

  function mount(article) {
    const renderer = window.PadiemA2ui;
    if (!renderer || !enabled() || !(article instanceof Element)) return;
    const blocks = article.querySelectorAll('.assistant-content .rich-response code[data-language="a2ui"]');
    blocks.forEach((code) => {
      const block = code.closest(".rich-code-block");
      if (!block) return;
      const parsed = renderer.parse(code.textContent);
      if (parsed.error) return;
      const host = document.createElement("div");
      host.className = "a2ui-host";
      const conversationId = activeConversationId();
      const answers = collectAnswers(parsed.messages);
      let answered = false;
      const onAction = (payload) => {
        if (answered || host.dataset.a2uiAnswered === "true") return;
        const action = payload && payload.action;
        if (!action) return;
        const answer = (typeof action.userMessage === "string" ? action.userMessage.trim() : "")
          || answers.byComponent.get(action.sourceComponentId) || "";
        if (!answer) return;
        answered = true;
        disableCard(host);
        void sendAnswer(answer, conversationId);
      };
      const result = renderer.render(host, parsed.messages, { strict: true, copyText, onAction });
      if (!result.ok) return;
      answersByHost.set(host, answers);
      block.replaceWith(host);
      refreshAnswered();
    });
  }

  messageList.addEventListener("padiem:message-lifecycle", (event) => {
    if (!event.detail || event.detail.state !== lifecycleApi().states.COMPLETED) return;
    mount(event.target instanceof Element ? event.target.closest(".assistant-message") : null);
  });

  if (typeof MutationObserver === "function") {
    new MutationObserver((records) => {
      const addedUser = records.some((record) =>
        Array.from(record.addedNodes).some((node) =>
          node.classList && node.classList.contains("user-message")));
      if (addedUser) refreshAnswered();
    }).observe(messageList, { childList: true });
  }

  messageList.querySelectorAll(".assistant-message").forEach(mount);
})();
