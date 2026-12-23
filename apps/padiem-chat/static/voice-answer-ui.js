// #4816: answer listen/stop for M3 ("문자 + 음성 재생").
// Existing browser speechSynthesis only; explicit user click starts playback.
// Reads an answer aloud once, when it ends, in the modes that speak: M3
// ("문자 + 음성 함께") and M4 ("음성 통화", #4816: only M2 skips speaking).
//
// #5559: the answer used to carry two identical playback controls, one next to
// the product name and one in the answer action row. The action row is the one
// that stays, so this module owns the M3 auto-speech only. It marks the turn
// as speaking, and the single answer action can stop it.
(function (win, doc) {
  "use strict";
  const ttsAPI = win.PadiemVoiceTTSOutput;
  const menuAPI = win.PadiemVoiceMenu;
  const messages = doc.getElementById("messageList") || doc.body;
  if (!ttsAPI || typeof ttsAPI.create !== "function") return;

  let tts = null;
  let currentArticle = null;
  let pendingSpeech = [];
  // The answers this session is waiting for, by article: the same words in two
  // answers are two answers. The value is the session token they started under.
  const awaited = new WeakMap();
  // #4816 lifecycle token. Every stop/end/account change bumps it, so a speak
  // that was scheduled for a session that already ended is dropped instead of
  // starting later.
  let speakToken = 0;
  let knownIdentity = null;
  const ko = () => /^ko/i.test(doc.documentElement.lang || "ko");
  // Spoken notes come from the locale catalogue, in the language of the answer.
  function localeText(key, lang) {
    const locale = win.__padiemLocale;
    return locale && typeof locale.text === "function" ? locale.text(key, null, lang) : "";
  }
  const NOT_ANSWER = ".reference-note, .web-grounding-notice, .pc-scope-notice, .claw-recovery-truth, .research-summary";

  function answerLanguage(text) {
    const count = function (pattern) { return (text.match(pattern) || []).length; };
    const hangul = count(/[가-힣]/g), latin = count(/[A-Za-z]/g);
    if (hangul && hangul * 3 >= latin) return "ko-KR";
    if (count(/[ぁ-ヿ]/g)) return "ja-JP";
    if (count(/[一-鿿]/g) > latin) return "zh-CN";
    if (latin) return "en-US";
    return ko() ? "ko-KR" : "en-US";
  }

  function readableText(article) {
    const content = article.querySelector(".assistant-content");
    if (!content) return "";
    const rich = content.querySelector(".rich-response");
    const parts = rich ? [rich] : Array.from(content.children).filter(function (node) {
      return node.tagName === "P" && !node.matches(NOT_ANSWER);
    });
    const copy = doc.createElement("div");
    parts.forEach(function (node) { copy.appendChild(node.cloneNode(true)); });
    const blocks = copy.querySelectorAll(".rich-code-block, .rich-table-block, pre, table");
    const isTable = Array.from(blocks, function (node) { return node.matches(".rich-table-block, table"); });
    const marks = Array.from(blocks, function (node) {
      const mark = doc.createTextNode("");
      node.replaceWith(mark);
      return mark;
    });
    const lang = answerLanguage(copy.textContent) === "ko-KR" ? "ko" : "en";
    marks.forEach(function (mark, i) {
      mark.data = "\n" + localeText(isTable[i] ? "voice-read-table" : "voice-read-code", lang) + "\n";
    });
    copy.querySelectorAll("p, li, blockquote, h1, h2, h3, h4, h5, h6").forEach(function (node) {
      node.append("\n");
    });
    return copy.textContent
      .replace(/(?:https?:\/\/|www\.)[^\s)\]]+/gi, "")
      .replace(/\[\d+(?:\s*,\s*\d+)*\]/g, "")
      .replace(/[*#`|]+/g, "")
      .replace(/\p{Extended_Pictographic}\uFE0F?/gu, "")
      .split("\n").map(function (line) { return line.replace(/\s+/g, " ").trim(); })
      .filter(Boolean)
      // A heading or list item without a full stop still gets a pause.
      .reduce(function (all, line) {
        if (!all) return line;
        return all + (/[.!?…:;,。！？]$/.test(all) ? " " : ". ") + line;
      }, "");
  }

  function resetButton() {
    // The single answer action at the bottom of the answer owns the playback
    // control, so there is no second button to relabel here.
    if (currentArticle) currentArticle.dataset.ttsSpeaking = "false";
    currentArticle = null;
    pendingSpeech = [];
  }

  function speakText(text, article) {
    const parts = [];
    let left = String(text || "").trim();
    while (left) {
      if (left.length <= 1100) { parts.push(left); break; }
      let cut = left.lastIndexOf(" ", 1100);
      if (cut < 550) cut = 1100;
      parts.push(left.slice(0, cut).trim());
      left = left.slice(cut).trim();
    }
    if (!parts.length) return false;
    const previous = tts;
    tts = createPlayer(answerLanguage(parts[0]));
    previous.stopOutput();
    tts.start();
    pendingSpeech = parts.slice(1);
    if (article) {
      currentArticle = article;
      article.dataset.ttsSpeaking = "true";
    }
    return tts.speakText(parts[0]) !== false;
  }

  function autoSpeakAllowed() {
    return !!(menuAPI && typeof menuAPI.isAnswerSpeechActive === "function" && menuAPI.isAnswerSpeechActive());
  }

  function stopPlayback() {
    speakToken += 1;
    tts.stopOutput();
    resetButton();
  }

  // The turn that is about to answer is the only one read. A stored answer is
  // drawn with its own status label, so opening an old conversation never
  // counts, and an answer that began before the mode was chosen is not here.
  function awaitAnswer(article) {
    const label = article.querySelector("[data-runtime-label]");
    if (awaited.has(article) || !autoSpeakAllowed() || (label && label.dataset.runtimeState === "status")) return;
    if (currentArticle) stopPlayback();
    awaited.set(article, speakToken);
    // Browsers fill the voice list only after it is first asked for.
    if (typeof tts.availableVoices === "function") tts.availableVoices();
  }

  function handleAnswer(article) {
    const token = awaited.get(article);
    if (token === undefined) return;
    setTimeout(function () {
      // Fire-time authority: the session may have ended (call end, mute,
      // cancel, mode switch, account change) since the turn began, and a PC
      // task can go back to working right after its receipt. Re-check the
      // token, the live mode and the answer's own state before speaking.
      if (token !== speakToken || !autoSpeakAllowed()) return;
      if (!article.isConnected || article.dataset.lifecycle !== "completed" || !awaited.delete(article)) return;
      speakText(readableText(article), article);
    }, 0);
  }

  // The answer's own lifecycle signal: it starts streaming, then completes.
  // Stopped, failed and timed-out answers end in other states and stay silent.
  messages.addEventListener("padiem:message-lifecycle", function (event) {
    const article = event.target && event.target.closest ? event.target.closest(".assistant-message") : null;
    if (!article || !event.detail) return;
    if (event.detail.state === "streaming") awaitAnswer(article);
    else if (event.detail.state === "completed") handleAnswer(article);
    else awaited.delete(article);
  });

  if (win.MutationObserver) {
    // Leaving the conversation takes its answer off the screen and silences it.
    new win.MutationObserver(function () {
      if (currentArticle && !currentArticle.isConnected) stopPlayback();
    }).observe(messages, {childList: true});
  }

  function createPlayer(lang) {
    return ttsAPI.create({
      lang: lang,
      onEnd: function () {
        if (pendingSpeech.length) {
          if (!tts.speakText(pendingSpeech.shift())) resetButton();
        } else resetButton();
      },
      onError: function () {
        // The written answer is already on the screen; only say it was not read.
        resetButton();
        win.dispatchEvent(new win.CustomEvent("padiem:composer-hint", {
          detail: {key: "voice-speech-unavailable"}
        }));
      }
    });
  }
  tts = createPlayer(ko() ? "ko-KR" : "en-US");

  // Pressing the microphone while an answer is read, to stop or to speak, is
  // the member taking the turn back.
  const micButton = doc.getElementById("voiceMicButton");
  if (micButton) micButton.addEventListener("click", function () { if (currentArticle) stopPlayback(); });

  win.addEventListener("padiem:auth-state", function (event) {
    if (!event.detail || event.detail.authenticated !== true) stopPlayback();
  });
  // #4816 session boundaries: the voice session ended (call end, mute, mode
  // switch) or the signed-in identity changed. Late TTS belongs to a session
  // that no longer owns the answer.
  win.addEventListener("padiem:voice-end", stopPlayback);
  win.addEventListener("padiem:voice-identity", function (event) {
    const next = event && event.detail && event.detail.identityKey != null
      ? String(event.detail.identityKey) : "";
    if (knownIdentity !== null && next !== knownIdentity) stopPlayback();
    knownIdentity = next;
  });

  win.PadiemVoiceAnswer = {
    isSupported: tts.isSupported,
    speak: function (text) { return speakText(text, null); },
    stop: stopPlayback,
    getState: function () { return tts.getState(); }
  };
})(window, document);
