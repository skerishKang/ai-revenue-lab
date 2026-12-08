/* #9601 follow-up — verified administrator grade picking.
 *
 * A server-verified administrator may pick every grade (free·plus·pro·max·
 * admin) in the mode panel to check lower-grade behaviour; the server
 * re-checks on save and on use. Members never see the grade list (hidden by
 * mode-panel-keys) and keep their account-fixed grade and title. This module
 * owns only that administrator branch: product-capabilities.js asks it
 * whether a tier is usable and how the panel heading reads, so the branch
 * does not grow the capabilities file (#7216 cap).
 */
(() => {
  "use strict";

  function administrator() {
    return window.PadiemTierSelection?.isAdministrator?.() === true;
  }

  function status(tier, memberStatus) {
    if (tier !== "admin" && administrator()) return "available";
    return memberStatus;
  }

  function mayPick(tier) {
    return tier === "admin" || administrator();
  }

  function heading(baseTitle, baseDescription) {
    if (!administrator()) return { title: baseTitle, description: baseDescription };
    const english = document.documentElement.lang === "en";
    return {
      title: english ? "Grade · model · reasoning" : "등급 · 모델 · 생각 깊이",
      description: english ? "Choose a grade to check." : "점검할 등급을 고르세요.",
    };
  }

  function syncHeading(panel, baseTitle, baseDescription) {
    if (!panel) return;
    const { title, description } = heading(baseTitle, baseDescription);
    const titleEl = panel.querySelector("[data-mode-title]");
    const descriptionEl = panel.querySelector("[data-mode-description]");
    if (titleEl) titleEl.textContent = title;
    if (descriptionEl) descriptionEl.textContent = description;
  }

  window.PadiemAdminTierSelect = Object.freeze({ administrator, status, mayPick, heading, syncHeading });
})();
