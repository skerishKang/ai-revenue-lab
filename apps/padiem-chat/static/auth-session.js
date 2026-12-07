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
  // #9565 PR1: 로그인·로그아웃·계정 전환 같은 세션 쓰기의 순간에는 캐시를 버린다.
  // 그 직후의 읽기(1초 이내라도)는 반드시 서버에 새로 물어 로그인/로그아웃 상태를
  // 정확히 반영한다. 부트urst 때의 겹친 읽기 공유는 여전히 inflight로 처리된다.
  function invalidateAuthStatus() {
    statusCache = null;
    statusInflight = null;
  }
  async function readAuthStatus(options) {
    const fresh = !!(options && options.fresh);
    if (!fresh && statusInflight) return statusInflight;
    if (!fresh && statusCache && Date.now() - statusCache.at < STATUS_READ_TTL_MS) return statusCache.answer;
    const request = (async () => {
      const response = await window.fetch("/api/auth/status", {
        headers: { "Accept": "application/json" }, cache: "no-store",
      });
      const data = await response.json().catch(() => null);
      return { ok: response.ok, status: response.status, data };
    })();
    statusInflight = request;
    let answer;
    try {
      answer = await request;
      // 401(만료·거절)은 답으로 돌려주되 캐시에 묶어 두지 않는다: 다음 읽기는
      // TTL 안이라도 서버에 다시 물어 만료 뒤의 상태를 정확히 반영한다.
      statusCache = answer.status === 401 ? null : { at: Date.now(), answer };
    } finally {
      if (statusInflight === request) statusInflight = null;
    }
    return answer;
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

  window.PadiemAuthStatusRead = Object.freeze({ read: readAuthStatus, invalidate: invalidateAuthStatus });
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
