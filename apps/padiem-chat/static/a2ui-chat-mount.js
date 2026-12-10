/* A2UI pilot mount (#9655). Draws a fenced a2ui block of a finished Chat
   answer as a card, only when the page address carries a2ui=on. No flag, no
   renderer, invalid JSON or any reported problem: the original code block
   stays exactly as rich-response.js drew it. Nothing is stored or sent. */
(() => {
  "use strict";

  const messageList = document.getElementById("messageList");
  if (!messageList) return;

  function enabled() {
    try {
      return new URLSearchParams(window.location.search).get("a2ui") === "on";
    } catch (_) {
      return false;
    }
  }

  function copyText(text) {
    const api = window.PadiemAnswerCopy || window.SharedAnswerCopy;
    return api && typeof api.copyText === "function" ? api.copyText(text) : false;
  }

  function lifecycleApi() {
    return window.PadiemChatLifecycle || { states: { COMPLETED: "completed" } };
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
      const result = renderer.render(host, parsed.messages, { strict: true, copyText });
      if (result.ok) block.replaceWith(host);
    });
  }

  messageList.addEventListener("padiem:message-lifecycle", (event) => {
    if (!event.detail || event.detail.state !== lifecycleApi().states.COMPLETED) return;
    mount(event.target instanceof Element ? event.target.closest(".assistant-message") : null);
  });

  messageList.querySelectorAll(".assistant-message").forEach(mount);
})();
