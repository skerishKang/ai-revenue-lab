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

  function isComputerCard(card) {
    return Boolean(card) && (card.dataset.connector === "computer"
      || card.id === "connectorComputerCard");
  }

  // The computer card has ONE judgement: the pairing list snapshot, classified
  // by the shared state module and worded by the shared display table — the
  // same value the PC list rows and the card's own status line read. The tile
  // and the page head must show that word; they never re-derive a PC verdict
  // from the connector status words (those belong to the other services).
  function computerVerdict(card) {
    const flow = window.PadiemPcConnectFlow;
    const shared = window.PadiemComputerConnectionState;
    if (flow && typeof flow.current === "function" && shared
        && typeof shared.classifyPairing === "function") {
      let snapshot = null;
      try { snapshot = flow.current(); } catch (_error) { snapshot = null; }
      if (snapshot && typeof snapshot === "object" && snapshot.endpointMissing !== true) {
        return shared.classifyPairing(snapshot);
      }
    }
    // Pages without the connect flow keep the legacy card words.
    const raw = String((card && card.dataset.connectorStatus) || "").toLowerCase();
    const legacy = {
      connected: "ready", disconnected: "none", not_connected: "none",
      connecting: "checking", loading: "checking", preparing: "checking",
      failed: "check_failed", unavailable: "check_failed", unverified: "checking",
      "": "checking",
    };
    const mapped = legacy[raw] || raw;
    return mapped === "guest" ? "checking" : mapped;
  }

  function computerLabel(card) {
    const state = computerVerdict(card);
    const display = window.PadiemPcConnectionDisplay;
    if (display && typeof display.of === "function") return display.of(state).label;
    return state;
  }

  // Every other tile and detail page speaks only the shared four-state
  // vocabulary. The card's own dataset is the state owner for the connector
  // services; this map translates it and never copies a raw sentence.
  function stateOf(card) {
    if (card.querySelector(".capability-soon")) return "soon";
    if (isComputerCard(card)) {
      const keys = {
        ready: "connected", preparing: "checking", offline: "offline",
        paused: "paused", none: "disconnected", check_failed: "failed",
        checking: "checking", login_ended: "login", guest: "login",
      };
      return keys[computerVerdict(card)] || "checking";
    }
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
    if (isComputerCard(card)) return computerLabel(card);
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
    // One word for this page: the computer card shows the shared PC verdict
    // word (the same word as its list rows and status line); every other
    // connector page shows its shared connector vocabulary word. There is no
    // second PC count line that could disagree with the rows below it.
    const text = (isComputerCard(card) && window.PadiemPcLogin?.sentence(computerVerdict(card)))
      || statusText(card);
    if (status.textContent !== text) status.textContent = text;
  }

  // The web session ended: one sign-in button takes the place of 연결하기 and
  // 다시 확인, because neither can answer before the sign-in.
  function syncDetailLogin(card) {
    const login = window.PadiemPcLogin;
    const wanted = Boolean(login) && isComputerCard(card) && stateOf(card) === "login";
    // Every install, pairing and retry control of this page waits with it.
    for (const node of [byId("connectorDetailConnect"), byId("connectorsLiveStatus"),
      card.querySelector(".pc-pairing"), card.querySelector(".pc-connector-advanced")]) {
      if (node && node.hidden !== wanted) node.hidden = wanted;
    }
    let action = byId("connectorDetailLogin");
    if (!wanted) { if (action) action.remove(); return; }
    if (!action) {
      action = login.button("connector-detail-connect tool-primary");
      action.id = "connectorDetailLogin";
      byId("connectorDetailActions")?.appendChild(action);
    }
    const label = login.actionLabel(computerVerdict(card));
    if (action.textContent !== label) action.textContent = label;
  }

  function syncDetailRetry(card) {
    syncDetailLogin(card);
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
    const live = byId("connectorsLiveStatus");
    if (live) live.hidden = false; // the grid's own status line, for every service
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
      if (window.PadiemPcLogin) void window.PadiemPcLogin.offerInstall();
      else if (flow && typeof flow.openModal === "function") flow.openModal();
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
    // The shared words follow the screen language: repaint the one status
    // line and the tiles when the document language switches.
    new MutationObserver(() => {
      makeTiles();
      if (detailed.card) {
        syncDetailStatus(detailed.card);
        syncDetailRetry(detailed.card);
      }
    }).observe(document.documentElement, { attributes: true, attributeFilter: ["lang"] });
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
