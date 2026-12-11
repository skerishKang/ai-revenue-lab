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
  // #9555 PR1: 페이지 머리의 제목·설명·경로. 페이지 본문은 바꾸지 않는다.
  const FRAME_TITLES = Object.freeze({
    overview: ["개요", "이 계정으로 열 수 있는 관리 화면과 세션 권한을 봅니다."],
    ops: ["운영센터", "받은 의견과 회원·사용 일지·점수·새 소식을 한곳에서 봅니다."],
    alerts: ["알림 채널", "새 의견과 사용 일지가 들어오면 설정된 채널로 짧게 알립니다."],
    pc: ["PC", "관리 PC 계약과 도우미 버전·단계적 배포를 봅니다."],
    audit: ["감사 기록", "운영 변경과 회원 상세 열람이 누가·언제·무엇을로 남습니다."],
  });
  const listeners = [];
  let current = "overview";

  function pageFor(hash) {
    // 받은함 해시는 필터·페이지 파라미터를 실을 수 있다(#ops-inbox?status=…).
    const base = String(hash).split("?")[0];
    return Object.prototype.hasOwnProperty.call(HASHES, base)
      ? HASHES[base] : "overview";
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
    const frame = FRAME_TITLES[current];
    if (frame) {
      for (const el of document.querySelectorAll("[data-frame-title]")) el.textContent = frame[0];
      for (const el of document.querySelectorAll("[data-frame-desc]")) el.textContent = frame[1];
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
