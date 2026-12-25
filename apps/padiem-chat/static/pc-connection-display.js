// One mapping from the server's PC connection verdict to the words and colour
// every screen uses. The server's six states are the only state words:
//
//   ready        연결됨 / Connected
//   preparing    연결 준비 중 / Preparing
//   offline      현재 연결 끊김 / PC offline
//   paused       일시 중지 / Paused
//   none         연결 안 됨 / Not connected
//   check_failed 확인 실패 · 다시 시도 / Check failed · Try again
//
// Surfaces never classify a link themselves: they read each link's server
// `connection_state` and ask this module for the display entry. `checking` and
// `guest` are transient client states for a read that has not settled yet or
// a signed-out page, not server verdicts. `login_ended` is the same kind: the
// server refused the read for the web session, so the PC itself is unknown.
(() => {
  "use strict";

  const STATES = Object.freeze([
    "ready", "preparing", "offline", "paused", "none", "check_failed",
  ]);
  // If an account has several links, show the most usable/actionable verdict.
  const ORDER = Object.freeze([
    "ready", "preparing", "offline", "paused", "check_failed", "none",
  ]);
  const TABLE = Object.freeze({
    ready: Object.freeze({
      ko: "연결됨", en: "Connected", color: "--success", tone: "success",
    }),
    preparing: Object.freeze({
      ko: "연결 준비 중", en: "Preparing", color: "--pc-warning", tone: "pending",
    }),
    offline: Object.freeze({
      ko: "현재 연결 끊김", en: "PC offline", color: "--muted", tone: "idle",
    }),
    paused: Object.freeze({
      ko: "일시 중지", en: "Paused", color: "--pc-warning", tone: "idle",
    }),
    none: Object.freeze({
      ko: "연결 안 됨", en: "Not connected", color: "--muted", tone: "idle",
    }),
    check_failed: Object.freeze({
      ko: "확인 실패 · 다시 시도", en: "Check failed · Try again",
      color: "--danger", tone: "error",
    }),
    checking: Object.freeze({
      ko: "확인 중…", en: "Checking…", color: "--accent-strong", tone: "pending",
    }),
    guest: Object.freeze({
      ko: "로그인하면 쓸 수 있어요", en: "Sign in to use",
      color: "--c3-small-copy-ink", tone: "idle",
    }),
    login_ended: Object.freeze({
      ko: "로그인이 끝났어요", en: "Your sign-in has ended",
      color: "--pc-warning", tone: "pending",
    }),
  });

  // The server's `offline_reason` word for a PC whose own helper stopped asking for work. It cannot
  // tell the three causes apart, so the sentence names all of them. A PC without the word (the old
  // connection path) keeps the plain state label.
  const OFFLINE_REASON = Object.freeze({
    helper_away: Object.freeze({
      ko: "PC가 꺼져 있거나, 로그인하지 않았거나, 연결 프로그램이 멈춰 있어요.",
      en: "The PC may be off, not signed in, or the connector may have stopped.",
    }),
  });

  function language() {
    const shared = window.__padiemLocale;
    const current = shared && typeof shared.getCurrent === "function"
      ? shared.getCurrent()
      : document.documentElement.lang;
    return String(current || "ko").toLowerCase().startsWith("en") ? "en" : "ko";
  }

  function of(state) {
    const key = Object.prototype.hasOwnProperty.call(TABLE, state) ? state : "check_failed";
    const entry = TABLE[key];
    const lang = language();
    return Object.freeze({
      state: key,
      label: entry[lang],
      color: "var(" + entry.color + ")",
      colorToken: entry.color,
      tone: entry.tone,
    });
  }

  function offlineReason(link) {
    if (!link || link.connection_state !== "offline") return "";
    const entry = Object.prototype.hasOwnProperty.call(OFFLINE_REASON, link.offline_reason)
      ? OFFLINE_REASON[link.offline_reason] : null;
    return entry ? entry[language()] : "";
  }

  // One line for all of the account's PCs: only when every offline PC gives the same reason.
  function sharedOfflineReason(links) {
    const offline = (Array.isArray(links) ? links : [])
      .filter((link) => link && link.connection_state === "offline");
    const reasons = new Set(offline.map(offlineReason));
    return reasons.size === 1 ? [...reasons][0] : "";
  }

  function aggregate(links) {
    if (!Array.isArray(links)) return "none";
    const seen = new Set();
    for (const link of links) {
      if (!link || typeof link !== "object") continue;
      const state = typeof link.connection_state === "string" ? link.connection_state : "";
      if (STATES.includes(state)) seen.add(state);
    }
    for (const state of ORDER) {
      if (seen.has(state)) return state;
    }
    return "none";
  }

  // How one PC is named on screen: "별명 (원래 이름)" with an alias, just the
  // machine name without one. The one place this shape is built — the PC list,
  // the pairing card, the connector PC list and the command result header all
  // call it. Neither name present answers null so the caller shows its own
  // unnamed wording.
  function name(link) {
    if (!link || typeof link !== "object") return null;
    const clean = (value) => (typeof value === "string" && value.trim()
      ? value.trim().replace(/\s+/g, " ") : null);
    const machine = clean(link.label);
    const alias = clean(link.alias);
    if (!alias) return machine;
    if (!machine) return alias;
    return alias + " (" + machine + ")";
  }

  window.PadiemPcConnectionDisplay = Object.freeze({
    STATES,
    of,
    label: (state) => of(state).label,
    color: (state) => of(state).color,
    aggregate,
    offlineReason,
    sharedOfflineReason,
    name,
  });
})();
