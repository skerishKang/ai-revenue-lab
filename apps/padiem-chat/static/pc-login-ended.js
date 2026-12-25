// 웹 로그인이 끝난 것과 PC 연결이 끊긴 것을 섞지 않는다.
//
// PC 목록이나 설치 요청에 서버가 401을 주면 PC 상태는 "모른다"가 맞다. 이때 설치를
// 권하면 회원은 연결이 끊긴 줄 안다. 이 모듈은 그 상황의 말과 단추 하나([다시 로그인])를
// 갖고, 각 PC 화면은 여기의 답만 받아 쓴다. 로그인 여부를 새로 판정하지 않는다:
// 이미 받은 세션 답(PadiemAuthStatusRead)과 PC 요청의 401만 읽는다.
(() => {
  "use strict";

  const STATE_EVENT = "padiem:pc-pairing-state";
  const AGAIN_EVENT = "padiem:login-again";
  // 로그인은 다른 주소에 다녀온다. 돌아올 자리는 로그인 시작 주소의 return_to 로 넘기고
  // (서버가 정확히 이 값만 받는다), 돌아온 주소의 표시는 읽자마자 지운다. 브라우저에
  // 저장하는 것은 없다.
  const RETURN_TO = "/?pc_return=1";
  const COPY = Object.freeze({
    ko: {
      login_ended: { title: "로그인이 끝났어요", body: "다시 로그인하면 연결된 PC가 보여요.", action: "다시 로그인" },
      guest: { title: "로그인이 필요해요", body: "로그인한 뒤 PC를 연결할 수 있습니다.", action: "로그인" },
      close: "닫기",
    },
    en: {
      login_ended: { title: "Your sign-in has ended", body: "Sign in again to see your connected PCs.", action: "Sign in again" },
      guest: { title: "Sign-in needed", body: "Sign in to connect a PC.", action: "Sign in" },
      close: "Close",
    },
  });

  let signedInBefore = window.PadiemAuthSession?.lastKnownAuthenticated?.() === true;
  let returning = takeReturnMark();
  let dialog = null;

  function copy() {
    return COPY[(document.documentElement.lang || "ko").toLowerCase().startsWith("en") ? "en" : "ko"];
  }

  function takeReturnMark() {
    try {
      const params = new URLSearchParams(window.location.search);
      if (params.get("pc_return") !== "1") return false;
      params.delete("pc_return");
      const rest = params.toString();
      window.history.replaceState(window.history.state, "",
        window.location.pathname + (rest ? "?" + rest : "") + window.location.hash);
      return true;
    } catch (_) {
      return false; // 주소를 못 읽으면 돌아오는 화면만 첫 화면이 된다.
    }
  }

  function setReturn(on) {
    returning = on;
  }

  // 로그인 창이 시작 주소에 붙일 값. PC 화면이 로그인을 청했을 때만 있다.
  const returnTo = () => (returning ? RETURN_TO : "");
  // 설치 파일 요청도 목록 읽기처럼 접근 쿠키를 한 번 갱신하고 다시 묻는다.
  const send = (url, init) => (window.PadiemSharedSession?.fetchWithSessionRetry || fetch)(url, init);
  // PC 요청이 401일 때 그 화면이 쓸 문장. 로그인 상태를 모르면 화면의 원래 문장이다.
  const refusal = (fallback) => sentence(kind()) || fallback;

  // PC 요청이 로그인 때문에 답을 못 받았을 때만 묻는다. null 은 "로그인 상태를 확인하지
  // 못했다"이며, 부른 쪽은 지금처럼 확인 실패로 둔다.
  function kind() {
    if (window.PadiemAuthGate?.authenticated?.() === true) return "login_ended";
    const answer = window.PadiemAuthStatusRead?.last?.();
    const data = answer && answer.ok ? answer.data : null;
    if (!data || data.ready !== true || data.authenticated === true
      || data.session_state === "unavailable") return null;
    return signedInBefore || data.session_state === "expired" ? "login_ended" : "guest";
  }

  // 지금 PC 화면이 로그인을 기다리는가: 연결 흐름이 마지막으로 읽은 답 그대로다.
  function needed() {
    const now = window.PadiemPcConnectFlow?.current?.();
    return now?.read === "login" ? now.state : null;
  }

  function sentence(which) {
    const words = copy()[which];
    if (!words) return "";
    return which === "login_ended" ? words.title + ". " + words.body : words.body;
  }

  function actionLabel(which) {
    return (copy()[which] || copy().login_ended).action;
  }

  function again() {
    closePrompt();
    setReturn(true);
    // 로그인 창과 세션 확인은 로그인 모듈의 것이다. 화면이 아직 로그인된 줄 알면
    // #loginButton 은 로그아웃이므로 여기서 누르지 않는다.
    document.dispatchEvent(new CustomEvent(AGAIN_EVENT));
  }

  // 내 컴퓨터 화면의 [+ 이 PC 연결하기]: 설치 창보다 먼저 서버의 지금 답을 본다.
  async function offerInstall() {
    const flow = window.PadiemPcConnectFlow;
    await flow?.refresh?.();
    flow?.openModal?.(); // 로그인이 끝났으면 흐름이 설치 창 대신 이 안내를 연다.
  }

  function button(className) {
    const node = document.createElement("button");
    node.type = "button";
    node.className = className;
    node.dataset.pcLoginAgain = "true";
    node.addEventListener("click", again);
    return node;
  }

  /* -- 작성창·홈 카드에서 눌렀을 때의 안내 (설치 창 대신) -- */

  function prompt() {
    const which = needed() || "login_ended";
    if (!dialog) {
      const root = document.createElement("div");
      root.className = "pc-connect-backdrop";
      const box = document.createElement("div");
      box.className = "pc-connect-modal pc-login-prompt";
      box.setAttribute("role", "dialog");
      box.setAttribute("aria-modal", "true");
      box.setAttribute("aria-labelledby", "pcLoginPromptTitle");
      const close = document.createElement("button");
      close.type = "button";
      close.className = "pc-connect-close";
      close.textContent = "×";
      close.addEventListener("click", closePrompt);
      const title = document.createElement("h2");
      title.className = "pc-connect-modal-title";
      title.id = "pcLoginPromptTitle";
      const body = document.createElement("p");
      body.className = "pc-connect-modal-desc";
      const action = button("pc-connect-install");
      box.append(close, title, body, action);
      root.append(box);
      root.addEventListener("click", (event) => { if (event.target === root) closePrompt(); });
      document.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && !root.hidden) closePrompt();
      });
      document.body.append(root);
      dialog = { root, close, title, body, action, which, lastFocus: null };
    }
    dialog.lastFocus = document.activeElement;
    dialog.which = which;
    dialog.root.hidden = false;
    paint();
    dialog.action.focus({ preventScroll: true });
    return "login";
  }

  function closePrompt() {
    if (!dialog || dialog.root.hidden) return;
    dialog.root.hidden = true;
    dialog.lastFocus?.focus?.({ preventScroll: true });
  }

  /* -- 화면마다 단추는 하나 -- */

  function paint() {
    const which = needed();
    // PC 목록이 다시 답하면 다녀올 로그인이 없다: 남은 표시가 나중에 이 화면을 열지 않는다.
    if (returning && window.PadiemPcConnectFlow?.current?.().read === "ok") setReturn(false);
    const guide = document.getElementById("clawDeviceManagerConnect");
    if (guide && which) guide.hidden = true; // 다시 보일지는 기기 관리가 목록을 그릴 때 정한다.
    const status = document.getElementById("clawDeviceManagerStatus");
    let action = document.getElementById("clawDeviceManagerLogin");
    if (status && which && !action) {
      action = button("pc-connect-install");
      action.id = "clawDeviceManagerLogin";
      status.after(action);
    }
    if (action) {
      action.hidden = !which;
      action.textContent = actionLabel(which);
    }
    if (!dialog || dialog.root.hidden) return;
    const t = copy();
    dialog.close.setAttribute("aria-label", t.close);
    dialog.title.textContent = t[dialog.which].title;
    dialog.body.textContent = t[dialog.which].body;
    dialog.action.textContent = actionLabel(dialog.which);
  }

  function openPcScreen() {
    document.dispatchEvent(new CustomEvent("padiem:connectors-pc-open"));
  }

  window.addEventListener(STATE_EVENT, paint);
  window.addEventListener("padiem:auth-state", (event) => {
    if (event.detail?.authenticated !== true) return;
    signedInBefore = true;
    closePrompt();
    if (!returning) return;
    setReturn(false);
    // connector-pages.js 는 defer 다: 첫 인증 답이 그보다 빠르면 문서가 준비된 뒤에 연다.
    if (window.PadiemConnectorPages) openPcScreen();
    else document.addEventListener("DOMContentLoaded", openPcScreen, { once: true });
  });
  // 로그인 창을 그냥 닫으면 나중의 다른 로그인이 이 화면을 열지 않는다.
  document.getElementById("authDialog")?.addEventListener("close", () => setReturn(false));
  new MutationObserver(paint).observe(document.documentElement, {
    attributes: true, attributeFilter: ["lang"],
  });

  window.PadiemPcLogin = Object.freeze({
    kind, needed, sentence, actionLabel, again, prompt, offerInstall, button, returnTo, send, refusal,
  });
})();
