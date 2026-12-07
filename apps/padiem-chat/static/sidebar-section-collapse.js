/* #4890 follow-up: presentation-only collapse for Projects and Recent Chats.
 * #9564 2차: Recent Work joins the same remembered-fold rule (separate key).
 * No changes to server state, conversation/project handlers, or their contents.
 * Projects: the boolean is runtime-only and refresh defaults to expanded.
 * Recent chats (2026-12-02): the list starts folded and is read from the server only when
 * it is opened. The choice is remembered by sidebar-memory.js (this file stores nothing)
 * and announced on the document so the history module can load the list.
 */
(function (root, doc) {
  "use strict";
  if (!doc) return;
  const groups = [
    ["projectsSection", "projectsToggleButton", "projects"],
    ["historySection", "historyToggleButton", "history"],
    ["runsSection", "runsToggleButton", "runs"],
  ];
  const remembered = (kind) => kind === "history" || kind === "runs";
  const korean = () => (doc.documentElement.lang || "ko").toLowerCase().startsWith("ko");
  function setup(sectionId, buttonId, kind) {
    const section = doc.getElementById(sectionId);
    const button = doc.getElementById(buttonId);
    if (!section || !button) return;
    // Recent chats/work start folded unless this browser remembers the person opened them.
    const memory = root && root.PadiemSidebarMemory;
    let collapsed = remembered(kind)
      ? !(memory && typeof memory.read === "function" && memory.read(kind) === true)
      : false;
    function announce() {
      try {
        doc.dispatchEvent(new CustomEvent("padiem:sidebar-section", {
          detail: { kind: kind, expanded: !collapsed },
        }));
      } catch (_) { /* an old browser without CustomEvent just does not announce */ }
    }
    function apply() {
      section.classList.toggle("is-collapsed", collapsed);
      button.setAttribute("aria-expanded", collapsed ? "false" : "true");
      const name = kind === "projects"
        ? (korean() ? "프로젝트" : "Projects")
        : kind === "runs"
          ? (korean() ? "최근 작업" : "Recent work")
          : (korean() ? "최근 대화" : "Recent conversations");
      const action = collapsed
        ? (korean() ? "펼치기" : "Expand")
        : (korean() ? "접기" : "Collapse");
      button.setAttribute("aria-label", name + " " + action);
      button.title = name + " " + action;
    }
    button.addEventListener("click", () => {
      collapsed = !collapsed;
      // Closing the history area also closes an open three-dot popup.
      if (collapsed && kind === "history") {
        section.querySelectorAll(".history-actions[open]").forEach((node) => { node.open = false; });
      }
      apply();
      if (remembered(kind) && memory && typeof memory.write === "function") memory.write(kind, !collapsed);
      if (remembered(kind)) announce();
    });
    apply();
    // A remembered "opened" starts the list the same way a click does.
    if (remembered(kind) && !collapsed) announce();
  }
  groups.forEach(([sectionId, buttonId, kind]) => setup(sectionId, buttonId, kind));
})(typeof window !== "undefined" ? window : null, typeof document !== "undefined" ? document : null);
