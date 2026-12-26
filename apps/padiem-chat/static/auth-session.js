(() => {
  "use strict";
  // In-memory presentation state only; never a credential or access authority.
  let session = null;
  // #7459: the only value kept between loads is "was this browser signed in a
  // moment ago". It is a boolean hint for the first paint, never identity:
  // no name, email, id or token is written here.
  const LAST_SIGNED_IN_KEY = "padiem.chat.auth.lastSignedIn";
  const text = (value, limit) => typeof value === "string" ? value.trim().slice(0, limit) : "";

  function lastKnownAuthenticated() {
    try {
      return window.localStorage.getItem(LAST_SIGNED_IN_KEY) === "1";
    } catch (_) {
      return false;
    }
  }

  function rememberSignedIn(authenticated) {
    try {
      if (authenticated) window.localStorage.setItem(LAST_SIGNED_IN_KEY, "1");
      else window.localStorage.removeItem(LAST_SIGNED_IN_KEY);
    } catch (_) {
      // Storage can be unavailable (private mode, quota, disabled). The screen
      // still works; it just loses the first-paint hint.
    }
  }

  // Before the auth status answers, reserve the layout the previous visit used
  // so a signed-in browser does not first paint a guest sign-in shape. The
  // avatar/name stay neutral (empty): only the space is claimed.
  function applyPendingHint() {
    if (typeof document === "undefined" || typeof document.querySelector !== "function") return;
    const container = document.querySelector(".sidebar-account");
    if (!container) return;
    const signedInHint = lastKnownAuthenticated();
    container.dataset.accountHint = signedInHint ? "signed_in" : "";
    if (!signedInHint) return;
    const avatar = document.getElementById("accountAvatar");
    const pendingLogin = document.getElementById("loginPending");
    if (avatar) avatar.hidden = false;
    if (pendingLogin) pendingLogin.hidden = true;
  }

  function update(status, generation) {
    const data = status && typeof status === "object" ? status : {};
    const authenticated = data.ready === true && data.authenticated === true;
    const user = authenticated && data.user && typeof data.user === "object" ? data.user : {};
    // Only a confirmed answer changes the hint. A failed/unknown read leaves
    // the previous visit's hint alone so the retry keeps the same shape.
    if (data.ready === true) rememberSignedIn(authenticated);
    const next = Object.freeze({
      authenticated,
      ownerKey: text(user.email, 160),
      storage: data.project_files_ready === true,
      displayName: text(user.name, 80),
    });
    if (session && Object.keys(next).every((key) => session[key] === next[key])) return session;
    session = next;
    window.dispatchEvent(new CustomEvent("padiem:auth-state", {
      detail: Object.freeze({ authenticated, generation }),
    }));
    return session;
  }

  applyPendingHint();

  // #9565 PR1: /api/auth/status 한 번 읽기를 여러 모듈이 나눠 쓴다. 겹쳐 불린
  // 읽기는 네트워크 요청 하나를 공유하고, 답이 오면 2초까지는 같은 답을 다시 쓴다.
  // 로그아웃·갱신 뒤처럼 지금 서버에 물어야 하는 읽기는 fresh로 강제로 새로 물은 다음
  // 그 답을 캐시에 다시 채운다(뒤따르는 모듈의 재조회를 1회로 모은다).
  const STATUS_READ_TTL_MS = 2000; // tier-limit-keep: 2 중복 방지 — 같은 세션 상태 재조회를 2초까지 하나의 읽기로 나눠 쓰는 창
  let statusInflight = null;
  let statusCache = null;
  let bootFlight = null;
  let bootSettledAt = 0;
  let bootClosed = false;
  let giveUpStatusRead = null;
  // #9565 PR1: 로그인·로그아웃·계정 전환 같은 세션 쓰기의 순간에는 캐시를 버린다.
  // 그 직후의 읽기(1초 이내라도)는 반드시 서버에 새로 물어 로그인/로그아웃 상태를
  // 정확히 반영한다. 부트urst 때의 겹친 읽기 공유는 여전히 inflight로 처리된다.
  function invalidateAuthStatus() {
    statusCache = null;
    statusInflight = null;
    bootFlight = null;
    bootSettledAt = 0;
    bootClosed = false;
  }
  async function readAuthStatus(options) {
    // #10306: last는 이미 받은 마지막 답만 돌려준다(없으면 null). 요청은 만들지 않는다.
    if (options && options.last) return statusCache ? statusCache.answer : null;
    const fresh = !!(options && options.fresh);
    if (!fresh && statusInflight) return statusInflight;
    if (!fresh && statusCache && Date.now() - statusCache.at < STATUS_READ_TTL_MS) return statusCache.answer;
    // #9565: 이 페이지 로드의 첫 읽기는 head의 auth-preread.js가 미리 보낸 요청을 이어받는다.
    const request = (window.PadiemAuthPreread && window.PadiemAuthPreread.take()) || (async () => {
      const response = await window.fetch("/api/auth/status", {
        headers: { "Accept": "application/json" }, cache: "no-store",
      });
      const data = await response.json().catch(() => null);
      return { ok: response.ok, status: response.status, data };
    })();
    statusInflight = request;
    let answer;
    try {
      answer = await Promise.race([request, new Promise((_, reject) => {
        giveUpStatusRead = () => reject(new Error("auth status read given up"));
      })]);
      // 401(만료·거절)은 답으로 돌려주되 캐시에 묶어 두지 않는다: 다음 읽기는
      // TTL 안이라도 서버에 다시 물어 만료 뒤의 상태를 정확히 반영한다.
      statusCache = answer.status === 401 ? null : { at: Date.now(), answer };
    } finally {
      if (statusInflight === request) statusInflight = null;
    }
    return answer;
  }

  // #9565 3단계: 부팅 때의 첫 인증 확인은 한 번의 논리 읽기로 모은다. 선행 요청
  // (auth-preread.js)을 잇는 첫 시도와 기존 규칙의 재시도 1회(답 없음·비정상
  // 응답·not ready)를 이 비행 안에서만 타고, 겹쳐 부른 호출자와 실패 뒤에
  // pageshow 전에 도착한 호출자는 같은 Promise를 나눠 쓴다. 두 번째 호출자가
  // 따로 재시도하며 같은 읽기를 또 보내지 않는다. pageshow는 새 페이지 진입이라
  // 비행을 닫고 다음 호출자가 새 비행을 시작한다. 성공 답은 기존 2초 캐시가
  // 겹친 재조회를 막으므로 비행을 닫아도 같은 답을 다시 묻지 않는다.
  async function runBootFlight(fresh) {
    for (let attempt = 0; attempt < 2; attempt += 1) {
      try {
        const answer = await readAuthStatus(attempt === 0 && !fresh ? undefined : { fresh: true });
        const decided = !!(answer && answer.ok && answer.data && answer.data.ready === true);
        if (decided || attempt === 1) return answer;
      } catch (error) {
        if (attempt === 1) throw error;
      }
    }
    return { ok: false, status: 0, data: null };
  }

  function readBoot(options) {
    const fresh = !!(options && options.fresh);
    if (bootFlight) {
      if (bootSettledAt === 0) return bootFlight;
      if (!fresh && !bootClosed && Date.now() - bootSettledAt < STATUS_READ_TTL_MS) return bootFlight;
    }
    bootSettledAt = 0;
    bootClosed = false;
    const flight = runBootFlight(fresh);
    bootFlight = flight;
    flight.then(
      () => {
        if (bootFlight === flight) bootSettledAt = Date.now();
      },
      () => {
        if (bootFlight === flight) bootSettledAt = Date.now();
      },
    );
    return flight;
  }

  // 질문을 보내기 전의 계정 읽기는 답이 오지 않으면 스스로 끝나지 않는다. 회원이 취소를 누르면
  // 기다림을 풀고, 답이 없던 상태 읽기를 버린다. 부팅 비행이면 기존 재시도 규칙이 새로 묻는다.
  function untilStopped(work, signal, onStop) {
    return new Promise((resolve, reject) => {
      const stop = () => {
        giveUpStatusRead?.();
        onStop?.();
        resolve(undefined);
      };
      work.then(resolve, reject).finally(() => signal.removeEventListener("abort", stop));
      if (signal.aborted) stop();
      else signal.addEventListener("abort", stop, { once: true });
    });
  }

  if (typeof window.addEventListener === "function") {
    window.addEventListener("pageshow", () => { bootClosed = true; }, { passive: true });
  }

  // #9565 PR1: 첫 화면 뒤로 미루는 부팅 읽기 도우미. 첫 그리기가 끝나기 전의 부팅
  // 읽기는 idle(최대 1.5초)까지 미루고, 그리기가 끝난 뒤의 호출은 곧장 실행한다.
  // 사용자가 그 기능을 직접 여는 경로는 이 도우미를 거치지 않으므로 즉시 부른다.
  let bootPainted = false;
  const bootQueue = [];
  function runAfterBootPaint(fn) {
    const go = () => { try { fn(); } catch (_) { /* 읽기 실패 처리는 각 모듈 몫 */ } };
    if (bootPainted) { go(); return; }
    bootQueue.push(go);
    if (bootQueue.length > 1) return; // tier-limit-keep: 2 중복 방지 — 첫 예약만 시작을 걸고 같은 창의 추가 예약은 기존 배수를 재사용
    const start = () => {
      if (bootPainted) return;
      bootPainted = true;
      const drain = () => { while (bootQueue.length) bootQueue.shift()(); };
      if (typeof window.requestIdleCallback === "function") window.requestIdleCallback(drain, { timeout: 1500 }); // tier-limit-keep: 2 중복 방지 — 미룬 부팅 읽기가 1.5초 안에는 반드시 도는 상한
      else setTimeout(drain, 350); // tier-limit-keep: 2 중복 방지 — requestIdleCallback이 없는 환경의 같은 역할 대기
    };
    if (document.readyState === "complete") start();
    else window.addEventListener("load", start, { once: true, passive: true });
  }

  window.PadiemAuthStatusRead = Object.freeze({
    read: readAuthStatus, readBoot, invalidate: invalidateAuthStatus, untilStopped,
    // 이미 받은 마지막 답을 그 자리에서 돌려준다(없으면 null). 요청은 만들지 않는다.
    last: () => (statusCache ? statusCache.answer : null),
  });
  window.PadiemBootIdle = Object.freeze({
    run: runAfterBootPaint,
    // 시험 하니스·bfcache 복귀처럼 기다리지 않고 미뤄둔 읽기를 지금 드레인해야
    // 할 때 쓴다. paint 대기를 건너뛰고 대기열을 즉시 비운다.
    flush() {
      bootPainted = true;
      while (bootQueue.length) bootQueue.shift()();
    },
  });

  window.PadiemAuthSession = Object.freeze({
    get: () => session,
    update,
    lastKnownAuthenticated,
  });
})();
