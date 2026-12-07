/* 2026-12-02: the recent-conversations list starts folded; whether the person opened it
 * is remembered in this browser so the next visit starts the same way.
 * #9564 2차: the sidebar recent-work zone uses the same remembered-fold rule
 * with its own separate key.
 *
 * One key per zone, ONE boolean ("1" opened / "0" folded), nothing else. No
 * account, title, conversation or token is ever written. A browser that refuses
 * storage (private mode, a full quota, a policy) simply starts folded each
 * time: every call is guarded.
 * The reviewed call shapes below are the only browser-storage use this file may have; the
 * B62 browser persistence audit pins them.
 */
(function (root) {
  "use strict";
  const HISTORY_EXPANDED_KEY = "padiem.chat.sidebar.historyExpanded";
  const RUNS_EXPANDED_KEY = "padiem.chat.sidebar.runsExpanded";

  function keyFor(kind) {
    if (kind === "history") return HISTORY_EXPANDED_KEY;
    if (kind === "runs") return RUNS_EXPANDED_KEY;
    return null;
  }

  // true / false when a person chose, null when nobody did (or storage is unavailable).
  function read(kind) {
    const key = keyFor(kind);
    if (!key) return null;
    try {
      const value = window.localStorage.getItem(key);
      return value === "1" ? true : (value === "0" ? false : null);
    } catch (_) {
      return null;
    }
  }

  function write(kind, expanded) {
    const key = keyFor(kind);
    if (!key) return;
    try {
      if (expanded === true) window.localStorage.setItem(key, "1");
      else window.localStorage.setItem(key, "0");
    } catch (_) {
      /* the choice only lasts for this visit */
    }
  }

  root.PadiemSidebarMemory = Object.freeze({ read, write });
})(typeof window !== "undefined" ? window : this);
