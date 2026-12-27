/* A2UI v1.0 read-only surface renderer (#9655 pilot).
 *
 * A2UI is a description (JSON), never code. This module draws that
 * description with a closed allowlist of components and nothing else:
 *   - every string reaches the page through textContent, never as markup;
 *   - class names come from fixed tables, never from model text;
 *   - no network, no storage, no image, no script, no style attribute, and
 *     no link except the one mailto escape below;
 *   - any component, function or message type outside the allowlist is not
 *     drawn and is reported in the result instead.
 * Product-neutral: no Chat globals are read. The host passes copyText and
 * onAction; the host stylesheet maps the --a2ui-* design tokens.
 * Pilot catalog: Text, Row, Column, Card, Divider, Button, Table, Chart; functions
 * formatString (absolute ${/path} only) and copyText({target}). copyText
 * copies only the text that the target component actually drew, like every
 * other copy button in Chat: a card can never copy a hidden string.
 * The one link escape (#9655 stage 2, CTO decision): a button labelled
 * exactly "메일로 보내기" may carry openMail({to, subject, body}) whose
 * values are data-model paths only; the renderer itself builds the mailto
 * URL (URL-encoded) and draws it as an anchor. No model-supplied URL is
 * ever used, and every other scheme stays refused.
 */
(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.PadiemA2ui = api;
})(typeof globalThis !== "undefined" ? globalThis : null, function () {
  "use strict";

  const VERSION = "padiem-a2ui-render-v1";
  const PROTOCOL_VERSION = "1.0";
  const OWN_CATALOG_ID = "padiem-chat-v1";
  const BASIC_CATALOG_SUFFIX = "/catalogs/basic/catalog.json";
  const BLOCKED_KEYS = new Set(["__proto__", "constructor", "prototype"]);
  const MAX_INPUT_CHARS = 200000; // tier-limit-keep: 1 모델이 보낸 JSON 한 덩어리의 읽기 크기 보호
  const MAX_MESSAGES = 64; // tier-limit-keep: 1 한 번에 처리하는 메시지 수 보호
  const MAX_COMPONENTS = 200; // tier-limit-keep: 1 화면 하나가 만드는 DOM 노드 수 보호
  const MAX_DEPTH = 12; // tier-limit-keep: 1 재귀 깊이 보호
  const MAX_TEXT_CHARS = 20000; // tier-limit-keep: 1 글 하나가 만드는 DOM 크기 보호
  const MAX_TABLE_ROWS = 50; // tier-limit-keep: 1 표 행 수 보호
  const MAX_TABLE_COLS = 8; // tier-limit-keep: 1 표 열 수 보호
  const MAX_TABLE_CELL_CHARS = 2000; // tier-limit-keep: 1 표 칸 한 개 글자 수 보호
  const MAX_DETAIL_CHARS = 40; // tier-limit-keep: 1 오류 보고에 담기는 모델 글자의 길이 보호
  const MAX_EVENT_LABEL_CHARS = 40; // tier-limit-keep: 1 확인 카드 단추 글자 길이 보호
  const MIN_CHOICE_OPTIONS = 2; // tier-limit-keep: 1 선택지 카드 선택지 수 하한
  const MAX_CHOICE_OPTIONS = 6; // tier-limit-keep: 1 선택지 카드 선택지 수 상한
  const MIN_INPUT_FIELDS = 2; // tier-limit-keep: 1 입력 카드 칸 수 하한
  const MAX_INPUT_FIELDS = 4; // tier-limit-keep: 1 입력 카드 칸 수 상한
  const INPUT_TYPES = new Set(["text", "date", "number"]);
  const MIN_PROGRESS_STEPS = 2; // tier-limit-keep: 1 진행 상황 카드 단계 수 하한
  const MAX_PROGRESS_STEPS = 8; // tier-limit-keep: 1 진행 상황 카드 단계 수 상한
  const PROGRESS_STATES = new Set(["pending", "active", "done", "failed"]);
  // Shape and word per state, so a state is never told by colour alone.
  const PROGRESS_MARKS = Object.freeze({
    pending: "○", active: "◐", done: "✓", failed: "✕", stopped: "■",
  });
  const SENSITIVE_INPUT_RX = /비밀\s*번호|패스\s*워드|카드\s*번호|신용\s*카드|주민\s*(?:등록\s*)?번호|계좌\s*번호|password|passcode|card\s*number|credit\s*card|\bssn\b|social\s*security|resident\s*registration/i;
  const SURFACE_KEYS = ["createSurface", "updateComponents", "updateDataModel", "deleteSurface"];
  const LAYOUT_ALIGN = new Set(["start", "center", "end", "stretch"]);
  const LAYOUT_JUSTIFY = new Set(["start", "center", "end", "stretch", "spaceBetween", "spaceAround", "spaceEvenly"]);
  const BUTTON_VARIANTS = new Set(["default", "primary", "borderless"]);
  const TEXT_VARIANTS = new Set(["body", "caption"]);
  const DEFAULT_LABELS = Object.freeze({
    copied: "복사됨", copyFailed: "복사 실패",
    progress: Object.freeze({
      pending: "대기", active: "진행 중", done: "완료", failed: "실패", stopped: "멈춤",
    }),
  });
  const MAIL_BUTTON_LABEL = "메일로 보내기";
  const MAIL_ARG_KEYS = new Set(["to", "subject", "body"]);

  const own = (target, key) => Object.prototype.hasOwnProperty.call(target, key);
  const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
  const fail = (code, detail) => ({ code, detail: typeof detail === "string" ? detail.slice(0, MAX_DETAIL_CHARS) : "" });

  // ---- short cards ---------------------------------------------------------
  // The model writes only what a card says, e.g. {"card": "mail", "to": …}. Buttons, labels and
  // layout are always the same, so they are filled in here as an ordinary message. Every check
  // below still applies, and a full message (saved conversations hold them) is never touched.
  const SCHEDULE_COLUMNS = ["완료", "날짜", "시간", "제목"];
  const given = (value) => typeof value === "string" && value.trim() !== "";

  function fullMessage(message) {
    if (!own(message, "card") || SURFACE_KEYS.some((key) => own(message, key))) return message;
    const parts = [];
    const add = (id, component, rest) => { parts.push(Object.assign({ id, component }, rest)); return id; };
    const say = (id, text, variant) => add(id, "Text", variant ? { text, variant } : { text });
    const press = (id, labelId, text, action, primary) => {
      say(labelId, text);
      return add(id, "Button", Object.assign({ child: labelId, action }, primary ? { variant: "primary" } : {}));
    };
    const answer = (id, labelId, name, text, primary) => press(id, labelId, text, { event: { name, userMessage: text } }, primary);
    const copy = (target) => press("copy_button", "copy_label", "복사", { functionCall: { "@call": "copyText", args: { target } } });
    const actions = (children) => add("actions", "Row", { children, justify: "end" });
    const prompt = () => (given(message.text) ? [say("prompt", message.text)] : []);
    const items = (value) => (Array.isArray(value) ? value : []);
    const field = (key, label) => (given(message[key])
      ? [add(key + "_row", "Row", { children: [say(key + "_label", label, "caption"), say(key + "_value", { "@path": "/mail/" + key })] })] : []);
    const build = {
      mail() {
        if (!given(message.body)) return null;
        const mail = { "@call": "openMail", args: {} };
        for (const key of MAIL_ARG_KEYS) if (given(message[key])) mail.args[key] = { "@path": "/mail/" + key };
        const head = field("to", "받는 사람").concat(field("subject", "제목"));
        const buttons = [copy("mail")].concat(given(message.to)
          ? [press("mail_button", "mail_label", MAIL_BUTTON_LABEL, { functionCall: mail }, true)] : []);
        return [add("mail", "Column", { children: head.concat(head.length ? add("divider", "Divider") : [],
          say("body", { "@path": "/mail/body" }), actions(buttons)) })];
      },
      table: () => prompt().concat(add("cmp_table", "Table", { columns: message.columns, rows: message.rows }), actions([copy("cmp_table")])),
      schedule: () => prompt().concat(add("schedule_table", "Table", { columns: SCHEDULE_COLUMNS, rows: message.rows }), actions([copy("schedule_table")])),
      progress: () => prompt().concat(add("progress", "Progress", { steps: message.steps })),
      choice: () => prompt().concat(actions(items(message.options).map((text, i) =>
        answer(`option_${i}_button`, `option_${i}_label`, "choice_" + i, text, i === 0)))),
      input: () => prompt().concat(items(message.fields).map((one, i) => add("field_" + i, "Input",
        isObject(one) ? { label: one.label, placeholder: one.placeholder, type: one.type, required: one.required } : {})),
      actions([answer("submit_button", "submit_label", "input_submit", "보내기", true)])),
      confirm: () => (given(message.text) ? prompt().concat(actions([
        answer("yes_button", "yes_label", "confirm_yes", given(message.yes) ? message.yes : "예", true),
        answer("no_button", "no_label", "confirm_no", given(message.no) ? message.no : "아니오")])) : null),
    };
    const children = own(build, message.card) ? build[message.card]() : null;
    if (!children) return null;
    add("root", "Card", { child: message.card === "mail" ? "mail" : add("box", "Column", { children }) });
    return { version: PROTOCOL_VERSION, createSurface: { surfaceId: message.card + "_card", catalogId: OWN_CATALOG_ID, components: parts,
      dataModel: { mail: { to: message.to, subject: message.subject, body: message.body } } } };
  }

  // ---- input -------------------------------------------------------------
  // One message object, an array of messages, or JSON lines.
  function parse(input) {
    const text = String(input == null ? "" : input).trim();
    if (!text || text.length > MAX_INPUT_CHARS) return { messages: [], error: "INPUT_SIZE" };
    let value;
    try {
      value = JSON.parse(text);
    } catch (_) {
      try {
        value = text.split(/\r?\n/).filter((line) => line.trim()).map((line) => JSON.parse(line));
      } catch (__) {
        return { messages: [], error: "INVALID_JSON" };
      }
    }
    const messages = Array.isArray(value) ? value : [value];
    if (!messages.length || messages.length > MAX_MESSAGES || !messages.every(isObject)) {
      return { messages: [], error: "INVALID_ENVELOPE" };
    }
    const full = messages.map(fullMessage);
    return full.includes(null) ? { messages: [], error: "INVALID_CARD" } : { messages: full, error: null };
  }

  // ---- data model (RFC 6901 absolute pointers only) ------------------------
  function pointerParts(path) {
    if (typeof path !== "string" || path[0] !== "/") return null;
    if (path === "/") return [];
    const parts = path.slice(1).split("/").map((part) => part.replace(/~1/g, "/").replace(/~0/g, "~"));
    return parts.some((part) => BLOCKED_KEYS.has(part)) ? null : parts;
  }

  function readPath(model, path) {
    const parts = pointerParts(path);
    if (!parts) return undefined;
    let cursor = model;
    for (const part of parts) {
      if (cursor === null || typeof cursor !== "object" || !own(cursor, part)) return undefined;
      cursor = cursor[part];
    }
    return cursor;
  }

  function writePath(surface, path, value) {
    const parts = pointerParts(path == null ? "/" : path);
    if (!parts) return false;
    if (!parts.length) {
      surface.data = isObject(value) ? value : {};
      return true;
    }
    let cursor = surface.data;
    for (const part of parts.slice(0, -1)) {
      if (!own(cursor, part) || cursor[part] === null || typeof cursor[part] !== "object") cursor[part] = {};
      cursor = cursor[part];
    }
    const last = parts[parts.length - 1];
    if (value === null) delete cursor[last];
    else cursor[last] = value;
    return true;
  }

  function toText(value) {
    if (value === null || value === undefined) return "";
    if (typeof value === "string") return value;
    if (typeof value === "number" || typeof value === "boolean") return String(value);
    try {
      return JSON.stringify(value);
    } catch (_) {
      return "";
    }
  }

  // ${/absolute/path} only. Function-call and relative forms are not run.
  function interpolate(template, surface, errors) {
    return template.replace(/\\\$\{|\$\{([^{}]*)\}/g, (match, expression) => {
      if (expression === undefined) return "${";
      const path = expression.trim();
      if (path[0] === "/") return toText(readPath(surface.data, path));
      errors.push(fail("UNSUPPORTED_EXPRESSION", path));
      return "";
    });
  }

  // DynamicString: literal, {"@path"} or formatString over a literal template.
  function resolve(value, surface, errors) {
    if (typeof value === "string") return value;
    if (typeof value === "number" || typeof value === "boolean") return String(value);
    if (!isObject(value)) return "";
    if (own(value, "@path")) return toText(readPath(surface.data, value["@path"]));
    if (own(value, "@call")) {
      const args = value.args;
      if (value["@call"] === "formatString" && isObject(args) && typeof args.value === "string") {
        return interpolate(args.value, surface, errors);
      }
      errors.push(fail("UNSUPPORTED_FUNCTION", String(value["@call"])));
    }
    return "";
  }

  // ---- components ----------------------------------------------------------
  function element(ctx, tag, className) {
    const node = ctx.doc.createElement(tag);
    node.className = className;
    return node;
  }

  function accessibleLabel(def, ctx) {
    const access = def["@accessibility"];
    return isObject(access) && own(access, "label") ? resolve(access.label, ctx.surface, ctx.errors) : "";
  }

  function childNodes(def, ctx, depth) {
    if (!Array.isArray(def.children)) {
      if (def.children !== undefined) ctx.errors.push(fail("UNSUPPORTED_CHILD_LIST", def.id));
      return [];
    }
    return def.children.map((id) => ctx.draw(id, depth + 1)).filter(Boolean);
  }

  function layout(kind, def, ctx, depth) {
    const node = element(ctx, "div", "a2ui-" + kind);
    if (LAYOUT_ALIGN.has(def.align)) node.setAttribute("data-align", def.align);
    if (LAYOUT_JUSTIFY.has(def.justify)) node.setAttribute("data-justify", def.justify);
    childNodes(def, ctx, depth).forEach((child) => node.appendChild(child));
    return node;
  }

  // The text a drawn component shows, read back from the DOM that was drawn.
  function shownText(node) {
    if (node.classList && node.classList.contains("a2ui-table")) {
      const lines = [];
      for (const row of Array.from(node.querySelectorAll("tr"))) {
        lines.push(Array.from(row.children).map((cell) => cell.textContent).join(" | "));
      }
      return lines.join("\n");
    }
    if (node.classList.contains("a2ui-text")) return node.textContent;
    if (node.classList.contains("a2ui-chart")) {
      const lines = Array.from(node.children).filter((part) => part.tagName === "P" && !part.hasAttribute("data-a2ui-chart-note"));
      return lines.concat(Array.from(node.querySelectorAll(".a2ui-table"))).map(shownText).join("\n");
    }
    if (node.classList.contains("a2ui-divider")) return "";
    if (node.classList.contains("a2ui-table-wrap")) {
      const table = node.querySelector(".a2ui-table");
      return table ? shownText(table) : null;
    }
    if (node.classList.contains("a2ui-table-block")) {
      const table = node.querySelector(".a2ui-table");
      return table ? shownText(table) : null;
    }
    if (!node.classList.contains("a2ui-row") && !node.classList.contains("a2ui-column") && !node.classList.contains("a2ui-card") && !node.classList.contains("a2ui-surface")) return null;
    const parts = Array.from(node.children).map(shownText).filter((part) => part !== null);
    if (!parts.length) return null;
    const labelled = node.classList.contains("a2ui-row") && parts.length !== 1 && node.children[0].classList.contains("a2ui-text--caption");
    if (labelled) return parts[0] + ": " + parts.slice(1).join(" ");
    return parts.join(node.classList.contains("a2ui-row") ? " " : "\n");
  }

  function copyAction(def, node, ctx) {
    const call = def.action.functionCall;
    const target = isObject(call.args) ? call.args.target : undefined;
    if (call["@call"] !== "copyText" || typeof ctx.options.copyText !== "function" || typeof target !== "string") return false;
    const label = node.textContent;
    node.addEventListener("click", () => {
      const shown = ctx.drawn.get(target);
      const text = shown ? shownText(shown) : null;
      let result;
      try {
        result = text ? ctx.options.copyText(text) : false;
      } catch (_) {
        result = false;
      }
      Promise.resolve(result)
        .then((copied) => copied === true, () => false)
        .then((copied) => {
          node.textContent = copied ? ctx.labels.copied : ctx.labels.copyFailed;
          ctx.win.setTimeout(() => {
            if (node.isConnected) node.textContent = label;
          }, 1200);
        });
    });
    return true;
  }

  function eventAction(def, node, ctx, userMessage) {
    const event = def.action.event;
    if (!isObject(event) || typeof event.name !== "string" || typeof ctx.options.onAction !== "function") return false;
    node.setAttribute("data-a2ui-component-id", def.id);
    node.addEventListener("click", () => {
      const context = {};
      const given = isObject(event.context) ? event.context : {};
      for (const key of Object.keys(given)) {
        if (!BLOCKED_KEYS.has(key)) context[key] = isObject(given[key]) ? resolve(given[key], ctx.surface, ctx.errors) : given[key];
      }
      ctx.options.onAction({
        version: PROTOCOL_VERSION,
        action: {
          name: event.name,
          surfaceId: ctx.surface.id,
          sourceComponentId: def.id,
          timestamp: new Date().toISOString(),
          userMessage: event.userMessage === undefined ? undefined : userMessage,
          context,
        },
      });
    });
    return true;
  }

  // The mailto escape: the URL is built here, never taken from the model.
  // Every supplied field must be a data-model path ({"@path": "/mail/to"});
  // a literal, a URL-shaped extra key or any other scheme is refused.
  function mailField(value, ctx) {
    if (!isObject(value) || !own(value, "@path")) return null;
    return resolve(value, ctx.surface, ctx.errors);
  }

  // The mail "to" field doubles as the card's recipient label, so the model
  // often puts a name ("거래처 담당자") there. Only values shaped like one or
  // more comma-separated addresses (local@domain, no spaces, angle brackets
  // or scheme punctuation) may fill the mailto address slot; anything else
  // leaves the slot empty (mailto:?subject=…) and the user fills the
  // recipient in their mail app. The card still shows the name as written.
  function mailAddressSlot(value) {
    if (typeof value !== "string") return "";
    const encoded = [];
    for (const part of value.split(",")) {
      const addr = part.trim();
      if (!addr || /[\s<>:\/?#\[\]\\]/.test(addr)) return "";
      const at = addr.split("@");
      if (at.length !== 2) return "";
      const local = at[0];
      const domain = at[1];
      if (!local || !domain || !domain.includes(".")
        || local.startsWith(".") || local.endsWith(".")
        || domain.startsWith(".") || domain.endsWith(".")) return "";
      encoded.push(encodeURIComponent(addr));
    }
    return encoded.join(",");
  }

  function mailHref(def, ctx) {
    const args = def.action.functionCall.args;
    if (!isObject(args)) return null;
    const keys = Object.keys(args);
    if (!own(args, "to") || keys.some((key) => !MAIL_ARG_KEYS.has(key))) return null;
    const fields = {};
    for (const key of keys) {
      fields[key] = mailField(args[key], ctx);
      if (fields[key] === null) return null;
    }
    if (!fields.to) return null;
    const query = [];
    if (fields.subject) query.push("subject=" + encodeURIComponent(fields.subject));
    if (fields.body) query.push("body=" + encodeURIComponent(fields.body));
    return "mailto:" + mailAddressSlot(fields.to) + (query.length ? "?" + query.join("&") : "");
  }

  function tableBlock(ctx, headCells, bodyRows, words) {
    const wrap = element(ctx, "div", "a2ui-table-wrap");
    const table = element(ctx, "table", "a2ui-table");
    const thead = element(ctx, "thead", "a2ui-table-head");
    const headRow = element(ctx, "tr", "a2ui-table-row");
    for (const text of headCells) {
      const th = element(ctx, "th", "a2ui-table-cell");
      th.setAttribute("scope", "col");
      th.textContent = text;
      headRow.appendChild(th);
    }
    thead.appendChild(headRow);
    const tbody = element(ctx, "tbody", "a2ui-table-body");
    for (const cells of bodyRows) {
      const tr = element(ctx, "tr", "a2ui-table-row");
      for (const text of cells) {
        const td = element(ctx, "td", "a2ui-table-cell");
        td.textContent = text;
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
    table.appendChild(thead);
    table.appendChild(tbody);
    wrap.appendChild(table);

    const block = element(ctx, "div", "a2ui-table-block");
    const actions = element(ctx, "div", "rich-table-actions");
    const label = element(ctx, "span", "a2ui-table-label");
    label.textContent = words ? words.table : "표";
    const download = element(ctx, "button", "rich-table-download");
    download.type = "button";
    download.textContent = words ? words.csv : "CSV 다운로드";
    const tableIndex = ctx.tableIndex;
    ctx.tableIndex += 1;
    const allRows = [headCells].concat(bodyRows);
    if (typeof ctx.options.downloadCsv !== "function") download.disabled = true;
    download.addEventListener("click", () => {
      if (typeof ctx.options.downloadCsv === "function") {
        ctx.options.downloadCsv(allRows.map((row) => row.slice()), tableIndex);
      }
    });
    actions.append(label, download);
    block.append(actions, wrap);
    return block;
  }

  // ---- chart ---------------------------------------------------------------
  // Numbers are shown exactly as received. Data that cannot be drawn honestly
  // is shown as a table (or as plain lines) with the reason, never guessed.
  const CHART_COPY = Object.freeze({
    ko: Object.freeze({
      bar: "막대 그래프", line: "선 그래프", pie: "원 그래프", item: "항목", unit: "단위", blank: "값 없음",
      table: "표", csv: "CSV 다운로드", open: "숫자 표 보기", detail: "자세한 숫자는 아래 표에 있습니다.",
      cropped: "변화가 보이도록 0이 아닌 값에서 시작한 그래프입니다.",
      empty: "그래프로 그릴 자료가 없습니다.",
      mismatch: "항목 수와 값 수가 달라 그래프로 그리지 않고 받은 내용을 그대로 적었습니다.",
      notNumber: "숫자가 아닌 값이 있어 표로 보여 드립니다.",
      kind: "그릴 수 없는 그래프 종류라 표로 보여 드립니다.",
      notPie: "원 그래프로 비율을 나타낼 수 없는 자료(음수, 빈 값, 합계 0, 여러 묶음)라 표로 보여 드립니다.",
    }),
    en: Object.freeze({
      bar: "Bar chart", line: "Line chart", pie: "Pie chart", item: "Item", unit: "Unit", blank: "No value",
      table: "Table", csv: "Download CSV", open: "Show the numbers", detail: "The exact numbers are in the table below.",
      cropped: "The scale does not start at zero, so that the change is visible.",
      empty: "There is no data to draw.",
      mismatch: "The number of items and values differ, so the content is listed as received instead of drawn.",
      notNumber: "Some values are not numbers, so they are shown as a table.",
      kind: "This chart type cannot be drawn, so the data is shown as a table.",
      notPie: "A pie chart cannot show this data (negative, missing, all zero or several series), so it is shown as a table.",
    }),
  });
  const CHART_NUMBER = /^[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?$/;
  function chartCell(value) {
    const text = typeof value === "number"
      ? String(value).replace(/^-?\d+/, (whole) => whole.replace(/\B(?=(?:\d{3})+$)/g, ","))
      : toText(value).trim();
    const number = typeof value === "number" ? value : CHART_NUMBER.test(text) ? Number(text.replace(/,/g, "")) : NaN;
    return { text, number: Number.isFinite(number) ? number : null };
  }

  function readChart(def, ctx) {
    const list = (value) => {
      const given = isObject(value) && own(value, "@path") ? readPath(ctx.surface.data, value["@path"]) : value;
      return Array.isArray(given) ? given : [];
    };
    const text = (value) => resolve(value, ctx.surface, ctx.errors).trim();
    const chart = {
      kind: def.kind, title: text(def.title), unit: text(def.unit),
      names: list(def.categories).map((name) => toText(name).trim()),
      series: list(def.series).filter(isObject).map((one) => ({ name: text(one.name), cells: list(one.values).map(chartCell) })),
    };
    const cells = chart.series.flatMap((one) => one.cells);
    const numbers = cells.map((cell) => cell.number).filter((number) => number !== null);
    chart.low = numbers.reduce((low, number) => Math.min(low, number), Infinity);
    chart.high = numbers.reduce((high, number) => Math.max(high, number), -Infinity);
    chart.peak = Math.max(Math.abs(chart.low), Math.abs(chart.high)) || 1;
    if (!cells.some((cell) => cell.text)) chart.reason = "empty";
    else if (chart.series.some((one) => one.cells.length !== chart.names.length)) chart.reason = "mismatch";
    else if (cells.some((cell) => cell.text && cell.number === null)) chart.reason = "notNumber";
    else if (!["bar", "line", "pie"].includes(chart.kind)) chart.reason = "kind";
    else if (chart.kind === "pie" && (chart.series.length !== 1 || chart.low < 0 || !chart.high || numbers.length !== cells.length)) chart.reason = "pie";
    // A bar always starts at zero. A nearly flat line far from zero is cropped, and says so.
    chart.cropped = chart.kind === "line" && chart.low !== chart.high && chart.low * chart.high > 0
      && Math.abs(chart.high / chart.peak - chart.low / chart.peak) < 0.25;
    if (!chart.cropped) {
      chart.low = Math.min(chart.low, 0); // tier-limit-keep: 3 그래프 눈금이 0을 포함하게 한다, 사용량 상한 아님
      chart.high = Math.max(chart.high, 0);
    }
    return chart;
  }

  function chartNode(def, ctx) {
    const words = CHART_COPY[/^en/i.test(ctx.doc.documentElement.lang) ? "en" : "ko"];
    const chart = readChart(def, ctx);
    const wrap = element(ctx, "div", "a2ui-column a2ui-chart");
    const say = (text, note) => {
      const line = element(ctx, "p", "a2ui-text");
      line.textContent = text;
      if (note) line.setAttribute("data-a2ui-chart-note", "true");
      wrap.appendChild(line);
    };
    const title = [chart.title, chart.unit && `(${words.unit}: ${chart.unit})`].filter(Boolean).join(" ");
    if (title) say(title);
    if (chart.reason) say(words[chart.reason === "pie" ? "notPie" : chart.reason], chart.reason !== "empty");
    else if (chart.cropped) say(words.cropped, true);
    if (chart.reason === "empty") return wrap;
    if (chart.reason === "mismatch") {
      say(words.item + ": " + chart.names.join(" / "));
      chart.series.forEach((one) => say(one.name + ": " + one.cells.map((cell) => cell.text || words.blank).join(" / ")));
      return wrap;
    }
    // The shared table-block class frames the chart and lets read-aloud skip every number in it.
    const frame = element(ctx, "section", "rich-table-block");
    const table = tableBlock(ctx, [words.item].concat(chart.series.map((one) => one.name)),
      chart.names.map((name, row) => [name].concat(chart.series.map((one) => one.cells[row].text))), words);
    wrap.appendChild(frame);
    if (chart.reason) {
      frame.appendChild(table);
      return wrap;
    }
    // Until the drawing module is here, and when it cannot load, the numbers stay open as a table.
    const details = element(ctx, "details", "a2ui-chart-data");
    const summary = element(ctx, "summary", "a2ui-button a2ui-button--borderless");
    summary.textContent = "▾ " + words.open;
    details.append(summary, table);
    details.open = true;
    frame.appendChild(details);
    const names = chart.series.map((one) => one.name).filter(Boolean).join(", ");
    const about = [words[chart.kind], title, `${words.item} ${chart.names.length}`, names, words.detail].filter(Boolean).join(". ");
    const draw = () => {
      if (!ctx.win.PadiemA2uiChart) return false;
      ctx.win.PadiemA2uiChart.attach(frame, chart, words, about);
      details.open = false;
      return true;
    };
    if (!draw() && typeof ctx.options.loadChart === "function") {
      Promise.resolve(ctx.options.loadChart()).then(draw).catch(() => false);
    }
    return wrap;
  }

  const BUILDERS = Object.freeze({
    Table(def, ctx) {
      if (!Array.isArray(def.columns) || !Array.isArray(def.rows)) {
        ctx.errors.push(fail("TABLE_SHAPE", def.id));
        return null;
      }
      if (def.columns.length < 1 || def.columns.length > MAX_TABLE_COLS) {
        ctx.errors.push(fail("TABLE_COLS", def.id));
        return null;
      }
      if (def.rows.length < 1 || def.rows.length > MAX_TABLE_ROWS) {
        ctx.errors.push(fail("TABLE_ROWS", def.id));
        return null;
      }
      const width = def.columns.length;
      const resolveCell = (value) => {
        if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") {
          return resolve(value, ctx.surface, ctx.errors);
        }
        if (isObject(value) && own(value, "@path")) {
          return resolve(value, ctx.surface, ctx.errors);
        }
        ctx.errors.push(fail("TABLE_CELL", def.id));
        return null;
      };
      const headCells = [];
      for (const column of def.columns) {
        const text = resolveCell(column);
        if (text === null || text.length > MAX_TABLE_CELL_CHARS) {
          ctx.errors.push(fail("TABLE_CELL_TOO_LONG", def.id));
          return null;
        }
        headCells.push(text);
      }
      const bodyRows = [];
      for (const row of def.rows) {
        if (!Array.isArray(row) || row.length !== width) {
          ctx.errors.push(fail("TABLE_ROW_WIDTH", def.id));
          return null;
        }
        const cells = [];
        for (const value of row) {
          const text = resolveCell(value);
          if (text === null || text.length > MAX_TABLE_CELL_CHARS) {
            ctx.errors.push(fail("TABLE_CELL_TOO_LONG", def.id));
            return null;
          }
          cells.push(text);
        }
        bodyRows.push(cells);
      }
      return tableBlock(ctx, headCells, bodyRows);
    },
    Chart: (def, ctx) => chartNode(def, ctx),
    Text(def, ctx) {
      const text = resolve(def.text, ctx.surface, ctx.errors);
      if (text.length > MAX_TEXT_CHARS) {
        ctx.errors.push(fail("TEXT_TOO_LONG", def.id));
        return null;
      }
      const variant = TEXT_VARIANTS.has(def.variant) ? def.variant : "body";
      const node = element(ctx, ctx.inline ? "span" : "p", "a2ui-text a2ui-text--" + variant);
      node.textContent = text;
      return node;
    },
    Row: (def, ctx, depth) => layout("row", def, ctx, depth),
    Column: (def, ctx, depth) => layout("column", def, ctx, depth),
    Card(def, ctx, depth) {
      const node = element(ctx, "div", "a2ui-card");
      const child = typeof def.child === "string" ? ctx.draw(def.child, depth + 1) : null;
      if (child) node.appendChild(child);
      return node;
    },
    Divider(def, ctx) {
      const vertical = def.axis === "vertical";
      const node = element(ctx, vertical ? "div" : "hr", "a2ui-divider" + (vertical ? " a2ui-divider--vertical" : ""));
      if (vertical) node.setAttribute("role", "separator");
      return node;
    },
    Input(def, ctx) {
      const rawLabel = resolve(def.label, ctx.surface, ctx.errors);
      const label = rawLabel.trim();
      if (!label || /[\r\n]/.test(rawLabel) || label.length > MAX_EVENT_LABEL_CHARS) {
        ctx.errors.push(fail("INVALID_INPUT_LABEL", def.id));
        return null;
      }
      const placeholder = def.placeholder === undefined
        ? ""
        : resolve(def.placeholder, ctx.surface, ctx.errors);
      const placeholderText = placeholder.trim();
      if (/[\r\n]/.test(placeholder) || placeholderText.length > MAX_EVENT_LABEL_CHARS) {
        ctx.errors.push(fail("INVALID_INPUT_PLACEHOLDER", def.id));
        return null;
      }
      if (!INPUT_TYPES.has(def.type)) {
        ctx.errors.push(fail("INVALID_INPUT_TYPE", def.id));
        return null;
      }
      if (def.required !== undefined && typeof def.required !== "boolean") {
        ctx.errors.push(fail("INVALID_INPUT_REQUIRED", def.id));
        return null;
      }
      if (SENSITIVE_INPUT_RX.test(label + " " + placeholderText)) {
        ctx.errors.push(fail("SENSITIVE_INPUT", def.id));
        return null;
      }
      ctx.inputFields.push(def.id);
      const wrap = element(ctx, "div", "a2ui-column");
      wrap.setAttribute("data-a2ui-field", "true");
      const labelNode = element(ctx, "p", "a2ui-text a2ui-text--caption");
      labelNode.textContent = label;
      const input = element(ctx, "input", "saved-output-title-input");
      input.type = def.type;
      input.setAttribute("data-a2ui-input", "true");
      input.setAttribute("data-a2ui-input-label", label);
      input.setAttribute("data-a2ui-input-type", def.type);
      input.setAttribute("data-a2ui-input-required", def.required === false ? "false" : "true");
      input.setAttribute("aria-label", label);
      input.setAttribute("autocomplete", "off");
      input.setAttribute("spellcheck", "false");
      if (placeholderText) input.placeholder = placeholderText;
      const error = element(ctx, "p", "a2ui-text a2ui-text--caption");
      error.setAttribute("data-a2ui-input-error", "true");
      error.hidden = true;
      wrap.appendChild(labelNode);
      wrap.appendChild(input);
      wrap.appendChild(error);
      return wrap;
    },
    Progress(def, ctx) {
      if (!Array.isArray(def.steps)) {
        ctx.errors.push(fail("INVALID_PROGRESS_STEPS", def.id));
        return null;
      }
      if (def.steps.length < MIN_PROGRESS_STEPS || def.steps.length > MAX_PROGRESS_STEPS) {
        ctx.errors.push(fail("INVALID_PROGRESS_COUNT", def.id));
        return null;
      }
      const rows = [];
      let active = 0;
      for (const step of def.steps) {
        if (!isObject(step)) {
          ctx.errors.push(fail("INVALID_PROGRESS_STEP", def.id));
          return null;
        }
        const rawLabel = resolve(step.label, ctx.surface, ctx.errors);
        const label = rawLabel.trim();
        if (!label || /[\r\n]/.test(rawLabel) || label.length > MAX_EVENT_LABEL_CHARS) {
          ctx.errors.push(fail("INVALID_PROGRESS_LABEL", def.id));
          return null;
        }
        if (!PROGRESS_STATES.has(step.state)) {
          ctx.errors.push(fail("INVALID_PROGRESS_STATE", def.id));
          return null;
        }
        if (step.state === "active") active += 1;
        rows.push({ label, state: step.state });
      }
      if (active > 1) {
        ctx.errors.push(fail("INVALID_PROGRESS_ACTIVE", def.id));
        return null;
      }
      ctx.progressCards.push(def.id);
      const wrap = element(ctx, "div", "a2ui-column");
      wrap.setAttribute("data-a2ui-progress", "true");
      const words = ctx.labels.progress || DEFAULT_LABELS.progress;
      // Draw-time settling: the card is drawn after the answer ended, so a
      // pending/active step left in the model's steps is shown as finished
      // (completed answer) or stopped (failed/aborted answer). The steps data
      // and the model's own done/failed steps are never rewritten.
      const outcome = ctx.options.progressOutcome;
      const settled = (raw) => {
        if (raw !== "pending" && raw !== "active") return raw;
        if (outcome === "completed") return "done";
        if (outcome === "stopped") return "stopped";
        return raw;
      };
      for (const row of rows) {
        const shown = settled(row.state);
        const line = element(ctx, "div", "a2ui-row");
        line.setAttribute("data-a2ui-progress-step", shown);
        const mark = element(ctx, "span", "a2ui-text a2ui-text--caption");
        mark.setAttribute("data-a2ui-progress-mark", shown);
        mark.setAttribute("aria-hidden", "true");
        mark.textContent = PROGRESS_MARKS[shown];
        const name = element(ctx, "span", "a2ui-text");
        name.textContent = row.label;
        const state = element(ctx, "span", "a2ui-text a2ui-text--caption");
        state.setAttribute("data-a2ui-progress-state", shown);
        state.textContent = words[shown] || shown;
        line.appendChild(mark);
        line.appendChild(name);
        line.appendChild(state);
        wrap.appendChild(line);
      }
      return wrap;
    },
    Button(def, ctx, depth) {
      ctx.buttons.push(def.id);
      const label = typeof def.child === "string" ? ctx.draw(def.child, depth + 1, true) : null;
      if (!label || !label.textContent || !isObject(def.action)) {
        ctx.errors.push(fail("BUTTON_INCOMPLETE", def.id));
        return null;
      }
      const variant = BUTTON_VARIANTS.has(def.variant) ? def.variant : "default";
      const call = isObject(def.action.functionCall) ? def.action.functionCall : null;
      const event = !call && isObject(def.action.event) ? def.action.event : null;
      let eventUserMessage;
      if (event) {
        ctx.eventButtons.push(def.id);
        const labelText = label.textContent;
        const refuseEvent = (code) => {
          ctx.errors.push(fail(code, def.id));
          const refused = element(ctx, "button", "a2ui-button a2ui-button--" + variant);
          refused.type = "button";
          refused.disabled = true;
          refused.textContent = labelText;
          return refused;
        };
        if (/[\r\n]/.test(labelText) || labelText.length > MAX_EVENT_LABEL_CHARS) {
          return refuseEvent("INVALID_EVENT_LABEL");
        }
        if (own(event, "userMessage")) {
          eventUserMessage = resolve(event.userMessage, ctx.surface, ctx.errors);
          if (eventUserMessage.trim() !== labelText.trim()) {
            return refuseEvent("INVALID_EVENT_ACTION");
          }
        }
      }
      // The mailto escape is label-bound: only the exact "메일로 보내기"
      // button may become a link, and the href is built from data paths.
      if (call && call["@call"] === "openMail") {
        const href = label.textContent === MAIL_BUTTON_LABEL ? mailHref(def, ctx) : null;
        if (!href) {
          ctx.errors.push(fail("INVALID_MAIL_ACTION", def.id));
          const refused = element(ctx, "button", "a2ui-button a2ui-button--" + variant);
          refused.type = "button";
          refused.disabled = true;
          refused.textContent = label.textContent;
          return refused;
        }
        const node = element(ctx, "a", "a2ui-button a2ui-button--" + variant);
        node.setAttribute("href", href);
        node.textContent = label.textContent;
        return node;
      }
      const node = element(ctx, "button", "a2ui-button a2ui-button--" + variant);
      node.type = "button";
      node.textContent = label.textContent;
      const bound = call ? copyAction(def, node, ctx) : eventAction(def, node, ctx, eventUserMessage);
      if (!bound) node.disabled = true;
      return node;
    },
  });

  // ---- surfaces ------------------------------------------------------------
  function catalogAllowed(catalogId) {
    return typeof catalogId === "string"
      && (catalogId === OWN_CATALOG_ID || catalogId.endsWith(BASIC_CATALOG_SUFFIX));
  }

  function ingest(surface, components, errors) {
    if (!Array.isArray(components)) {
      errors.push(fail("INVALID_MESSAGE", "components"));
      return;
    }
    for (const def of components) {
      if (!isObject(def) || typeof def.id !== "string" || !def.id || typeof def.component !== "string") {
        errors.push(fail("INVALID_COMPONENT"));
        continue;
      }
      if (!surface.components.has(def.id) && surface.components.size >= MAX_COMPONENTS) {
        errors.push(fail("TOO_MANY_COMPONENTS", def.id));
        continue;
      }
      surface.components.set(def.id, def);
    }
  }

  function applyMessage(state, message, errors) {
    const problem = (code, detail) => errors.push(fail(code, detail));
    if (message.version !== PROTOCOL_VERSION) return problem("UNSUPPORTED_VERSION");
    const keys = Object.keys(message).filter((key) => key !== "version");
    if (keys.length !== 1 || !SURFACE_KEYS.includes(keys[0])) return problem("UNSUPPORTED_MESSAGE", keys[0]);
    const body = message[keys[0]];
    if (!isObject(body) || typeof body.surfaceId !== "string" || !body.surfaceId) return problem("INVALID_MESSAGE", keys[0]);
    const id = body.surfaceId;
    if (keys[0] === "createSurface") {
      if (state.surfaces.has(id)) return problem("INTEGRITY_ERROR", id);
      if (!catalogAllowed(body.catalogId)) return problem("UNSUPPORTED_CATALOG", id);
      if (own(body, "theme")) return problem("INVALID_MESSAGE", "theme");
      const surface = { id, components: new Map(), data: isObject(body.dataModel) ? body.dataModel : {} };
      state.surfaces.set(id, surface);
      if (body.components !== undefined) ingest(surface, body.components, errors);
      return undefined;
    }
    const surface = state.surfaces.get(id);
    if (!surface) return problem("UNKNOWN_SURFACE", id);
    if (keys[0] === "deleteSurface") state.surfaces.delete(id);
    else if (keys[0] === "updateComponents") ingest(surface, body.components, errors);
    else if (!writePath(surface, body.path, body.value === undefined ? null : body.value)) problem("INVALID_PATH", id);
    return undefined;
  }

  function paintSurface(surface, doc, options, errors) {
    const labels = Object.assign({}, DEFAULT_LABELS, options.labels);
    labels.progress = Object.assign({}, DEFAULT_LABELS.progress,
      isObject(options.labels) && isObject(options.labels.progress) ? options.labels.progress : {});
    const ctx = {
      doc, surface, errors, options,
      win: doc.defaultView,
      labels,
      inline: false,
      drawn: new Map(),
      eventButtons: [],
      inputFields: [],
      progressCards: [],
      buttons: [],
      tableIndex: 0,
      draw: null,
    };
    const active = new Set();
    ctx.draw = (id, depth, inline) => {
      const def = typeof id === "string" ? surface.components.get(id) : undefined;
      const refuse = (code) => {
        errors.push(fail(code, String(id)));
        return null;
      };
      if (!def) return refuse("MISSING_COMPONENT");
      if (depth > MAX_DEPTH) return refuse("DEPTH_EXCEEDED");
      if (active.has(id)) return refuse("CYCLE");
      if (!own(BUILDERS, def.component)) {
        errors.push(fail("UNSUPPORTED_COMPONENT", def.component));
        return null;
      }
      active.add(id);
      ctx.inline = inline === true;
      const node = BUILDERS[def.component](def, ctx, depth);
      active.delete(id);
      if (node) ctx.drawn.set(id, node);
      const label = node ? accessibleLabel(def, ctx) : "";
      if (label) node.setAttribute("aria-label", label);
      return node;
    };
    if (!surface.components.has("root")) {
      errors.push(fail("MISSING_ROOT", surface.id));
      return null;
    }
    const content = ctx.draw("root", 0);
    if (ctx.inputFields.length) {
      if (ctx.inputFields.length < MIN_INPUT_FIELDS || ctx.inputFields.length > MAX_INPUT_FIELDS) {
        errors.push(fail("INVALID_INPUT_COUNT", surface.id));
      }
      if (ctx.eventButtons.length !== 1) {
        errors.push(fail("INVALID_INPUT_SUBMIT", surface.id));
      }
    } else if (ctx.eventButtons.length && (ctx.eventButtons.length < MIN_CHOICE_OPTIONS || ctx.eventButtons.length > MAX_CHOICE_OPTIONS)) {
      errors.push(fail("INVALID_CHOICE_COUNT", surface.id));
    }
    // A progress card is view-only: any button in the same surface refuses the card.
    if (ctx.progressCards.length && ctx.buttons.length) {
      errors.push(fail("PROGRESS_HAS_BUTTON", surface.id));
    }
    if (!content) return null;
    const section = doc.createElement("section");
    section.className = "a2ui-surface";
    section.setAttribute("data-a2ui-surface", surface.id);
    section.appendChild(content);
    return section;
  }

  // Draws every surface the messages describe into container. With strict set,
  // any reported problem draws nothing: the host keeps its fallback visible.
  function render(container, messages, options) {
    const opts = isObject(options) ? options : {};
    const errors = [];
    const state = { surfaces: new Map() };
    const doc = (container && container.ownerDocument) || null;
    if (!doc) return { ok: false, surfaces: [], errors: [fail("NO_CONTAINER")] };
    try {
      if (!Array.isArray(messages) || !messages.length || messages.length > MAX_MESSAGES) {
        return { ok: false, surfaces: [], errors: [fail("INVALID_ENVELOPE")] };
      }
      messages.forEach((message) => (isObject(message) ? applyMessage(state, message, errors) : errors.push(fail("INVALID_MESSAGE"))));
      const sections = [];
      for (const surface of state.surfaces.values()) {
        const section = paintSurface(surface, doc, opts, errors);
        if (section) sections.push(section);
      }
      if (opts.strict === true && errors.length) return { ok: false, surfaces: [], errors };
      sections.forEach((section) => container.appendChild(section));
      return { ok: sections.length !== 0, surfaces: sections.map((section) => section.getAttribute("data-a2ui-surface")), errors };
    } catch (_) {
      return { ok: false, surfaces: [], errors: errors.concat(fail("RENDER_FAILED")) };
    }
  }

  // The readable text of a card block: table rows as table text, a card as
  // the content it draws (never its buttons or the a2ui JSON source).
  function plainText(input) {
    const parsed = parse(input);
    if (parsed.error) return null;
    const doc = (typeof document !== "undefined" && document && typeof document.createElement === "function") ? document : null;
    if (!doc) return null;
    const holder = doc.createElement("div");
    const result = render(holder, parsed.messages, { strict: true });
    if (!result.ok || result.errors.length) return null;
    const parts = Array.from(holder.children)
      .map(shownText)
      .filter((part) => typeof part === "string" && part.trim());
    const text = parts.join("\n\n").trim();
    return text || null;
  }

  return Object.freeze({
    VERSION,
    PROTOCOL_VERSION,
    CATALOG_ID: OWN_CATALOG_ID,
    COMPONENTS: Object.freeze(Object.keys(BUILDERS)),
    parse,
    render,
    plainText,
  });
});
