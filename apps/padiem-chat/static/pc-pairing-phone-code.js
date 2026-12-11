// #9758 - the phone pairing values, shown once on the issuer's own screen.
//
// The PC install lane never shows a code: the signed-in account downloads a
// file with the code and token already inside it. A phone has no file to
// download - its connector asks the person to type both values - so this
// module issues a code the same way the card always has and reveals the
// values exactly once, in this box, with the expiry beside them and a copy
// button per value. Closing the box removes the values from the page; they
// are never written to storage, never logged by this module, and never
// rendered anywhere else. The list endpoint never carried them and still
// does not.
(() => {
  "use strict";

  const COPY = Object.freeze({
    ko: {
      button: "휴대폰 연결 코드",
      title: "휴대폰에 입력할 값",
      codeLabel: "연결 코드",
      tokenLabel: "토큰",
      expiresLabel: "유효 시간",
      copy: "복사",
      copied: "복사됨",
      close: "닫기",
      failed: "코드를 만들지 못했습니다. 다시 시도해 주세요.",
      unavailable: "복사에 실패했습니다. 길게 눌러 직접 복사해 주세요.",
    },
    en: {
      button: "Phone pairing values",
      title: "Values to type on the phone",
      codeLabel: "Pairing code",
      tokenLabel: "Token",
      expiresLabel: "Expires",
      copy: "Copy",
      copied: "Copied",
      close: "Close",
      failed: "Could not issue the values. Please try again.",
      unavailable: "Copy failed. Long-press to copy manually.",
    },
  });

  function copyWords() {
    const lang = (document.documentElement.lang || "ko").toLowerCase();
    return COPY[lang.startsWith("en") ? "en" : "ko"];
  }

  function element(name, className, text) {
    const node = document.createElement(name);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function tokenOf(pairing) {
    if (pairing && typeof pairing.install_token === "string" && pairing.install_token) {
      return pairing.install_token;
    }
    try {
      return new URL(String(pairing && pairing.install_url), window.location.origin)
        .searchParams.get("padiem_install_token") || "";
    } catch (badUrl) {
      return "";
    }
  }

  function boot() {
    const section = document.getElementById("pcPairingSection");
    if (!section || section.querySelector(".pc-pairing-phone-issue")) return;
    const words = copyWords();
    const button = element("button", "pc-pairing-issue pc-pairing-phone-issue", words.button);
    button.type = "button";
    const box = element("div", "pc-pairing-phone-reveal");
    box.hidden = true;
    const status = element("p", "pc-pairing-status");
    status.setAttribute("role", "status");

    function clearBox() {
      box.textContent = "";
      box.hidden = true;
    }

    function valueRow(label, value) {
      const row = element("div", "pc-pairing-phone-row");
      const copyButton = element("button", "pc-pairing-phone-copy connector-retry", words.copy);
      copyButton.type = "button";
      copyButton.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(value);
          copyButton.textContent = words.copied;
        } catch (copyError) {
          status.textContent = words.unavailable;
        }
      });
      row.append(
        element("span", "pc-pairing-phone-label", label),
        element("code", "pc-pairing-phone-value", value),
        copyButton,
      );
      return row;
    }

    button.addEventListener("click", async () => {
      clearBox();
      status.textContent = "";
      let pairing = null;
      try {
        const response = await fetch("/api/pc/pairings", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: "{}",
        });
        const body = await response.json();
        if (response.ok && body && body.pairing) pairing = body.pairing;
      } catch (fetchError) {
        pairing = null;
      }
      const codeValue = pairing && typeof pairing.code === "string" ? pairing.code : "";
      const tokenValue = tokenOf(pairing);
      if (!codeValue || !tokenValue) {
        status.textContent = words.failed;
        return;
      }
      const closeButton = element("button", "pc-pairing-phone-close connector-retry", words.close);
      closeButton.type = "button";
      closeButton.addEventListener("click", () => {
        clearBox();
        status.textContent = "";
      });
      const expires = pairing.expires_at
        ? new Date(pairing.expires_at).toLocaleString()
        : "";
      box.append(
        element("p", "pc-pairing-phone-title", words.title),
        valueRow(words.codeLabel, codeValue),
        valueRow(words.tokenLabel, tokenValue),
        element("p", "pc-pairing-phone-expires", words.expiresLabel + ": " + expires),
        closeButton,
      );
      box.hidden = false;
    });

    section.append(button, box, status);
  }

  if (typeof window === "undefined" || typeof document === "undefined") return;
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot, { once: true });
  } else {
    boot();
  }
  // The card builds its section on its own DOMContentLoaded; if this module
  // ran first, retry briefly until the section exists.
  let tries = 0;
  const timer = window.setInterval(() => {
    tries += 1;
    boot();
    if (tries >= 20 || document.querySelector(".pc-pairing-phone-issue")) {
      window.clearInterval(timer);
    }
  }, 100);
})();
