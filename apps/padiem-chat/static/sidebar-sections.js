/* #9612: sidebar section fold + first-three visibility, one module for all zones.
 *
 * Projects / Recent conversations / Recent work share one rule:
 * - heading row toggle with aria-expanded, expanded by default;
 * - a remembered fold (sidebar-memory.js, history + runs keys) is honored;
 * - when folded, only the heading row stays (is-collapsed hides the body);
 * - when expanded, at most three rows show, with a "more" row when more exist.
 *
 * The data modules (project/history/run-history) own fetching and drawing.
 * This module only toggles visibility of already-drawn rows: rows past the
 * third get the hidden attribute, and a shared more row appears. Clicking
 * more reveals all drawn rows. A folded zone never asks its data module to
 * load: the padiem:sidebar-section announcement fires only on expand, and
 * the run-history module listens for kind "runs" exactly like history.
 * No server state changes here.
 */
(function (root, doc) {
  "use strict";
  if (!doc) return;

  var ZONES = [
    { section: "projectsSection", button: "projectsToggleButton", kind: "projects",
      list: "projectsList", empty: "projectsEmpty", rows: ".project-row:not(.project-more-row)",
      moreLabel: null },
    { section: "historySection", button: "historyToggleButton", kind: "history",
      list: "historyList", empty: "historyEmpty", rows: ".history-row:not(.history-skeleton):not(.history-load-failed)",
      moreLabel: null },
    { section: "runsSection", button: "runsToggleButton", kind: "runs",
      list: "runsList", empty: "runsEmpty", rows: ".sidebar-run-row",
      moreLabel: null },
  ];
  var VISIBLE_LIMIT = 3;  // tier-limit-keep: 3 사이드바 구역 표시 개수(사용량 한도 아님)
  var expandedAll = {};

  function korean() {
    return (doc.documentElement.lang || "ko").toLowerCase().startsWith("ko");
  }

  function zoneName(kind) {
    if (kind === "projects") return korean() ? "프로젝트" : "Projects";
    if (kind === "runs") return korean() ? "최근 작업" : "Recent work";
    return korean() ? "최근 대화" : "Recent conversations";
  }

  function announce(kind, expanded) {
    try {
      doc.dispatchEvent(new CustomEvent("padiem:sidebar-section", {
        detail: { kind: kind, expanded: expanded },
      }));
    } catch (_) { /* an old browser without CustomEvent just does not announce */ }
  }

  function applyVisibility(zone) {
    var list = doc.getElementById(zone.list);
    if (!list) return;
    var rows = Array.prototype.slice.call(list.querySelectorAll(zone.rows));
    var showAll = expandedAll[zone.kind] === true;
    rows.forEach(function (row, index) {
      if (showAll || index < VISIBLE_LIMIT) row.removeAttribute("hidden");
      else row.setAttribute("hidden", "");
    });
    var moreRow = list.querySelector(".sidebar-sections-more-row");
    var needsMore = !showAll && rows.length > VISIBLE_LIMIT;
    if (needsMore && !moreRow) {
      moreRow = doc.createElement("div");
      moreRow.className = "sidebar-sections-more-row";
      var button = doc.createElement("button");
      button.type = "button";
      button.className = "recent-item";
      button.textContent = korean() ? "더 보기" : "Show more";
      button.addEventListener("click", function () {
        expandedAll[zone.kind] = true;
        applyVisibility(zone);
      });
      moreRow.appendChild(button);
      list.appendChild(moreRow);
    } else if (!needsMore && moreRow) {
      moreRow.remove();
    }
  }

  function setup(zone) {
    var section = doc.getElementById(zone.section);
    var button = doc.getElementById(zone.button);
    if (!section || !button) return;
    var memory = root && root.PadiemSidebarMemory;
    var remembered = zone.kind === "history" || zone.kind === "runs";
    // Default expanded. A remembered fold ("0") is honored; no memory means expanded.
    var saved = remembered && memory && typeof memory.read === "function"
      ? memory.read(zone.kind) : null;
    var collapsed = saved === false;
    expandedAll[zone.kind] = false;  // tier-limit-keep: 3 표시 상태 기본값

    function apply() {
      section.classList.toggle("is-collapsed", collapsed);
      button.setAttribute("aria-expanded", collapsed ? "false" : "true");
      var action = collapsed
        ? (korean() ? "펼치기" : "Expand")
        : (korean() ? "접기" : "Collapse");
      button.setAttribute("aria-label", zoneName(zone.kind) + " " + action);
      button.title = zoneName(zone.kind) + " " + action;
    }

    button.addEventListener("click", function () {
      collapsed = !collapsed;
      if (collapsed && zone.kind === "history") {
        section.querySelectorAll(".history-actions[open]").forEach(function (node) { node.open = false; });
      }
      apply();
      if (remembered && memory && typeof memory.write === "function") memory.write(zone.kind, !collapsed);
      if (!collapsed) {
        applyVisibility(zone);
        if (remembered) announce(zone.kind, true);
      }
    });

    apply();
    // Watch the list: when a data module draws again, re-apply the 3-row cap.
    var list = doc.getElementById(zone.list);
    if (list && typeof MutationObserver === "function") {
      var observer = new MutationObserver(function () {
        if (!collapsed) applyVisibility(zone);
      });
      observer.observe(list, { childList: true });
    }
    if (!collapsed) {
      applyVisibility(zone);
      if (remembered) announce(zone.kind, true);
    }
  }

  ZONES.forEach(setup);
})(typeof window !== "undefined" ? window : null, typeof document !== "undefined" ? document : null);
