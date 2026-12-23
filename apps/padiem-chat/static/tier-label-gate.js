/* B62 #9500 — 모델 단추의 등급 이름은 서버가 확인한 뒤에만 그린다.
 *
 * 새로고침 때 product-capabilities는 부팅 기본값(free)을 먼저 그렸다가 로그인
 * 확인 → 관리자 판정 → 저장된 선택 응답 뒤에 실제 등급으로 바꿨다. 브라우저
 * 기본값은 계정에 대한 사실이 아니므로(#5222 서버 판정 기준), 확인이 끝날 때까지
 * 라벨은 등급 이름 없는 중립 자리 표시로 두고 단추의 상자 폭을 등급 이름과
 * 플레이스홀더가 한 폭을 공유하도록 예약해서 첫 화면이 밀리지 않게 한다(CLS 0).
 *
 * 이 파일이 없는 환경(동작 하니스가 본 모듈만 적재)에서는 product-capabilities가
 * 오늘과 같은 그리기를 그대로 한다 — 게이트는 표시만 갈라 놓는다.
 */
(() => {
  "use strict";

  // 응답이 아예 오지 않는 상황에서 플레이스홀더를 영원히 붙잡아 두지 않는다:
  // 기한 뒤에는 서버가 확인한 범위의 최선 값(아무 확인도 없으면 게스트 기본값)을
  // 한 번 그린다. 실패 닫힘 방향이며 확인 전 값을 실행 가능하게 보이지 않는다.
  const TIER_VERIFY_DEADLINE_MS = 8000; // tier-limit-keep: 2 확인 읽기 전체(재시도·관리자 판정 5초)보다 긴 상한
  const TIER_NAMES = ["free", "plus", "pro", "max", "admin"];

  let verified = false;
  let deadlineTimer = null;
  let reservePx = 0;
  let reserveKey = "";
  // 마지막 그리기 맥락: 기한 도달·확인 신호 시점에 product-capabilities를 다시
  // 부르지 않고도 같은 대상을 다시 그릴 수 있게 기억해 둔다.
  let lastDraw = null;

  function setText(element, value) {
    if (element && element.textContent !== value) element.textContent = value;
  }

  function armDeadline() {
    if (deadlineTimer !== null || verified) return;
    deadlineTimer = setTimeout(() => {
      deadlineTimer = null;
      settle();
    }, TIER_VERIFY_DEADLINE_MS);
  }

  function isVerified() {
    return verified;
  }

  function settle() {
    if (verified) return false;
    verified = true;
    if (deadlineTimer !== null) {
      clearTimeout(deadlineTimer);
      deadlineTimer = null;
    }
    // 확인이 끝났으니 기억해 둔 대상을 다시 그린다: 플레이스홀더에서 곧장
    // 서버가 확인한 등급으로, 등급 이름이 중간에 다른 값으로 나타나지 않는다.
    if (lastDraw) draw(lastDraw.label, lastDraw.pill, lastDraw.copy, lastDraw.activeLabel);
    return true;
  }

  function reserveWidth(label, copy) {
    // 등급 이름 전부와 플레이스홀더가 한 폭을 공유하게 최대 이름의 폭을 재어
    // 예약한다. 레이아웃이 없는 문서(하니스)에서는 재지 않아 오늘의 자연 폭이
    // 유지되고, 실행 브라우저에서는 새로고침 전체에 단추 상자가 변하지 않는다.
    const names = TIER_NAMES
      .map((tier) => copy[tier])
      .filter((name) => typeof name === "string" && name);
    const key = names.join("\u0000");
    if (key === reserveKey) return reservePx;
    if (!label || typeof label.getBoundingClientRect !== "function") return reservePx;
    const previous = label.textContent;
    let widest = 0;
    names.forEach((name) => {
      label.textContent = name;
      const width = label.getBoundingClientRect().width;
      if (typeof width === "number" && width > widest) widest = width;
    });
    label.textContent = previous;
    if (widest > 0) {
      reserveKey = key;
      reservePx = Math.ceil(widest);
    }
    return reservePx;
  }

  function draw(label, pill, copy, activeLabel) {
    if (!pill) return;
    if (verified) {
      if (label) {
        label.removeAttribute("data-tier-verifying");
        setText(label, activeLabel);
        // #261223: on a phone the chip has a fixed box (voice-ui.css), so the
        // name gives its reserved width back to the depth word beside it.
        if (window.matchMedia?.("(max-width: 480px)").matches) label.style.minWidth = "";
      }
      pill.setAttribute("aria-label", `${copy.label}: ${activeLabel}`);
      return;
    }
    // 확인 전: 등급 이름을 쓰지 않는 중립 자리 표시. 폭 예약은 같은 그리기에서
    // 이루어져 단추 상자가 확정 시점에도 변하지 않는다.
    if (label) {
      const reserve = reserveWidth(label, copy);
      if (reserve > 0) label.style.minWidth = reserve + "px";
      label.setAttribute("data-tier-verifying", "true");
      setText(label, "");
    }
    pill.setAttribute("aria-label", copy.label);
    armDeadline();
    lastDraw = { label, pill, copy, activeLabel };
  }

  window.PadiemTierLabelGate = Object.freeze({
    isVerified,
    settle,
    draw,
  });
})();
