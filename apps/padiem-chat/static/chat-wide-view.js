/* 전체로 보기: 대화 카드가 사이드바 오른쪽 전부를 쓰는 상태의 단추 배선.
 * 상태는 이 브라우저의 저장소에만 기억한다("1"/"0"). 저장소를 쓸 수 없는
 * 브라우저에서는 이번 방문만 적용한다. 좁은 화면(920px 이하)에서는 적용하지
 * 않는다 — 단추도 그 폭에서는 CSS가 감춘다. */
(function () {
  "use strict";
  var STORAGE_KEY = "padiem-chat-wide-view";

  function labelFor(wide) {
    var key = wide ? "chat-wide-view-exit" : "chat-wide-view";
    var text = window.__padiemLocale && window.__padiemLocale.text
      ? window.__padiemLocale.text(key)
      : null;
    if (text && text !== key) return text;
    return wide ? "원래 크기로" : "전체로 보기";
  }

  function applyWide(wide) {
    var shell = document.querySelector(".app-shell");
    if (!shell) return;
    if (window.matchMedia("(max-width: 920px)").matches) wide = false;
    shell.classList.toggle("chat-wide-view", wide);
    var toggle = document.getElementById("chatWideToggle");
    if (toggle) {
      var label = labelFor(wide);
      toggle.setAttribute("aria-pressed", String(wide));
      toggle.setAttribute("aria-label", label);
      toggle.setAttribute("title", label);
    }
  }

  function readStored() {
    try {
      return window.localStorage.getItem(STORAGE_KEY) === "1";
    } catch (_) {
      return false;
    }
  }

  function initChatWideView() {
    var shell = document.querySelector(".app-shell");
    var toggle = document.getElementById("chatWideToggle");
    if (!shell || !toggle) return;
    toggle.addEventListener("click", function () {
      var wide = !shell.classList.contains("chat-wide-view");
      applyWide(wide);
      try {
        window.localStorage.setItem(STORAGE_KEY, wide ? "1" : "0");
      } catch (_) {}
    });
    applyWide(readStored());
    window.addEventListener("padiem:localechange", function () {
      applyWide(shell.classList.contains("chat-wide-view"));
    });
    var narrow = window.matchMedia("(max-width: 920px)");
    if (narrow.addEventListener) {
      narrow.addEventListener("change", function () {
        applyWide(readStored());
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initChatWideView, { once: true });
  } else {
    initChatWideView();
  }
})();
