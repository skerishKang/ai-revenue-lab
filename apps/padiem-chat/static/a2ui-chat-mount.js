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
  const CHOICE_COPY = Object.freeze({
    ko: { selected: "선택됨" },
    en: { selected: "Selected" },
  });
  const INPUT_COPY = Object.freeze({
    ko: {
      required: "이 칸을 채워 주세요",
      sent: "보냄",
      notice: "민감한 정보는 넣지 마세요",
    },
    en: {
      required: "Please fill in this field",
      sent: "Sent",
      notice: "Do not enter sensitive information",
    },
  });

  const PROGRESS_COPY = Object.freeze({
    ko: Object.freeze({ pending: "대기", active: "진행 중", done: "완료", failed: "실패", stopped: "멈춤" }),
    en: Object.freeze({ pending: "Pending", active: "In progress", done: "Done", failed: "Failed", stopped: "Stopped" }),
  });
  const FALLBACK_COPY = Object.freeze({
    ko: { failed: "선택 카드를 보여 주지 못했어요. 글로 답해 주세요." },
    en: { failed: "I couldn't show the choice card. Please answer in words." },
  });

  function locale() {
    const current = window.__padiemLocale &&
      typeof window.__padiemLocale.getCurrent === "function"
      ? window.__padiemLocale.getCurrent()
      : (document.documentElement && document.documentElement.lang) || "ko";
    return String(current).toLowerCase().startsWith("en") ? "en" : "ko";
  }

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

  function downloadTableCsv(rows, index) {
    const api = window.PadiemRichResponse;
    if (!api || typeof api.downloadTableCsv !== "function") return false;
    api.downloadTableCsv(rows, index);
    return true;
  }

  // The drawing module is fetched from this site only when an answer holds a chart.
  let chartModule = null;
  function loadChart() {
    if (!chartModule) {
      chartModule = new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = "./a2ui-chart.js";
        script.addEventListener("load", resolve, { once: true });
        script.addEventListener("error", () => { chartModule = null; reject(new Error("A2UI_CHART_LOAD")); }, { once: true });
        document.head.appendChild(script);
      });
    }
    return chartModule;
  }

  function lifecycleApi() {
    return window.PadiemChatLifecycle || { states: { COMPLETED: "completed", FAILED: "failed", CANCELLED: "cancelled", TIMED_OUT: "timed_out" } };
  }
  function progressOutcome(article, state) {
    const s = lifecycleApi().states || {};
    if (article && article.querySelector && article.querySelector(".partial-answer-notice, .partial-answer-error")) return "stopped";
    return state === s.COMPLETED ? "completed" : [s.FAILED, s.CANCELLED, s.TIMED_OUT].includes(state) ? "stopped" : "";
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

  function writePath(data, path, value) {
    if (typeof path !== "string" || path[0] !== "/" || !data || typeof data !== "object") return;
    const parts = path.slice(1).split("/").map((part) => part.replace(/~1/g, "/").replace(/~0/g, "~"));
    let cursor = data;
    for (let i = 0; i < parts.length - 1; i += 1) {
      const key = parts[i];
      if (!cursor[key] || typeof cursor[key] !== "object") cursor[key] = {};
      cursor = cursor[key];
    }
    const last = parts[parts.length - 1];
    if (value === null) delete cursor[last];
    else cursor[last] = value;
  }

  function resolveText(value, data) {
    if (typeof value === "string") return value;
    if (value && typeof value === "object" && typeof value["@path"] === "string") {
      const resolved = readPath(data, value["@path"]);
      return resolved === undefined || resolved === null ? "" : String(resolved);
    }
    return "";
  }

  // Every short answer this card can send: the shown label of a Button whose
  // action is an event, read from its child Text and the surface data at draw
  // time. The click handler never reads a payload's userMessage again.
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
      const model = message.updateDataModel;
      if (model && surfaces.has(model.surfaceId)) {
        writePath(surfaces.get(model.surfaceId).data, model.path, model.value === undefined ? null : model.value);
      }
    });
    surfaces.forEach((surface) => {
      surface.components.forEach((def, id) => {
        if (!def || def.component !== "Button" || !def.action || !def.action.event) return;
        let answer = "";
        if (typeof def.child === "string") {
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

  function markSelected(host, answer, componentId) {
    const buttons = Array.from(host.querySelectorAll("button"));
    const button = buttons.find((node) =>
      componentId && node.getAttribute("data-a2ui-component-id") === componentId)
      || buttons.find((node) => (node.textContent || "").trim() === answer);
    if (!button) return;
    const copy = CHOICE_COPY[locale()];
    button.setAttribute("aria-pressed", "true");
    button.classList.add("a2ui-button--primary");
    button.setAttribute("aria-label", copy.selected + ": " + answer);
    const card = host.querySelector(".a2ui-card") || host;
    if (card.querySelector("[data-a2ui-selected]")) return;
    const status = document.createElement("p");
    status.className = "a2ui-text a2ui-text--caption";
    status.setAttribute("data-a2ui-selected", "true");
    status.textContent = copy.selected + ": " + answer;
    card.appendChild(status);
  }

  function disableCard(host, answer, componentId) {
    host.dataset.a2uiAnswered = "true";
    host.querySelectorAll("button").forEach((button) => {
      button.disabled = true;
      button.setAttribute("aria-disabled", "true");
    });
    if (answer) markSelected(host, answer, componentId || "");
  }

  function inputFields(host) {
    return Array.from(host.querySelectorAll("input[data-a2ui-input]"));
  }

  function addInputNotice(host) {
    if (!inputFields(host).length || host.querySelector("[data-a2ui-input-notice]")) return;
    const card = host.querySelector(".a2ui-card") || host;
    const notice = document.createElement("p");
    notice.className = "a2ui-text a2ui-text--caption";
    notice.setAttribute("data-a2ui-input-notice", "true");
    notice.textContent = INPUT_COPY[locale()].notice;
    card.appendChild(notice);
  }

  function setFieldError(field, message) {
    const wrap = field.closest("[data-a2ui-field]") || field.parentElement;
    const error = wrap ? wrap.querySelector("[data-a2ui-input-error]") : null;
    if (!error) return;
    error.textContent = message || "";
    error.hidden = !message;
    if (message) field.setAttribute("aria-invalid", "true");
    else field.removeAttribute("aria-invalid");
  }

  function submitInputCard(host) {
    const copy = INPUT_COPY[locale()];
    const fields = inputFields(host);
    const parts = [];
    let firstMissing = null;
    fields.forEach((field) => {
      const label = field.getAttribute("data-a2ui-input-label") || "";
      const required = field.getAttribute("data-a2ui-input-required") === "true";
      const value = String(field.value || "").trim();
      if (required && !value) {
        setFieldError(field, copy.required);
        if (!firstMissing) firstMissing = field;
        return;
      }
      setFieldError(field, "");
      if (value) parts.push(label + ": " + value);
    });
    if (firstMissing) {
      firstMissing.focus();
      return null;
    }
    if (!parts.length) {
      if (fields[0]) {
        setFieldError(fields[0], copy.required);
        fields[0].focus();
      }
      return null;
    }
    return parts.join("\n");
  }

  function markSent(host, composed) {
    const card = host.querySelector(".a2ui-card") || host;
    if (card.querySelector("[data-a2ui-sent]")) return;
    const status = document.createElement("p");
    status.className = "a2ui-text a2ui-text--caption";
    status.setAttribute("data-a2ui-sent", "true");
    status.textContent = INPUT_COPY[locale()].sent + "\n" + composed;
    card.appendChild(status);
  }

  function lockInputCard(host, composed) {
    host.dataset.a2uiAnswered = "true";
    inputFields(host).forEach((field) => {
      field.disabled = true;
      field.setAttribute("aria-disabled", "true");
    });
    host.querySelectorAll("button").forEach((button) => {
      button.disabled = true;
      button.setAttribute("aria-disabled", "true");
    });
    if (composed) markSent(host, composed);
  }

  function matchInputReply(reply, fields) {
    const labels = fields.map((field) => field.getAttribute("data-a2ui-input-label") || "");
    if (!labels.length || labels.some((label) => !label)) return null;
    const parsed = new Map();
    const lines = reply.split(/\r?\n/).filter((line) => line.length);
    for (const line of lines) {
      const label = labels.find((candidate) => line.startsWith(candidate + ": "));
      if (!label || parsed.has(label)) return null;
      parsed.set(label, line.slice(label.length + 2));
    }
    if (!parsed.size) return null;
    for (let i = 0; i < fields.length; i += 1) {
      const required = fields[i].getAttribute("data-a2ui-input-required") === "true";
      if (required && !parsed.has(labels[i])) return null;
    }
    return parsed;
  }

  function refreshAnswered() {
    messageList.querySelectorAll(".a2ui-host").forEach((host) => {
      if (host.dataset.a2uiAnswered === "true") return;
      const entry = answersByHost.get(host);
      const article = host.closest(".assistant-message");
      if (!entry || !article) return;
      const reply = nextUserText(article);
      if (!reply) return;
      if (entry.inputs) {
        const fields = inputFields(host);
        const parsed = matchInputReply(reply, fields);
        if (!parsed) return;
        fields.forEach((field) => {
          const label = field.getAttribute("data-a2ui-input-label") || "";
          if (parsed.has(label)) field.value = parsed.get(label);
        });
        lockInputCard(host, reply);
        return;
      }
      if (entry.answers.has(reply)) {
        const selected = Array.from(entry.byComponent.entries())
          .find(([, value]) => value === reply);
        disableCard(host, reply, selected ? selected[0] : "");
      }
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
      // Keep the model-drawn state; later click still reports honestly.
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

  function fallbackNode(parts) {
    const wrap = document.createElement("div");
    wrap.className = "a2ui-fallback";
    parts.lines.forEach((text) => {
      const line = document.createElement("p");
      line.className = "a2ui-text";
      line.textContent = text;
      wrap.appendChild(line);
    });
    if (parts.options.length) {
      const list = document.createElement("ul");
      parts.options.forEach((text) => {
        const item = document.createElement("li");
        item.textContent = text;
        list.appendChild(item);
      });
      wrap.appendChild(list);
    }
    return wrap;
  }

  function mount(article, outcome) {
    const renderer = window.PadiemA2ui;
    if (!renderer || !(article instanceof Element)) return;
    const blocks = article.querySelectorAll('.assistant-content .rich-response code[data-language="a2ui"]');
    let failedWithoutText = false;
    const showFallback = (block, source) => {
      const parts = renderer.fallbackParts ? renderer.fallbackParts(source) : null;
      if (parts) {
        block.replaceWith(fallbackNode(parts));
      } else {
        block.remove();
        failedWithoutText = true;
      }
    };
    blocks.forEach((code) => {
      const block = code.closest(".rich-code-block");
      if (!block) return;
      if (!enabled()) {
        showFallback(block, code.textContent);
        return;
      }
      const parsed = renderer.parse(code.textContent);
      if (parsed.error) {
        showFallback(block, code.textContent);
        return;
      }
      const host = document.createElement("div");
      host.className = "a2ui-host";
      const conversationId = activeConversationId();
      const answers = collectAnswers(parsed.messages);
      let answered = false;
      const onAction = (payload) => {
        if (answered || host.dataset.a2uiAnswered === "true") return;
        const action = payload && payload.action;
        if (!action) return;
        if (inputFields(host).length) {
          const composed = submitInputCard(host);
          if (!composed) return;
          answered = true;
          lockInputCard(host, composed);
          void sendAnswer(composed, conversationId);
          return;
        }
        const answer = answers.byComponent.get(action.sourceComponentId) || "";
        if (!answer) return;
        answered = true;
        disableCard(host, answer, action.sourceComponentId);
        void sendAnswer(answer, conversationId);
      };
      const result = renderer.render(host, parsed.messages, { strict: true, copyText, onAction,
        downloadCsv: downloadTableCsv, loadChart, labels: { progress: PROGRESS_COPY[locale()] },
        progressOutcome: outcome || "completed" });
      if (!result.ok) {
        showFallback(block, code.textContent);
        return;
      }
      const hasInputs = Boolean(inputFields(host).length);
      if (hasInputs) addInputNotice(host);
      answersByHost.set(host, hasInputs ? Object.assign({}, answers, { inputs: true }) : answers);
      block.replaceWith(host);
      enhanceScheduleCards(host);
      refreshAnswered();
    });
    if (failedWithoutText) {
      const content = article.querySelector(".assistant-content");
      if (content && !content.textContent.trim() && !content.querySelector("[data-a2ui-fallback-notice]")) {
        const notice = document.createElement("p");
        notice.className = "a2ui-text a2ui-fallback-notice";
        notice.setAttribute("data-a2ui-fallback-notice", "true");
        notice.textContent = FALLBACK_COPY[locale()].failed;
        content.appendChild(notice);
      }
    }
  }

  messageList.addEventListener("padiem:message-lifecycle", (event) => {
    if (!progressOutcome(null, event.detail && event.detail.state)) return;
    const article = event.target instanceof Element ? event.target.closest(".assistant-message") : null;
    mount(article, progressOutcome(article, event.detail.state));
  });

  if (typeof MutationObserver === "function") {
    new MutationObserver((records) => {
      const addedUser = records.some((record) =>
        Array.from(record.addedNodes).some((node) =>
          node.classList && node.classList.contains("user-message")));
      if (addedUser) refreshAnswered();
    }).observe(messageList, { childList: true });
  }

  messageList.querySelectorAll(".assistant-message").forEach((article) => mount(article, progressOutcome(article, article.dataset.lifecycle) || "completed"));
})();
