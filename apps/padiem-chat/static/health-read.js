(() => {
  "use strict";

  // #9565: /health 한 번 읽기를 여러 모듈이 나눠 쓴다. 첫 화면에서 배포 상태(product-capabilities.js),
  // 첨부 지원(locale.js), 음성 받아쓰기(voice-stt-wiring.js)가 각자 /health를 읽어 같은 요청이
  // 3~4번 나갔다. 겹쳐 불린 읽기는 네트워크 요청 하나를 공유하고, 성공 답이 오면 2초까지는
  // 같은 답을 다시 쓴다(initial pageshow가 부팅 읽기 바로 뒤에 오는 경우). 지금 서버에 물어야 하는
  // 읽기(공개 refresh, bfcache 복귀)는 fresh로 새로 물은 뒤 그 답을 다시 채운다.
  // 실패·비정상 응답은 공유 창에 남기지 않는다: 다음 읽기는 곧장 서버에 묻는다.
  const HEALTH_READ_WINDOW_MS = 2000; // tier-limit-keep: 2 중복 방지 — 같은 배포 상태 재조회를 2초까지 하나의 읽기로 나눠 쓰는 창
  let inflight = null;
  let answered = null;

  function read(options) {
    const fresh = !!(options && options.fresh);
    if (!fresh && inflight) return inflight;
    if (!fresh && answered && Date.now() - answered.at < HEALTH_READ_WINDOW_MS) {
      return Promise.resolve(answered.answer);
    }
    const request = (async () => {
      const response = await window.fetch("/health", {
        headers: { "Accept": "application/json" },
        cache: "no-store",
      });
      const data = await response.json().catch(() => null);
      return { ok: response.ok, status: response.status, data };
    })();
    inflight = request;
    request.then(
      (answer) => {
        if (inflight !== request) return;
        inflight = null;
        answered = answer.ok ? { at: Date.now(), answer } : null;
      },
      () => {
        if (inflight === request) inflight = null;
      },
    );
    return request;
  }

  window.PadiemHealthRead = Object.freeze({ read });
})();
