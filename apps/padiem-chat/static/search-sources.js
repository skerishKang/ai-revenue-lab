(() => {
  "use strict";

  function publicSourceUrl(value) {
    if (typeof value !== "string" || !value.trim()) return null;
    try {
      const url = new URL(value);
      if (url.protocol !== "http:" && url.protocol !== "https:") return null;
      return url;
    } catch (_) {
      return null;
    }
  }

  // #7784: when the answer itself cites evidence ([1], [2], ...), the
  // visible list is only those citations, so an unused retrieval never
  // appears. When the answer has no citation at all, or its text cannot be
  // read, the renderer keeps the old behavior and shows the validated set:
  // a missing citation mark must never hide the sources.
  function answerTextForSources(content) {
    const template = content.querySelector("template.rich-response-source");
    const templateText = template && template.content
      && typeof template.content.textContent === "string"
      ? template.content.textContent : "";
    if (templateText) return templateText;
    const rich = content.querySelector(".rich-response");
    if (rich && typeof rich.textContent === "string" && rich.textContent.trim()) {
      return rich.textContent;
    }
    const paragraphs = Array.from(content.querySelectorAll("p"))
      .filter((node) => node.textContent && node.textContent.trim())
      .map((node) => node.textContent);
    if (!paragraphs.length) return null;
    return paragraphs.join("\n");
  }

  function citedSourceNumbers(answerText) {
    const cited = new Set();
    // A single bracket can cite multiple evidence positions: [1, 2] or [1,2,3].
    const pattern = /\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\]/g;
    let match;
    while ((match = pattern.exec(answerText)) !== null) {
      for (const token of match[1].split(",")) {
        const number = Number(token.trim());
        if (Number.isInteger(number) && number >= 1) cited.add(number);
      }
    }
    return cited;
  }

  function renderResearchSummary(content, research) {
    if (!research || typeof research !== "object") return;
    const searches = Number.isInteger(research.searches_completed) ? research.searches_completed : 0;
    const sources = Number.isInteger(research.source_count) ? research.source_count : 0;
    const summary = document.createElement("p");
    summary.className = "research-summary";
    summary.textContent = `심층 리서치 · 검색 ${searches}회 · 출처 ${sources}개${research.status === "partial" ? " · 일부 자료는 가져오지 못했습니다" : ""}`;
    content.appendChild(summary);
  }

  function formatSourceDate(value) {
    const parsed = new Date(value);
    if (Number.isNaN(parsed.getTime())) return value;
    const locale = document.documentElement?.lang
      || (typeof navigator !== "undefined" ? navigator.language : "")
      || "ko-KR";
    try {
      return new Intl.DateTimeFormat(locale, {
        month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
        hour12: false,
      }).format(parsed);
    } catch (_) {
      return parsed.toLocaleString();
    }
  }

  function renderSources(article, evidence, research = null) {
    if (!(article instanceof Element) || !article.isConnected || !Array.isArray(evidence)) return;
    const content = article.querySelector(".assistant-content");
    if (!content || content.querySelector(".error-box")) return;

    const existingSources = content.querySelector(".answer-sources");
    if (existingSources) existingSources.remove();
    const existingSummary = content.querySelector(".research-summary");
    if (existingSummary) existingSummary.remove();

    if (research) renderResearchSummary(content, research);

    const answerText = answerTextForSources(content);
    const cited = answerText === null ? null : citedSourceNumbers(answerText);
    const citedOnly = cited && cited.size ? cited : null; // filter only when something was cited
    const safeItems = evidence
      .slice(0, 10)
      .map((item, index) => ({ item, index, url: publicSourceUrl(item && item.url) }))
      .filter((entry) => entry.item && entry.url && (citedOnly === null || citedOnly.has(entry.index + 1)));
    if (!safeItems.length) return;

    // #9672: 출처 목록은 기본으로 접어 둔다(details라 클릭 처리가 없다).
    const section = document.createElement("details");
    section.className = "answer-sources";
    section.setAttribute("aria-label", "답변 출처");

    const heading = document.createElement("summary");
    heading.className = "answer-sources-title answer-sources-toggle";
    heading.textContent = `출처 ${safeItems.length}`;
    // #9649: 펼침 상태를 단추에 그대로 표시한다.
    heading.setAttribute("aria-expanded", "false");
    section.addEventListener?.("toggle", () => {
      heading.setAttribute("aria-expanded", String(section.open));
    });

    const list = document.createElement("ol");
    list.className = "answer-sources-list";

    safeItems.forEach(({ item, index, url }) => {
      const row = document.createElement("li");
      row.className = "answer-source-item";

      const anchor = document.createElement("a");
      anchor.className = "answer-source-link";
      anchor.href = url.href;
      anchor.target = "_blank";
      anchor.rel = "noopener noreferrer";

      const number = document.createElement("span");
      number.className = "answer-source-number";
      number.textContent = `[${index + 1}]`;

      const copy = document.createElement("span");
      copy.className = "answer-source-copy";

      const title = document.createElement("strong");
      title.textContent = typeof item.title === "string" && item.title.trim() ? item.title.trim() : url.hostname;

      const host = document.createElement("small");
      host.textContent = url.hostname;

      copy.append(title, host);
      if (typeof item.retrieved_at === "string" && item.retrieved_at.trim()) {
        const retrieved = document.createElement("small");
        retrieved.className = "answer-source-retrieved-at";
        const rawDate = item.retrieved_at.trim();
        retrieved.textContent = formatSourceDate(rawDate);
        retrieved.title = rawDate;
        copy.append(retrieved);
      }
      anchor.append(number, copy);
      row.appendChild(anchor);
      list.appendChild(row);
    });

    section.append(heading, list);
    content.appendChild(section);
  }

  // The server-selected search path sends evidence with the completed answer.
  // This module only renders that validated evidence; it never changes requests.
  window.PadiemSearchSources = Object.freeze({ render: renderSources });
})();
