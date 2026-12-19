/* #9569 — 등급 패널 열기와 키보드 이동(새 기능은 새 모듈). */
(() => {
  "use strict";
  function open(panel, pill, customOption) {
    if (!panel || !pill) return;
    window.PadiemConversationOptions?.preparePanel?.();
    // #9601/#9637: members keep the #9569 hidden list (account-fixed grade).
    // Administrators pick from the grade dropdown (#9637); the cards show
    // only as a fallback when that dropdown is absent.
    const list = panel.querySelector(".mode-option-list");
    if (list) {
      const admin = window.PadiemTierSelection?.isAdministrator?.() === true;
      list.hidden = !(admin && !panel.querySelector("#modeAdminGradeSelect"));
    }
    panel.hidden = false;
    pill.setAttribute("aria-expanded", "true");
    const depth = panel.querySelector("#conversationDepth");
    if (depth && !depth.disabled) depth.focus();
    else if (customOption) customOption.focus();
  }
  function wire(panel, pill) {
    if (!panel || panel.dataset.keysWired === "true") return;
    panel.dataset.keysWired = "true";
    panel.addEventListener("keydown", (event) => {
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
      const items = [...panel.querySelectorAll("select:not(:disabled), input:not(:disabled), button:not(:disabled), a[href], [tabindex='0']")]
        .filter((el) => !el.hidden && el.offsetParent !== null);
      if (!items.length) return;
      const index = items.indexOf(document.activeElement);
      event.preventDefault();
      if (event.key === "Home") items[0].focus();
      else if (event.key === "End") items[items.length - 1].focus();
      else if (event.key === "ArrowDown") items[(index + 1) % items.length].focus();
      else items[(index - 1 + items.length) % items.length].focus();
    });
    if (pill) {
      pill.addEventListener("keydown", (event) => {
        if (event.key !== "ArrowDown" || panel.hidden) return;
        event.preventDefault();
        const first = panel.querySelector("#conversationDepth:not(:disabled), select:not(:disabled), button:not(:disabled)");
        if (first) first.focus();
      });
    }
  }
  window.PadiemModePanelKeys = Object.freeze({ wire, open });
})();
