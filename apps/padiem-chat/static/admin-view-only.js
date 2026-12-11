/* #9555 0단계 — 보기 전용 관리자 화면 표시.
 *
 * 서버가 이미 모든 관리자 쓰기 API를 403으로 막는다(라우트 표 전수 시험이 고정).
 * 이 모듈은 화면의 약속일 뿐이다: 저장된 역할이 VIEW_ONLY면
 *   1) 문서에 표시를 남기고(html[data-admin-view-only]),
 *   2) "보기 전용 계정" 안내를 한 줄 삽입하고,
 *   3) 쓰기 단추·입력을 비활성 모양으로 바꾸고 다시 누를 수 없게 한다.
 * 새 쓰기 단추가 이 모듈의 목록에 없어도 서버 거절은 그대로 작동한다.
 * 목록에 없는 단추를 되살리는 일은 하지 않는다.
 */
(() => {
  "use strict";
  const VIEW_ONLY = "VIEW_ONLY";
  const NOTICE_ID = "adminViewOnlyNotice";
  const NOTICE_TEXT = "보기 전용 계정 — 저장·실행·삭제는 막혀 있습니다";
  // 쓰기 단추·입력의 공개 식별자. 같은 클래스가 읽기(새로 읽기)에도 쓰이는
  // ops-reload는 여기에 넣지 않고, 쓰기 버튼에 data-admin-write를 붙인다.
  const LOCK_SELECTORS = Object.freeze([
    ".ops-reply-send",
    ".ops-ai-toggle",
    ".ops-status-select",
    "[data-ext-page] .btn",
    "[data-admin-write]",
  ].join(","));
  // 서버 쓰기가 아니라서 잠그지 않는 것: 입력 지우기·화면 이동 같은 로컬 동작.
  const KEEP = (el) => el.closest("[data-view-only-keep]") !== null;

  function locked() {
    return document.documentElement.dataset.adminViewOnly === "1";
  }

  function ensureNotice() {
    if (document.getElementById(NOTICE_ID)) return;
    const note = document.createElement("p");
    note.id = NOTICE_ID;
    note.className = "admin-view-only-note";
    note.setAttribute("role", "note");
    note.textContent = NOTICE_TEXT;
    // 어느 화면에서든 보이는 자리: 왼쪽 메뉴 아래 권한 표시 옆(#9494), 그리고
    // 모델 관리 화면의 머리 위. 두 화면 모두 main 영역이 있어 그 앞에 붙인다.
    const sideCaption = document.getElementById("roleCaption");
    if (sideCaption && sideCaption.parentElement) {
      sideCaption.parentElement.insertBefore(note, sideCaption);
      return;
    }
    const main = document.querySelector("main") || document.body;
    main.insertBefore(note, main.firstChild);
  }

  function lock(el) {
    if (el.tagName === "INPUT" || el.tagName === "SELECT" || el.tagName === "TEXTAREA") {
      el.readOnly = true;
      if (el.tagName !== "TEXTAREA") el.disabled = true;
    } else {
      el.disabled = true;
    }
    el.setAttribute("aria-disabled", "true");
    el.dataset.viewOnlyLocked = "1";
    el.title = "보기 전용 계정";
  }

  function sweep() {
    if (!locked()) return;
    ensureNotice();
    for (const el of document.querySelectorAll(LOCK_SELECTORS)) {
      if (KEEP(el)) continue;
      // 렌더 코드가 disabled를 되돌릴 수 있어 이미 잠긴 요소도 매번 다시 잠근다.
      lock(el);
    }
  }

  function activate() {
    document.documentElement.dataset.adminViewOnly = "1";
    sweep();
    // 각 페이지 모듈은 데이터를 읽은 뒤 단추를 새로 그린다. 바뀐 부분만
    // 다시 잠그면 되므로 관찰기는 가볍게 유지한다(관리자 화면은 단일 탭).
    const observer = new MutationObserver(() => sweep());
    observer.observe(document.body, { childList: true, subtree: true });
  }

  async function readSessionRole() {
    // admin-session-shared를 싣는 화면은 공유 답을 쓰고, 아니면 스스로 한 번 읽는다.
    if (window.PadiemAdminSession) {
      const reply = await window.PadiemAdminSession.read();
      return (reply && reply.status === 200 && reply.data
              && reply.data.authenticated === true) ? reply.data.role : null;
    }
    try {
      const response = await fetch("/api/admin/session", {
        headers: { Accept: "application/json" },
        credentials: "same-origin", cache: "no-store",
      });
      const data = await response.json().catch(() => null);
      return (response.status === 200 && data && data.authenticated === true)
        ? (typeof data.role === "string" ? data.role : null) : null;
    } catch (_) {
      return null;
    }
  }

  async function selfStart() {
    try {
      if (await readSessionRole() === VIEW_ONLY) activate();
    } catch (_) {}
  }

  window.PadiemAdminViewOnly = Object.freeze({
    /** The host already read the session (admin.js): one call, no extra fetch. */
    setRole: (role) => { if (role === VIEW_ONLY) activate(); },
    locked,
  });

  void selfStart();
})();
