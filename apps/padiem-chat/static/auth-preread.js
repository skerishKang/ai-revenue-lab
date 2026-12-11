(() => {
  "use strict";

  // #9565: 첫 인증 확인(/api/auth/status)을 head에서 미리 보낸다. 이 읽기는 app.js 부팅에서
  // 나가는데 app.js는 동기 스크립트 약 130개 중 거의 마지막이라, 모든 CSS와 앞선 스크립트가 끝난
  // 뒤에야 첫 API 요청이 시작됐다. 이 파일은 head 맨 앞에서 요청만 먼저 보내고 Promise를
  // PadiemAuthPreread에 맡긴다. auth-session.js의 공용 읽기(PadiemAuthStatusRead)가 그 페이지
  // 로드의 첫 비행(PadiemAuthStatusRead.readBoot)에서 한 번만 이어받아 같은 요청을 다시 보내지 않는다. 요청 모양(주소·헤더·캐시
  // 모드)과 답의 모양({ ok, status, data })은 공용 읽기가 직접 보내는 것과 같고, 쿠키·인증
  // 방식·서버 경로는 바뀌지 않는다. 이어받는 쪽이 없으면(이 스크립트가 없을 때) 공용 읽기가
  // 원래대로 읽는다.
  // 이 스크립트는 async라 실행 시점이 정해져 있지 않다. 공용 읽기가 이미 만들어졌다면(느린 망에서 늦게
  // 도착한 경우) 그 읽기가 직접 보내므로 여기서는 보내지 않는다: 같은 요청이 두 번 나가지 않는다.
  let early = null;
  try {
    if (typeof window.fetch === "function" && !window.PadiemAuthStatusRead) {
      early = (async () => {
        const response = await window.fetch("/api/auth/status", {
          headers: { "Accept": "application/json" }, cache: "no-store",
        });
        const data = await response.json().catch(() => null);
        return { ok: response.ok, status: response.status, data };
      })();
      // 아직 아무도 이어받지 않았을 때의 실패가 처리 안 된 거절로 보고되지 않게 한다. 이어받은
      // 쪽은 같은 Promise를 기다리므로 실패를 그대로 받는다.
      early.catch(() => {});
    }
  } catch (_) {
    early = null;
  }

  let taken = false;
  window.PadiemAuthPreread = Object.freeze({
    // 이 페이지 로드의 첫 읽기만 미리 보낸 요청을 받는다. 이후에는 null이다.
    take() {
      if (taken || !early) return null;
      taken = true;
      return early;
    },
  });
})();
