/* #9556 — 최근 대화 목록 스크롤 막대 두께 실측(표시 전용).
 *
 * sidebar-history-scroll-edge.css가 --history-scrollbar-w만큼 #historySection을
 * 오른쪽으로 넓혀 막대가 사이드바 여백 위에 겹쳐 보이게 한다. 이 모듈은
 * 그 두께를 실측해 변수로 넣는 일만 한다: 클래식 막대는 offsetWidth와
 * clientWidth의 차이, 오버레이 막대·막대 없음은 0이다. 서버 상태·저장·
 * 접근성 이름은 바꾸지 않는다(#9304의 sidebar-memory.js와 같은 원칙).
 */
(function () {
  "use strict";
  const section = document.getElementById("historySection");
  const list = document.getElementById("historyList");
  if (!section || !list) return;
  function measure() {
    const width = Math.max(0, list.offsetWidth - list.clientWidth);
    section.style.setProperty("--history-scrollbar-w", width + "px");
  }
  measure();
  // 목록이 실제로 펼쳐지거나(#9304 접힘), 행이 읽히거나, 폭이 바뀔 때 다시 잰다.
  if (typeof ResizeObserver === "function") {
    new ResizeObserver(measure).observe(list);
  }
  if (typeof MutationObserver === "function") {
    new MutationObserver(measure).observe(list, { childList: true });
  }
})();
