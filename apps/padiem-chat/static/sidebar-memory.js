/* 2026-12-02: the recent-conversations list starts folded; whether the person opened it
 * is remembered in this browser so the next visit starts the same way.
 * #9612: both lists now start expanded; a remembered fold is still honored, and
 * the recent-work zone uses the same rule with its own separate key.
 *
 * ONE key, ONE boolean ("1" opened / "0" folded), nothing else. No account, title,
 * conversation or token is ever written. A browser that refuses storage (private mode,
 * a full quota, a policy) simply starts folded each time: every call is guarded.
 * The reviewed call shapes below are the only browser-storage use this file may have; the
 * B62 browser persistence audit pins them.
 */
(function (root) {
  "use strict";
  const HISTORY_EXPANDED_KEY = "padiem.chat.sidebar.historyExpanded";
  const RUNS_EXPANDED_KEY = "padiem.chat.sidebar.runsExpanded";

  // true / false when a person chose, null when nobody did (or storage is unavailable).
  function read(kind) {
    try {
      if (kind === "history") {
        const value = window.localStorage.getItem(HISTORY_EXPANDED_KEY);
        return value === "1" ? true : (value === "0" ? false : null);
      }
      if (kind === "runs") {
        const value = window.localStorage.getItem(RUNS_EXPANDED_KEY);
        return value === "1" ? true : (value === "0" ? false : null);
      }
      return null;
    } catch (_) {
      return null;
    }
  }

  function write(kind, expanded) {
    try {
      if (kind === "history") {
        if (expanded === true) window.localStorage.setItem(HISTORY_EXPANDED_KEY, "1");
        else window.localStorage.setItem(HISTORY_EXPANDED_KEY, "0");
      } else if (kind === "runs") {
        if (expanded === true) window.localStorage.setItem(RUNS_EXPANDED_KEY, "1");
        else window.localStorage.setItem(RUNS_EXPANDED_KEY, "0");
      }
    } catch (_) {
      /* the choice only lasts for this visit */
    }
  }

  root.PadiemSidebarMemory = Object.freeze({ read, write });
})(typeof window !== "undefined" ? window : this);
