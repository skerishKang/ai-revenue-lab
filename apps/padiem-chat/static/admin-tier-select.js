/* #9601 follow-up — verified administrator grade picking.
 *
 * A server-verified administrator may pick every grade (free·plus·pro·max·
 * admin) in the mode panel to check lower-grade behaviour; the server
 * re-checks on save and on use. Members never see the grade list (hidden by
 * mode-panel-keys) and keep their account-fixed grade and title. This module
 * owns only that administrator branch: product-capabilities.js asks it
 * whether a tier is usable, how the panel heading reads, and (#9637) keeps
 * the administrator grade dropdown in sync, so the branch does not grow the
 * capabilities file (#7216 cap).
 *
 * #9637: the panel title is "모델 · 생각 깊이" for everyone and the old
 * description sentence is gone. Administrators pick the grade from a
 * full-width dropdown labelled only "등급" instead of the five cards.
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

  function heading(baseTitle) {
    return { title: baseTitle, description: "" };
  }

  function syncHeading(panel, baseTitle) {
    if (!panel) return;
    const { title } = heading(baseTitle);
    const titleEl = panel.querySelector("[data-mode-title]");
    const descriptionEl = panel.querySelector("[data-mode-description]");
    if (titleEl) titleEl.textContent = title;
    if (descriptionEl) { descriptionEl.textContent = ""; descriptionEl.hidden = true; }
  }

  function gradeSelect(panel) {
    let select = panel.querySelector("#modeAdminGradeSelect");
    if (select) return select;
    const list = panel.querySelector(".mode-option-list");
    // #9637: reuse the BYOK field classes (no new CSS rules — the structure
    // ratchet counts rules per file against the base tree).
    const row = document.createElement("label");
    row.className = "mode-custom-key-label";
    row.dataset.adminGradeRow = "true";
    const label = document.createElement("span");
    label.textContent = document.documentElement.lang === "en" ? "Grade" : "등급";
    select = document.createElement("select");
    select.id = "modeAdminGradeSelect";
    select.className = "mode-custom-select";
    select.addEventListener("change", () => {
      const api = window.PadiemTierSelection;
      if (!api?.set?.(select.value)) { select.value = api?.get?.() || select.value; return; }
      api.close?.();
    });
    row.append(label, select);
    if (list) list.before(row); else panel.appendChild(row);
    return select;
  }

  function syncGradeDropdown(panel) {
    if (!panel) return;
    const select = gradeSelect(panel);
    const row = select.closest("[data-admin-grade-row]");
    const isAdmin = administrator();
    if (row) row.hidden = !isAdmin;
    const list = panel.querySelector(".mode-option-list");
    // The dropdown replaces the cards for administrators; members keep the
    // #9569 hidden list and never see either control.
    if (list) list.hidden = isAdmin ? true : list.hidden;
    if (!isAdmin) return;
    const cards = [...panel.querySelectorAll(".mode-option-list [data-mode-value]")];
    const wanted = cards.map((card) => {
      const name = card.querySelector("strong")?.textContent?.trim() || card.dataset.modeValue;
      const state = card.dataset.modeStatus || "";
      const mark = card.querySelector(".mode-option-state")?.textContent?.trim() || "";
      return {
        value: card.dataset.modeValue,
        text: state === "available" || !mark ? name : `${name} · ${mark}`,
        disabled: state === "unavailable",
      };
    });
    const signature = wanted.map((row) => row.value + "|" + row.text + "|" + row.disabled).join(";");
    if (select.dataset.signature !== signature) {
      select.dataset.signature = signature;
      select.replaceChildren(...wanted.map((row) => {
        const option = document.createElement("option");
        option.value = row.value;
        option.textContent = row.text;
        option.disabled = row.disabled;
        return option;
      }));
    }
    select.value = window.PadiemTierSelection?.get?.() || "";
  }

  window.PadiemAdminTierSelect = Object.freeze({ administrator, status, mayPick, heading, syncHeading, syncGradeDropdown });
})();
