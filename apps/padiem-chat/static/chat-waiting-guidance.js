(() => {
  "use strict";
  // #9652: while a turn waits for its first character, the status card
  // header cycles short elapsed-time phrases from the locale catalog.
  // Guidance only writes over the preparing label it first saw (or over
  // its own last phrase). The moment the header carries any other real
  // status, guidance stops for good and that status stays untouched.
  // It never shortens, delays or cuts the answer itself.

  const WAITING_GUIDANCE_TICK_MS = 250; // tier-limit-keep: 2 중복 방지 — 같은 문구를 계속 다시 쓰는 것을 막는 표시 간격
  const WAITING_GUIDANCE_THINKING_AFTER_MS = 8000; // tier-limit-keep: 3 받는 쪽 한계 — 화면 대기 구간이 바뀌는 표시 상한
  const WAITING_GUIDANCE_LONGER_AFTER_MS = 20000; // tier-limit-keep: 3 받는 쪽 한계 — 화면 대기 구간이 바뀌는 표시 상한

  const active = new Map();
  // 화면에는 올라갔지만 아직 서버로 떠나지 않은 질문.
  const unsentTurns = new WeakSet();

  function localeText(key) {
    const text = window.__padiemLocale?.text?.(key);
    return typeof text === "string" && text && text !== key ? text : null;
  }

  function headerOf(article) {
    return article?.querySelector?.(".capability-current") ?? null;
  }

  function phraseKeyFor(state, elapsedMs) {
    if (state.retry) return "chat-waiting-retry";
    if (unsentTurns.has(state.article)) {
      return elapsedMs >= WAITING_GUIDANCE_LONGER_AFTER_MS ? "chat-waiting-unsent" : "chat-waiting-preparing";
    }
    if (elapsedMs >= WAITING_GUIDANCE_LONGER_AFTER_MS) return "chat-waiting-longer";
    if (elapsedMs >= WAITING_GUIDANCE_THINKING_AFTER_MS) return "chat-waiting-thinking";
    return "chat-waiting-preparing";
  }

  function stopState(state, restorePhrase) {
    if (active.get(state.article) !== state) return;
    active.delete(state.article);
    if (typeof clearInterval === "function") clearInterval(state.timer);
    if (restorePhrase) {
      const head = headerOf(state.article);
      if (head && (head.textContent || "").trim() === state.lastPhrase) {
        head.textContent = "";
        head.hidden = true;
      }
    }
  }

  function tick(state) {
    const article = state.article;
    if (!article.isConnected
        || article.dataset.lifecycle !== "streaming"
        || article.dataset.answerStarted === "true") {
      stopState(state, false);
      return;
    }
    const head = headerOf(article);
    if (!head || head.hidden) return;
    const current = (head.textContent || "").trim();
    if (!current) return;
    if (state.initialText === null) state.initialText = current;
    if (current !== state.initialText && current !== state.lastPhrase) {
      stopState(state, false);
      return;
    }
    const phrase = localeText(phraseKeyFor(state, Date.now() - state.startedAt));
    if (!phrase) {
      stopState(state, false);
      return;
    }
    if (phrase !== current) head.textContent = phrase;
    state.lastPhrase = phrase;
  }

  function start(article) {
    if (!article || active.has(article)) return;
    unsentTurns.add(article);
    const state = {
      article,
      startedAt: Date.now(),
      retry: false,
      initialText: null,
      lastPhrase: null,
      timer: null,
    };
    active.set(article, state);
    tick(state);
    if (active.get(article) !== state) return;
    if (typeof setInterval === "function") {
      state.timer = setInterval(() => tick(state), WAITING_GUIDANCE_TICK_MS);
    }
  }

  function noteRetry(article) {
    const state = article ? active.get(article) : null;
    if (!state) return;
    state.retry = true;
    tick(state);
  }

  function stop(article) {
    const state = article ? active.get(article) : null;
    if (state) stopState(state, true);
  }

  window.PadiemWaitingGuidance = Object.freeze({
    start, stop, noteRetry,
    noteSent: (article) => { unsentTurns.delete(article); },
    unsent: (article) => unsentTurns.has(article),
  });
})();
