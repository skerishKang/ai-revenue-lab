// Connector pages — the Connectors screen keeps one line per connector and
// opens a dedicated page for the one you picked. The card elements themselves
// (their listeners, their endpoints, their state writers) are MOVED, never
// rebuilt: this module adds routing and layout, never connection authority.
(() => {
  "use strict";

  const VIEW_ID = "connectorsView";
  const GRID_ID = "connectorsGrid";
  const DETAIL_ID = "connectorDetail";
  const detailed = { card: null, home: null };

  function byId(id) { return document.getElementById(id); }

  function cards() {
    const grid = byId(GRID_ID);
    return grid ? Array.from(grid.querySelectorAll(".capability-card")) : [];
  }

  function connectorId(card) {
    return String(card.dataset.connector || card.id || "").replace(/^connector/, "") || card.id || "connector";
  }

  function nameOf(card) {
    const strong = card.querySelector("strong");
    return strong ? strong.textContent.trim() : "";
  }

  function markOf(card) {
    return String(card.dataset.serviceMark || "");
  }

  // Every tile and detail page speaks only the shared four-state vocabulary.
  // The card's own dataset is the state owner; this map translates it and
  // never copies a raw sentence (no “workspace”, no long server prose).
  function stateOf(card) {
    if (card.querySelector(".capability-soon")) return "soon";
    const raw = String(card.dataset.connectorStatus || "").toLowerCase();
    if (raw === "connected") return "connected";
    if (raw === "not_connected" || raw === "disconnected") return "disconnected";
    // No trusted Telegram/Slack workspace reader is a neutral "준비 중",
    // not proof of disconnection and not an operational check failure.
    if (raw === "unverified" && card.dataset.connectorDisplay === "unverified") return "unverified";
    if (raw === "connecting" || raw === "loading" || raw === "preparing" || raw === "") return "checking";
    return "failed";
  }

  function statusText(card) {
    const state = stateOf(card);
    if (state === "soon") return "곧 지원돼요";
    if (state === "unverified") {
      // Reuse the already reviewed localized workspace copy. No new visual
      // state, colour or server text enters the tile or detail title.
      const key = "connectors-workspace-unverified";
      const translated = window.__padiemLocale?.text?.(key);
      return translated && translated !== key
        ? translated : (card.querySelector("[data-connector-workspace]")?.textContent || "");
    }
    const vocab = window.PadiemConnectorVocabulary;
    return vocab ? (vocab.status(state) || "") : "";
  }

  function syncTile(card) {
    const line = card.querySelector(".connector-tile-status");
    if (!line) return;
    const text = statusText(card);
    if (line.textContent !== text) line.textContent = text;
  }

  function makeTiles() {
    if (!byId(GRID_ID)) return;
    cards().forEach((card) => {
      if (!card.classList.contains("connector-tile")) card.classList.add("connector-tile");
      if (!card.querySelector(".connector-tile-status")) {
        const line = document.createElement("span");
        line.className = "connector-tile-status";
        line.setAttribute("role", "status");
        const strong = card.querySelector("strong");
        if (strong) strong.after(line); else card.appendChild(line);
        card.setAttribute("tabindex", card.getAttribute("tabindex") || "0");
        card.setAttribute("role", "button");
      }
      syncTile(card);
    });
  }

  function groupAdvanced(card) {
    if (card.dataset.advancedGrouped) return;
    const alternate = card.querySelector("details.pc-pairing-alternate");
    if (!alternate || !alternate.parentNode) return;
    const advanced = document.createElement("details");
    advanced.className = "pc-connector-advanced";
    const summary = document.createElement("summary");
    summary.className = "pc-connector-advanced-summary";
    summary.textContent = "고급 설정";
    // Order: page head → connect → PC list → advanced at the very bottom.
    advanced.append(summary, alternate);
    card.appendChild(advanced);
    card.dataset.advancedGrouped = "1";
  }

  function setHash(value) {
    try { history.replaceState(null, "", value); } catch (_) {}
  }

  function openDetail(card) {
    const detail = byId(DETAIL_ID);
    const grid = byId(GRID_ID);
    const body = byId("connectorDetailBody");
    if (!detail || !grid || !body || !card) return;
    if (detailed.card === card) return;
    if (detailed.card) closeDetail(true);
    makeTiles();
    detailed.card = card;
    detailed.home = { parent: card.parentNode, next: card.nextSibling };
    body.appendChild(card);
    grid.hidden = true;
    detail.hidden = false;

    const title = byId("connectorDetailTitle");
    if (title) title.textContent = nameOf(card);
    const mark = byId("connectorDetailMark");
    if (mark) mark.textContent = markOf(card);
    const actions = byId("connectorDetailActions");
    const computer = card.dataset.connector === "computer" || card.id === "connectorComputerCard";
    if (actions) actions.hidden = !computer;
    syncDetailStatus(card);
    syncDetailRetry(card);
    if (computer) groupAdvanced(card);
    setHash("#connectors/" + connectorId(card));
  }

  function syncDetailStatus(card) {
    const status = byId("connectorDetailStatus");
    if (!status) return;
    // One row of truth: the shared vocabulary, plus how many PCs are linked
    // when at least one is (the page head reads “● 3대 연결됨”).
    // Only the server's active rows count as connected; paused rows are
    // named beside them instead of being folded into the connected number.
    const active = card.querySelectorAll('.pc-pairing-link .pc-pairing-state[data-state="active"]').length;
    const paused = card.querySelectorAll('.pc-pairing-link .pc-pairing-state[data-state="paused"]').length;
    const vocab = window.PadiemConnectorVocabulary;
    if (active > 0 && vocab) {
      const ko = !String(document.documentElement.lang || "ko").toLowerCase().startsWith("en");
      let line = ko ? "● " + active + "대 연결됨" : "● " + active + " connected";
      if (paused > 0) line += ko ? " · " + paused + "대 멈춤" : " · " + paused + " paused";
      if (status.textContent !== line) status.textContent = line;
      return;
    }
    const text = statusText(card);
    if (status.textContent !== text) status.textContent = text;
  }

  function syncDetailRetry(card) {
    let link = byId("connectorDetailRetry");
    const failed = stateOf(card) === "failed";
    if (!failed) { if (link) link.remove(); return; }
    if (link) return;
    const actions = byId("connectorDetailActions");
    if (!actions) return;
    link = document.createElement("button");
    link.type = "button";
    link.id = "connectorDetailRetry";
    link.className = "connector-detail-retry tool-secondary";
    link.textContent = "다시 확인";
    link.addEventListener("click", () => {
      const original = card.querySelector("#clawComputerDeviceStatusButton");
      if (original) original.click();
    });
    actions.appendChild(link);
  }

  function closeDetail(keepHash) {
    const detail = byId(DETAIL_ID);
    const grid = byId(GRID_ID);
    if (!detailed.card || !detail || !grid) return;
    const { card, home } = detailed;
    if (home && home.parent) {
      if (home.next && home.next.parentNode === home.parent) home.parent.insertBefore(card, home.next);
      else home.parent.appendChild(card);
    }
    detailed.card = null;
    detailed.home = null;
    detail.hidden = true;
    grid.hidden = false;
    makeTiles();
    if (!keepHash) setHash("#connectors");
  }

  function handleHash() {
    const view = byId(VIEW_ID);
    if (!view || view.hidden) return;
    // #8211: the screen-level fragment (the connection screen itself) says
    // nothing about a detail page — it must not close one that the entry that
    // just navigated here asked to open.
    if (String(location.hash || "") === "#padiem-connectors") return;
    const match = /^#connectors\/(.+)$/.exec(String(location.hash || ""));
    if (!match) { closeDetail(true); return; }
    const id = decodeURIComponent(match[1]);
    const card = cards().find((item) => connectorId(item) === id || item.dataset.connector === id || item.id === id);
    if (card) openDetail(card);
  }

  document.addEventListener("click", (event) => {
    const view = byId(VIEW_ID);
    if (!view || view.hidden) return;
    const back = event.target.closest && event.target.closest("#connectorDetailBack");
    if (back) { closeDetail(false); return; }
    if (event.target.closest && event.target.closest("#connectorDetailConnect")) {
      const flow = window.PadiemPcConnectFlow;
      if (flow && typeof flow.openModal === "function") flow.openModal();
      return;
    }
    if (detailed.card) return;
    const tile = event.target.closest && event.target.closest(".connector-tile");
    if (!tile) return;
    if (event.target.closest("button, a, input, select, textarea, summary")) return;
    openDetail(tile);
  });

  document.addEventListener("keydown", (event) => {
    if (detailed.card || event.key !== "Enter" && event.key !== " ") return;
    const tile = event.target.closest && event.target.closest(".connector-tile");
    if (!tile) return;
    event.preventDefault();
    openDetail(tile);
  });

  window.addEventListener("hashchange", handleHash);

  // The grid is moved into the view on first open; build the tiles then and
  // keep their one-line status in step with the nodes that own the truth.
  const observer = new MutationObserver(() => {
    makeTiles();
    if (detailed.card) {
      syncDetailStatus(detailed.card);
      syncDetailRetry(detailed.card);
      return;
    }
    const view = byId(VIEW_ID);
    if (view && !view.hidden && /^#connectors\//.test(String(location.hash || ""))) handleHash();
  });
  const start = () => {
    const host = byId(VIEW_ID) || document.body;
    observer.observe(host, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ["hidden", "data-connector-status", "data-connector-display"] });
    makeTiles();
    handleHash();
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true });
  else start();

  window.PadiemConnectorPages = Object.freeze({
    open: (id) => {
      const card = cards().find((item) => item.dataset.connector === id || connectorId(item) === id);
      if (card) openDetail(card);
    },
    close: () => closeDetail(false),
    current: () => (detailed.card ? connectorId(detailed.card) : null),
  });
})();
