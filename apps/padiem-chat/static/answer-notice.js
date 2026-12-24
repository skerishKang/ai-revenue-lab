(() => {
  "use strict";
  // Two honest lines under an answer: it did not arrive in full, or it was not
  // saved. The server decides both; this module only shows them. Continuing uses
  // the existing continue button, which the conversation module hands over.
  let tools = null;
  function use(conversationTools) {
    tools = conversationTools;
  }

  function noteElement(text) {
    const note = document.createElement("p");
    note.className = "reference-note partial-answer-notice";
    note.setAttribute("role", "status");
    note.textContent = text;
    return note;
  }

  function renderSave(content, data) {
    const text = data && typeof data.save_notice === "string" ? data.save_notice : "";
    if (!content || !text.trim()) return null;
    return content.appendChild(noteElement(text));
  }

  function renderIncomplete(article, data, answer) {
    if (!tools) return;
    const content = article.querySelector(".assistant-content");
    const shown = tools.answerParagraph(content);
    const body = tools.markdownAnswerBody(article, answer, shown);
    if (shown && body !== shown) shown.replaceWith(body);
    const conversationId = data.continuable === true && typeof data.conversation_id === "string"
      ? data.conversation_id : null;
    const note = noteElement(tools.uiT(conversationId ? "answer-incomplete-continue" : "answer-incomplete"));
    content.appendChild(note);
    // The status card reads this mark, so a cut answer never says the work is done.
    article.dataset.answerIncomplete = "true";
    if (!conversationId) return;
    const actions = document.createElement("div");
    const finished = {
      remove() {
        delete article.dataset.answerIncomplete;
        window.PadiemChatLifecycle?.renderTurnStateChip?.(article, { turn_status: "complete" });
      },
    };
    tools.wirePartialContinuation(article, body, answer, conversationId, actions, [note, actions, finished]);
    content.appendChild(actions);
  }

  window.PadiemAnswerNotice = Object.freeze({ use, renderSave, renderIncomplete });
})();
