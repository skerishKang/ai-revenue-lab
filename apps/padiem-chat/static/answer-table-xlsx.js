/* #10675: the Excel download button for answer tables. It lives outside
   rich-response.js so the renderer keeps its parse/render-only contract —
   the network call never sits inside the renderer. */
(() => {
  "use strict";

  function messageNumberFor(article) {
    const messageList = document.getElementById("messageList");
    if (!messageList) return 0;
    const messages = Array.from(
      messageList.querySelectorAll(".user-message, .assistant-message"),
    );
    return messages.indexOf(article) + 1;
  }

  async function downloadTable(button, url) {
    try {
      const response = await fetch(url, { credentials: "include" });
      if (!response.ok) throw new Error("download failed");
      const blob = await response.blob();
      const anchor = document.createElement("a");
      anchor.href = URL.createObjectURL(blob);
      const disposition = response.headers.get("Content-Disposition") || "";
      const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i);
      anchor.download = encoded ? decodeURIComponent(encoded[1]) : "표.xlsx";
      anchor.click();
      URL.revokeObjectURL(anchor.href);
    } catch (_) {
      button.textContent = document.documentElement.lang === "en"
        ? "Could not create the Excel file. Please try again."
        : "엑셀 파일을 만들지 못했습니다. 다시 눌러 주세요.";
    }
  }

  function attach(article) {
    const conversationId = window.PadiemChatConversationState?.getConversationId?.();
    const messageNumber = messageNumberFor(article);
    if (!conversationId || messageNumber < 1) return;
    // #10681: answers carrying an a2ui card put their table in .a2ui-table-block;
    // its CSV button sits in the same .rich-table-actions row. Both kinds are
    // counted in one order, the same order the server reads the stored answer.
    article.querySelectorAll(".rich-table-block, .a2ui-table-block").forEach((block, tableIndex) => {
      const actions = block.querySelector(".rich-table-actions");
      if (!actions || actions.querySelector(".rich-table-xlsx-download")) return;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "rich-table-xlsx-download";
      button.textContent = window.PadiemLocale?.text?.("answer-table-xlsx-download")
        || (document.documentElement.lang === "en" ? "Download Excel" : "엑셀로 받기");
      button.addEventListener("click", () => downloadTable(
        button,
        `/api/conversations/${encodeURIComponent(conversationId)}`
          + `/messages/${messageNumber}/tables/${tableIndex + 1}/xlsx`,
      ));
      actions.appendChild(button);
    });
  }

  window.PadiemAnswerTableXlsx = Object.freeze({ attach });
})();