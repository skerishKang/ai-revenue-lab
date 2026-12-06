/* #9494 — 관리자 허브를 주제별 페이지로 나눈다. 해시가 유일한 상태다.
   페이지 전환은 표시만 바꾸고, 각 페이지의 데이터는 그 페이지를 연 뒤에
   해당 모듈이 읽는다(admin.js·admin-ops.js가 onShow로 받아 간다). */
(() => {
  "use strict";
  const PAGES = Object.freeze(["overview", "ops", "alerts", "pc", "audit"]);
  // 기존 운영센터 탭 해시는 운영센터 페이지의 한 탭으로 계속 연다.
  const HASHES = Object.freeze({
    "#overview": "overview",
    "#ops": "ops",
    "#ops-inbox": "ops",
    "#ops-members": "ops",
    "#ops-journal": "ops",
    "#ops-scores": "ops",
    "#ops-news": "ops",
    "#alerts": "alerts",
    "#pc": "pc",
    "#audit": "audit",
  });
  const listeners = [];
  let current = "overview";

  function pageFor(hash) {
    return Object.prototype.hasOwnProperty.call(HASHES, hash)
      ? HASHES[hash] : "overview";
  }

  function apply() {
    current = pageFor(window.location.hash);
    for (const section of document.querySelectorAll("[data-admin-page]")) {
      section.hidden = section.dataset.adminPage !== current;
    }
    for (const link of document.querySelectorAll("[data-admin-link]")) {
      const on = link.dataset.adminLink === current;
      link.classList.toggle("selected", on);
      if (on) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    for (const listener of listeners) {
      try { listener(current); } catch (_) {}
    }
  }

  window.PadiemAdminPages = Object.freeze({
    pages: PAGES,
    current: () => current,
    show(page) {
      if (!PAGES.includes(page)) return;
      if (window.location.hash === "#" + page) apply();
      else window.location.hash = "#" + page;
    },
    onShow(listener) {
      if (typeof listener === "function") listeners.push(listener);
    },
  });

  window.addEventListener("hashchange", apply);
  apply();
})();
