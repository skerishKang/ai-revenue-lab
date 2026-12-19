/* #9555 PR-4 — data-admin-mobile-table 공통 규칙의 카드 부분.
   좁은 폭에서만 행을 누르면(또는 행에 초점을 두고 Enter/Space를
   누르면) 그 행의 전체 정보를 아래에서 올라오는 카드로 보여 준다.
   넓은 폭에서는 아무것도 하지 않아 표가 지금 그대로 동작한다. */
(() => {
  "use strict";
  const NARROW = "(max-width: 640px)";
  let sheet = null, titleEl = null, listEl = null, closeBtn = null, sourceRow = null;

  function ensureSheet() {
    if (sheet) return;
    sheet = document.createElement("section");
    sheet.className = "ops-panel ops-table-sheet";
    sheet.hidden = true;
    sheet.setAttribute("role", "dialog");
    sheet.setAttribute("aria-label", "행 정보");
    const head = document.createElement("div");
    head.className = "ops-table-sheet-head";
    titleEl = document.createElement("h3");
    titleEl.className = "ops-table-sheet-title";
    closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "ops-table-sheet-close";
    closeBtn.textContent = "닫기";
    closeBtn.addEventListener("click", close);
    head.append(titleEl, closeBtn);
    listEl = document.createElement("dl");
    listEl.className = "ops-table-sheet-list";
    sheet.append(head, listEl);
    document.body.append(sheet);
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") close();
    });
  }

  function close() {
    if (!sheet || sheet.hidden) return;
    sheet.hidden = true;
    const row = sourceRow;
    sourceRow = null;
    if (row) row.focus();
  }

  function open(table, row) {
    if (!window.matchMedia(NARROW).matches) return;
    const heads = [...table.querySelectorAll("thead th")].map((th) => th.textContent.trim());
    const cells = [...row.cells];
    if (!heads.length || cells.length !== heads.length) return;
    ensureSheet();
    // 행이 전체 날짜를 따로 들고 있으면(예: 지표 표) 카드에도 그 값을 쓴다.
    const firstText = row.dataset.day || (cells[0] ? cells[0].textContent.trim() : "");
    titleEl.textContent = firstText;
    const parts = [];
    cells.forEach((cell, index) => {
      const dt = document.createElement("dt");
      dt.textContent = heads[index];
      const dd = document.createElement("dd");
      dd.textContent = index === 0 && row.dataset.day ? row.dataset.day : cell.textContent.trim();
      parts.push(dt, dd);
    });
    listEl.replaceChildren(...parts);
    if (!row.hasAttribute("tabindex")) row.tabIndex = 0;
    sourceRow = row;
    sheet.hidden = false;
    closeBtn.focus();
  }

  function focusableRows(body) {
    for (const row of body.querySelectorAll("tr")) {
      if (!row.hasAttribute("tabindex")) row.tabIndex = 0;
    }
  }

  function enhance(table) {
    if (table.dataset.adminMobileTable === "ready") return;
    table.dataset.adminMobileTable = "ready";
    const body = table.tBodies[0];
    if (!body) return;
    focusableRows(body);
    new MutationObserver(() => focusableRows(body)).observe(body, { childList: true });
    // 행 안 단추·입력란을 누르면 카드가 아니라 원래 동작(저장·수정·입력)을 따른다.
    const onInteractive = (event) =>
      Boolean(event.target.closest && event.target.closest("button, input, select, textarea, a"));
    body.addEventListener("click", (event) => {
      if (onInteractive(event)) return;
      const row = event.target.closest("tr");
      if (row) open(table, row);
    });
    body.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      if (onInteractive(event)) return;
      const row = event.target.closest("tr");
      if (!row) return;
      event.preventDefault();
      open(table, row);
    });
  }

  function init() {
    for (const table of document.querySelectorAll("table[data-admin-mobile-table]")) enhance(table);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
  window.PadiemAdminTableMobile = Object.freeze({ enhance, close });
})();
