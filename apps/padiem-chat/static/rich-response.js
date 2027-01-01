(() => {
  "use strict";

  const messageList = document.getElementById("messageList");

  // #7459: the thought panel must render the same markdown as the answer.
  // Both surfaces share this builder, so formatting and HTML safety can never
  // diverge; the caller only ever publishes plain text into it.
  function renderRichText(container, rawText) {
    if (!container) return false;
    const rich = buildRichResponse(rawText);
    while (container.firstChild) container.removeChild(container.firstChild);
    const nodes = Array.from(rich.childNodes || rich.children || []);
    for (const node of nodes) container.appendChild(node);
    const article = container.closest(".assistant-message");
    if (article && lifecycleApi().isCompleted(article)) {
      article.dataset.richResponse = "true";
      attachExcelDownloads(article);
    }
    return true;
  }

  window.PadiemRichResponse = Object.freeze({
    build: buildRichResponse,
    render: renderRichText,
    downloadTableCsv: downloadCsv,
  });

  if (!messageList) return;

  const HEADING_PATTERN = /^(#{1,4})\s+(.+)$/;
  const UNORDERED_PATTERN = /^\s*[-+*]\s+(.+)$/;
  const ORDERED_PATTERN = /^\s*\d+[.)]\s+(.+)$/;
  const QUOTE_PATTERN = /^\s*>\s?(.*)$/;
  const FENCE_PATTERN = /^\s*```([A-Za-z0-9_+.#-]*)\s*$/;
  const FENCE_CLOSE_PATTERN = /^\s*```\s*$/;
  const TABLE_SEPARATOR_CELL = /^:?-{3,}:?$/;
  // #7785: a horizontal rule is three or more of the same marker, spaced or
  // not ("---", "***", "___", "* * *"). Checked before the list patterns
  // so "- - -" is a rule, not a list item.
  const HR_PATTERN = /^\s*(?:(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,})$/;
  const INLINE_PATTERN = /(`[^`\n]+`|\[[^\]\n]+\]\([^)\s]+\)|\*\*\*[^*\n]+\*\*\*|\*\*[^*\n]+\*\*|\*[^*\n]+\*|___[^_\n]+___|__[^_\n]+__|_[^_\n]+_)/g;
  const INLINE_LINK_PATTERN = /^\[([^\]\n]+)\]\(([^)\s]+)\)$/;
  const INLINE_WORD_CHAR_PATTERN = /[\p{L}\p{N}_]/u;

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

  function temporaryLabel(button, label, original) {
    button.textContent = label;
    window.setTimeout(() => {
      if (button.isConnected) button.textContent = original;
    }, 1200);
  }

  function safeTableFilename(index) {
    return `padiem-table-${String(index + 1).padStart(2, "0")}.csv`;
  }

  function csvCell(value) {
    return `"${String(value).replace(/"/g, '""')}"`;
  }

  function downloadCsv(rows, index) {
    const csv = rows.map((row) => row.map(csvCell).join(",")).join("\r\n");
    const blob = new Blob(["\uFEFF", csv], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = safeTableFilename(index);
    anchor.hidden = true;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    URL.revokeObjectURL(url);
  }

  function safeInlineLink(value) {
    if (typeof value !== "string" || !value.trim()) return null;
    let parsed;
    try {
      parsed = new URL(value.trim());
    } catch (_) {
      return null;
    }
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return null;
    if (parsed.username || parsed.password) return null;

    let host = parsed.hostname.toLowerCase().replace(/\.$/, "");
    if (host.startsWith("[") && host.endsWith("]")) host = host.slice(1, -1);
    if (
      !host
      || host === "localhost"
      || host.endsWith(".localhost")
      || host.endsWith(".local")
      || host.endsWith(".internal")
      || host === "::1"
      || host.startsWith("fe80:")
      || host.startsWith("fc")
      || host.startsWith("fd")
      || /^(?:127\.|10\.|169\.254\.|192\.168\.)/.test(host)
    ) {
      return null;
    }
    const private172 = host.match(/^172\.(\d+)\./);
    if (private172) {
      const second = Number(private172[1]);
      if (second >= 16 && second <= 31) return null;
    }
    return parsed.href;
  }

  function appendText(container, value) {
    if (!value) return;
    container.appendChild(document.createTextNode(value));
  }

  function isStandaloneUnderscoreEmphasis(text, index, token) {
    const before = index > 0 ? text[index - 1] : "";
    const after = text[index + token.length] || "";
    return (
      (!before || !INLINE_WORD_CHAR_PATTERN.test(before))
      && (!after || !INLINE_WORD_CHAR_PATTERN.test(after))
    );
  }

  function appendStrongEmphasis(container, token) {
    const strong = document.createElement("strong");
    const emphasis = document.createElement("em");
    emphasis.textContent = token.slice(3, -3);
    strong.appendChild(emphasis);
    container.appendChild(strong);
  }

  function appendInline(container, value) {
    const text = String(value || "");
    let cursor = 0;
    INLINE_PATTERN.lastIndex = 0;
    let match;

    while ((match = INLINE_PATTERN.exec(text)) !== null) {
      appendText(container, text.slice(cursor, match.index));
      const token = match[0];

      if (token.startsWith("`") && token.endsWith("`")) {
        const code = document.createElement("code");
        code.className = "rich-inline-code";
        code.textContent = token.slice(1, -1);
        container.appendChild(code);
      } else if (token.startsWith("***") && token.endsWith("***") && token.length > 6) {
        appendStrongEmphasis(container, token);
      } else if (token.startsWith("**") && token.endsWith("**")) {
        const strong = document.createElement("strong");
        strong.textContent = token.slice(2, -2);
        container.appendChild(strong);
      } else if (
        token.startsWith("___")
        && token.endsWith("___")
        && token.length > 6
        && isStandaloneUnderscoreEmphasis(text, match.index, token)
      ) {
        appendStrongEmphasis(container, token);
      } else if (
        token.startsWith("__")
        && token.endsWith("__")
        && token.length > 4
        && isStandaloneUnderscoreEmphasis(text, match.index, token)
      ) {
        const strong = document.createElement("strong");
        strong.textContent = token.slice(2, -2);
        container.appendChild(strong);
      } else if (
        (token.startsWith("*") && token.endsWith("*") && !token.startsWith("**"))
        || (
          token.startsWith("_")
          && token.endsWith("_")
          && !token.startsWith("__")
          && isStandaloneUnderscoreEmphasis(text, match.index, token)
        )
      ) {
        const emphasis = document.createElement("em");
        emphasis.textContent = token.slice(1, -1);
        container.appendChild(emphasis);
      } else {
        const linkMatch = token.match(INLINE_LINK_PATTERN);
        const safeHref = linkMatch ? safeInlineLink(linkMatch[2]) : null;
        if (linkMatch && safeHref) {
          const anchor = document.createElement("a");
          anchor.textContent = linkMatch[1];
          anchor.href = safeHref;
          anchor.target = "_blank";
          anchor.rel = "noopener noreferrer";
          container.appendChild(anchor);
        } else {
          appendText(container, token);
        }
      }

      cursor = match.index + token.length;
    }

    appendText(container, text.slice(cursor));
  }

  function splitTableRow(line) {
    let value = String(line || "").trim();
    if (!value.includes("|")) return null;
    if (value.startsWith("|")) value = value.slice(1);
    if (value.endsWith("|")) value = value.slice(0, -1);
    const cells = value.split("|").map((cell) => cell.trim());
    // #9647: 구분자 행이 맞는 때만 표가 되며, 한 칸짜리 표는 아래에서
    // 목록·문단으로 바꾼다.
    return cells.length >= 1 ? cells : null;
  }

  function tableAt(lines, index) {
    if (index + 1 >= lines.length) return null;
    const header = splitTableRow(lines[index]);
    const separator = splitTableRow(lines[index + 1]);
    if (!header || !separator || header.length !== separator.length) return null;
    if (!separator.every((cell) => TABLE_SEPARATOR_CELL.test(cell))) return null;

    const rows = [];
    let cursor = index + 2;
    while (cursor < lines.length) {
      if (!lines[cursor].trim()) break;
      const row = splitTableRow(lines[cursor]);
      if (!row || row.length !== header.length) break;
      rows.push(row);
      cursor += 1;
    }
    return { header, rows, nextIndex: cursor };
  }

  function isBlockStart(lines, index) {
    const line = lines[index] || "";
    if (!line.trim()) return true;
    if (FENCE_PATTERN.test(line)) return true;
    if (HR_PATTERN.test(line)) return true;
    if (HEADING_PATTERN.test(line)) return true;
    if (UNORDERED_PATTERN.test(line)) return true;
    if (ORDERED_PATTERN.test(line)) return true;
    if (QUOTE_PATTERN.test(line)) return true;
    return tableAt(lines, index) !== null;
  }

  function appendRule(container) {
    const rule = document.createElement("hr");
    rule.className = "rich-response-rule";
    container.appendChild(rule);
  }

  function appendHeading(container, match) {
    const sourceLevel = match[1].length;
    const heading = document.createElement(`h${Math.min(sourceLevel + 2, 6)}`);
    heading.className = "rich-response-heading";
    appendInline(heading, match[2].trim());
    container.appendChild(heading);
  }

  function appendList(container, lines, startIndex, ordered) {
    const list = document.createElement(ordered ? "ol" : "ul");
    list.className = "rich-response-list";
    const pattern = ordered ? ORDERED_PATTERN : UNORDERED_PATTERN;
    let cursor = startIndex;
    while (cursor < lines.length) {
      const match = lines[cursor].match(pattern);
      if (!match) break;
      const item = document.createElement("li");
      appendInline(item, match[1].trim());
      cursor += 1;
      // #9672: 항목의 이어보기 문단은 항목 안에 넣어 글머리표와 같은
      // 들여쓰기로 보인다(밖에 두면 바깥 문단과 들여쓰기가 어긋난다).
      while (cursor < lines.length && lines[cursor].trim()
          && !isBlockStart(lines, cursor)) {
        const text = document.createElement("p");
        text.className = "rich-response-paragraph";
        appendInline(text, lines[cursor].trim());
        item.appendChild(text);
        cursor += 1;
      }
      // #9650: 빈 줄 뒤에 들여쓴(공백 2칸 이상 또는 탭) 문단도 같은 항목의
      // 문단으로 본다. 빈 줄 뒤 들여쓰지 않은 줄은 목록 밖 문단으로 남는다.
      for (;;) {
        let lookahead = cursor;
        while (lookahead < lines.length && !lines[lookahead].trim()) {
          lookahead += 1;
        }
        if (lookahead === cursor || lookahead >= lines.length) break;
        if (isBlockStart(lines, lookahead)) break;
        if (!/^(?:\t| {2,})/.test(lines[lookahead])) break;
        cursor = lookahead;
        while (cursor < lines.length && lines[cursor].trim()
            && !isBlockStart(lines, cursor)) {
          const text = document.createElement("p");
          text.className = "rich-response-paragraph";
          appendInline(text, lines[cursor].trim());
          item.appendChild(text);
          cursor += 1;
        }
      }
      list.appendChild(item);
    }
    container.appendChild(list);
    return cursor;
  }

  function appendQuote(container, lines, startIndex) {
    const quote = document.createElement("blockquote");
    quote.className = "rich-response-quote";
    const parts = [];
    let cursor = startIndex;
    while (cursor < lines.length) {
      const match = lines[cursor].match(QUOTE_PATTERN);
      if (!match) break;
      parts.push(match[1]);
      cursor += 1;
    }
    appendInline(quote, parts.join("\n").trim());
    container.appendChild(quote);
    return cursor;
  }

  function appendCode(container, lines, startIndex, opener) {
    const language = opener[1] || "";
    const codeLines = [];
    let cursor = startIndex + 1;
    while (cursor < lines.length && !FENCE_CLOSE_PATTERN.test(lines[cursor])) {
      codeLines.push(lines[cursor]);
      cursor += 1;
    }
    if (cursor < lines.length && FENCE_CLOSE_PATTERN.test(lines[cursor])) cursor += 1;

    const section = document.createElement("section");
    section.className = "rich-code-block";
    const header = document.createElement("div");
    header.className = "rich-code-header";
    const label = document.createElement("span");
    label.textContent = language ? language.toUpperCase() : "코드";
    const copy = document.createElement("button");
    copy.type = "button";
    copy.className = "rich-code-copy";
    copy.textContent = "복사";
    const codeText = codeLines.join("\n");
    copy.addEventListener("click", async () => {
      const copied = await copyText(codeText);
      temporaryLabel(copy, copied ? "복사됨" : "복사 실패", "복사");
    });
    header.append(label, copy);

    const pre = document.createElement("pre");
    const code = document.createElement("code");
    if (language) code.dataset.language = language.toLowerCase();
    code.textContent = codeText;
    pre.appendChild(code);
    section.append(header, pre);
    container.appendChild(section);
    return cursor;
  }

  // #9647: 한 칸짜리 표는 표 카드 대신 문단(머리 칸)+목록(행)으로 바꾼다.
  function appendSingleColumnTable(container, tableData) {
    const [header] = tableData.header;
    if (header) {
      const paragraph = document.createElement("p");
      paragraph.className = "rich-response-paragraph";
      appendInline(paragraph, header);
      container.appendChild(paragraph);
    }
    if (tableData.rows.length) {
      const list = document.createElement("ul");
      list.className = "rich-response-list";
      tableData.rows.forEach(([value]) => {
        const item = document.createElement("li");
        appendInline(item, value);
        list.appendChild(item);
      });
      container.appendChild(list);
    }
  }

  function appendTable(container, tableData, tableIndex) {
    const section = document.createElement("section");
    section.className = "rich-table-block";

    const actions = document.createElement("div");
    actions.className = "rich-table-actions";
    const label = document.createElement("span");
    label.textContent = "표";
    const download = document.createElement("button");
    download.type = "button";
    download.className = "rich-table-download";
    download.textContent = "CSV 다운로드";
    const allRows = [tableData.header, ...tableData.rows];
    download.addEventListener("click", () => downloadCsv(allRows, tableIndex));
    actions.append(label, download);

    const scroller = document.createElement("div");
    scroller.className = "rich-table-scroll";
    const table = document.createElement("table");
    const thead = document.createElement("thead");
    const headRow = document.createElement("tr");
    tableData.header.forEach((value) => {
      const th = document.createElement("th");
      th.scope = "col";
      appendInline(th, value);
      headRow.appendChild(th);
    });
    thead.appendChild(headRow);
    table.appendChild(thead);

    if (tableData.rows.length) {
      const tbody = document.createElement("tbody");
      tableData.rows.forEach((row) => {
        const tr = document.createElement("tr");
        row.forEach((value) => {
          const td = document.createElement("td");
          appendInline(td, value);
          tr.appendChild(td);
        });
        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
    }
    scroller.appendChild(table);
    section.append(actions, scroller);
    container.appendChild(section);
  }

  function appendParagraph(container, lines, startIndex) {
    const parts = [];
    let cursor = startIndex;
    while (cursor < lines.length) {
      if (cursor !== startIndex && isBlockStart(lines, cursor)) break;
      if (!lines[cursor].trim()) break;
      parts.push(lines[cursor]);
      cursor += 1;
    }
    const paragraph = document.createElement("p");
    paragraph.className = "rich-response-paragraph";
    appendInline(paragraph, parts.join("\n").trim());
    container.appendChild(paragraph);
    return cursor;
  }

  function buildRichResponse(rawText) {
    const raw = String(rawText || "").replace(/\r\n?/g, "\n");
    const lines = raw.split("\n");
    const container = document.createElement("div");
    container.className = "rich-response";
    let index = 0;
    let tableIndex = 0;

    while (index < lines.length) {
      if (!lines[index].trim()) {
        index += 1;
        continue;
      }

      const fence = lines[index].match(FENCE_PATTERN);
      if (fence) {
        index = appendCode(container, lines, index, fence);
        continue;
      }

      const tableData = tableAt(lines, index);
      if (tableData) {
        if (tableData.header.length === 1) {
          appendSingleColumnTable(container, tableData);
        } else {
          appendTable(container, tableData, tableIndex);
          tableIndex += 1;
        }
        index = tableData.nextIndex;
        continue;
      }

      if (HR_PATTERN.test(lines[index])) {
        appendRule(container);
        index += 1;
        continue;
      }

      const heading = lines[index].match(HEADING_PATTERN);
      if (heading) {
        appendHeading(container, heading);
        index += 1;
        continue;
      }

      if (UNORDERED_PATTERN.test(lines[index])) {
        index = appendList(container, lines, index, false);
        continue;
      }

      if (ORDERED_PATTERN.test(lines[index])) {
        index = appendList(container, lines, index, true);
        continue;
      }

      if (QUOTE_PATTERN.test(lines[index])) {
        index = appendQuote(container, lines, index);
        continue;
      }

      index = appendParagraph(container, lines, index);
    }

    return container;
  }

  function lifecycleApi() {
    return window.PadiemChatLifecycle || {
      states: { COMPLETED: "completed" },
      isCompleted() { return false; },
    };
  }

  // These paragraphs are real statuses rendered around the answer, never the
  // answer itself: enhancing one would duplicate or hide the wrong text.
  const NON_ANSWER_PARAGRAPH_CLASSES = [
    "web-grounding-notice",
    "reference-note",
    "pc-scope-notice",
    "claw-recovery-truth",
  ];

  function isAnswerParagraph(node) {
    if (!node || node.tagName !== "P") return false;
    const classes = typeof node.className === "string" ? node.className.split(/\s+/) : [];
    return !NON_ANSWER_PARAGRAPH_CLASSES.some((name) => classes.includes(name));
  }

  function enhanceAssistantMessage(article) {
    if (!(article instanceof Element) || article.dataset.richResponse === "true") return;
    if (!lifecycleApi().isCompleted(article)) return;
    const content = article.querySelector(".assistant-content");
    if (!content || content.querySelector(".typing") || content.querySelector(".error-box")) return;
    const rawParagraph = Array.from(content.children).find(isAnswerParagraph);
    if (!rawParagraph || typeof rawParagraph.textContent !== "string" || !rawParagraph.textContent.trim()) return;

    try {
      const rich = buildRichResponse(rawParagraph.textContent);
      if (!rich.childElementCount) return;
      // One copy of the answer in the DOM: the raw markdown source moves into
      // an inert <template> (never rendered, never announced, never selected
      // by copy/scan queries) and the rich blocks replace the visible
      // paragraph. The hidden-second-copy contract below was retired: a
      // hidden element still duplicated the text for the DOM itself.
      const source = document.createElement("template");
      source.className = "rich-response-source";
      source.content.appendChild(document.createTextNode(rawParagraph.textContent));
      rawParagraph.replaceWith(source, rich);
      article.dataset.richResponse = "true";
      attachExcelDownloads(article);
    } catch (_) {
      // Keep the original plain-text paragraph visible if rich rendering fails.
    }
  }

  function attachExcelDownloads(article) {
    const conversationId = window.PadiemChatConversationState?.getConversationId?.();
    const messages = messageList
      ? Array.from(messageList.querySelectorAll(".user-message, .assistant-message")) : [];
    const messageNumber = messages.indexOf(article) + 1;
    if (!conversationId || messageNumber < 1) return;
    article.querySelectorAll(".rich-table-block").forEach((block, tableIndex) => {
      const actions = block.querySelector(".rich-table-actions");
      if (!actions || actions.querySelector(".rich-table-xlsx-download")) return;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "rich-table-xlsx-download";
      button.textContent = window.PadiemLocale?.text?.("answer-table-xlsx-download")
        || (document.documentElement.lang === "en" ? "Download Excel" : "엑셀로 받기");
      button.addEventListener("click", async () => {
        try {
          const url = `/api/conversations/${encodeURIComponent(conversationId)}/messages/${messageNumber}/tables/${tableIndex + 1}/xlsx`;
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
      });
      actions.appendChild(button);
    });
  }

  function enhanceAllAnswers() {
    messageList.querySelectorAll(".assistant-message").forEach(enhanceAssistantMessage);
  }

  messageList.addEventListener("padiem:message-lifecycle", (event) => {
    const api = lifecycleApi();
    if (!event.detail || event.detail.state !== api.states.COMPLETED) return;
    const article = event.target instanceof Element ? event.target.closest(".assistant-message") : null;
    if (article) enhanceAssistantMessage(article);
  });

  enhanceAllAnswers();
})();
