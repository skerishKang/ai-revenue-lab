/* A2UI pilot mount (#9655). Draws a fenced a2ui block of a finished Chat
   answer as a card by default; ?a2ui=off turns it off. No renderer, invalid
   JSON or any reported problem: the original code block stays exactly as
   rich-response.js drew it. Nothing is stored or sent. */
(() => {
  "use strict";

  const messageList = document.getElementById("messageList");
  if (!messageList) return;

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

  // #9932: schedule-card check cells that carry an item id (☑appointment:…)
  // become real checkboxes backed by the calendar completion API. Cells
  // without an id (older cards) stay plain text, and an item the signed-in
  // user cannot read (another owner's card) falls back to static text.
  const SCHEDULE_HEADERS = ["완료", "날짜", "시간", "제목"];
  const SCHEDULE_CELL = /^([☑☐])((appointment|work_log):[A-Za-z0-9_-]+)?$/;
  const completionState = new Map();

  function setCheckState(button, completed) {
    button.textContent = completed ? "☑" : "☐";
    button.setAttribute("aria-checked", completed ? "true" : "false");
  }

  function makeStatic(cell, completed) {
    const span = document.createElement("span");
    span.textContent = completed ? "☑" : "☐";
    cell.replaceChildren(span);
  }

  async function hydrateCheck(button, cell, kind, id, key) {
    try {
      const tz = (Intl.DateTimeFormat().resolvedOptions().timeZone) || "UTC";
      const itemId = kind === "appointment" ? `item_apt_${id}` : `item_log_${id}`;
      const res = await fetch(`/api/calendar/items/${itemId}?timezone=${encodeURIComponent(tz)}`);
      if (!res.ok) {
        makeStatic(cell, button.getAttribute("aria-checked") === "true");
        return;
      }
      const data = await res.json().catch(() => null);
      const item = (data && data.detail && (data.detail.item || data.detail)) || {};
      const completed = Boolean(item.completed_at);
      completionState.set(key, completed);
      setCheckState(button, completed);
    } catch (_) {
      // Keep the model-drawn state; a later click still reports honestly.
    }
  }

  function enhanceScheduleCards(host) {
    if (typeof fetch !== "function") return;
    host.querySelectorAll("table.a2ui-table").forEach((table) => {
      const heads = Array.from(table.querySelectorAll("thead th")).map((th) => th.textContent);
      if (heads.length !== SCHEDULE_HEADERS.length || heads.some((h, i) => h !== SCHEDULE_HEADERS[i])) return;
      table.querySelectorAll("tbody tr").forEach((row) => {
        const cell = row.querySelector("td");
        if (!cell) return;
        const match = SCHEDULE_CELL.exec(cell.textContent || "");
        if (!match || !match[2]) return;
        const sep = match[2].indexOf(":");
        const kind = match[2].slice(0, sep);
        const id = match[2].slice(sep + 1);
        const key = `${kind}:${id}`;
        const button = document.createElement("button");
        button.type = "button";
        button.className = "a2ui-schedule-check a2ui-button a2ui-button--borderless";
        button.setAttribute("role", "checkbox");
        button.setAttribute("aria-label", "완료 상태");
        button.dataset.calendarKind = kind;
        button.dataset.calendarId = id;
        setCheckState(button, match[1] === "☑");
        cell.replaceChildren(button);
        if (completionState.has(key)) {
          setCheckState(button, completionState.get(key));
        } else {
          hydrateCheck(button, cell, kind, id, key);
        }
        button.addEventListener("click", async () => {
          if (button.disabled) return;
          const next = button.getAttribute("aria-checked") !== "true";
          button.disabled = true;
          try {
            const base = kind === "appointment" ? "/api/calendar/appointments" : "/api/calendar/work-logs";
            const res = await fetch(`${base}/${encodeURIComponent(id)}/completion`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ completed: next }),
            });
            if (!res.ok) {
              if (res.status === 403 || res.status === 404) {
                makeStatic(cell, button.getAttribute("aria-checked") === "true");
              }
              return;
            }
            completionState.set(key, next);
            setCheckState(button, next);
          } catch (_) {
            // Keep the drawn state; the save simply did not happen.
          } finally {
            if (button.isConnected) button.disabled = false;
          }
        });
      });
    });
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
      if (result.ok) {
        block.replaceWith(host);
        enhanceScheduleCards(host);
      }
    });
  }

  messageList.addEventListener("padiem:message-lifecycle", (event) => {
    if (!event.detail || event.detail.state !== lifecycleApi().states.COMPLETED) return;
    mount(event.target instanceof Element ? event.target.closest(".assistant-message") : null);
  });

  messageList.querySelectorAll(".assistant-message").forEach(mount);
})();
