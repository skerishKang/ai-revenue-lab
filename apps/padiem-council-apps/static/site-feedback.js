/* #9554 의원 도구 의견 위젯 — 공개 접수 창구(POST /api/site-feedback)에 보낸다.
   스스로 DOM을 만들어 붙이므로 페이지 마크업은 이 파일 로드만으로 끝난다.
   다른 사이트에 붙일 때는 아래 SITE/ENDPOINT만 바꾸면 된다(안내 문서 참조). */
(() => {
  "use strict";
  const SITE = "council";
  const ENDPOINT = "https://chat.padiem.net/api/site-feedback";
  const MAX = 2000; // tier-limit-keep: 3 receiving body bound
  if (!document.body) return;

  const style = document.createElement("style");
  style.textContent = [
    ".pf-cfb-open{position:fixed;right:16px;bottom:16px;z-index:9998;border:0;",
    "border-radius:999px;padding:12px 16px;min-height:44px;font-size:14px;cursor:pointer;",
    "background:#1d4ed8;color:#fff;box-shadow:0 4px 14px rgba(0,0,0,.25)}",
    ".pf-cfb-panel{position:fixed;right:16px;bottom:64px;z-index:9999;width:min(92vw,360px);",
    "background:#fff;color:#111;border:1px solid #d4d4d8;border-radius:12px;",
    "padding:16px;box-shadow:0 10px 30px rgba(0,0,0,.25)}",
    ".pf-cfb-panel textarea{width:100%;min-height:110px;box-sizing:border-box}",
    ".pf-cfb-panel .pf-cfb-row{display:flex;gap:8px;justify-content:space-between;",
    "align-items:center;margin-top:10px}",
    ".pf-cfb-panel button{min-height:44px}",
    ".pf-cfb-panel .pf-cfb-status{font-size:13px;color:#444}",
    ".pf-cfb-honeypot{position:absolute;left:-9999px;width:1px;height:1px;overflow:hidden}",
    ".pf-cfb-toast{box-sizing:border-box;left:16px;right:16px;width:auto;max-width:360px;",
    "margin-left:auto;bottom:96px;z-index:10000}",
    ".pf-cfb-toast .pf-cfb-toast-message{margin:0 0 4px;font-size:14px;line-height:1.5}",
    ".pf-cfb-toast .pf-cfb-toast-receipt{margin:0;font-size:13px;line-height:1.5;overflow-wrap:anywhere}",
    ".pf-cfb-toast .pf-cfb-row{justify-content:flex-end}",
  ].join("");
  document.body.appendChild(style);

  const openButton = document.createElement("button");
  openButton.type = "button";
  openButton.className = "pf-cfb-open";
  openButton.textContent = "의견 보내기";
  openButton.setAttribute("aria-label", "의원 도구에 의견 보내기");

  const panel = document.createElement("form");
  panel.className = "pf-cfb-panel";
  panel.hidden = true;
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-label", "의견 보내기");
  panel.noValidate = true;

  const label = document.createElement("label");
  label.textContent = "의견을 적어 주세요";
  const body = document.createElement("textarea");
  body.name = "body";
  body.maxLength = MAX;
  body.placeholder = "불편한 점이나 바라는 점을 적어 주세요";
  label.appendChild(body);

  const trapWrap = document.createElement("div");
  trapWrap.className = "pf-cfb-honeypot";
  trapWrap.setAttribute("aria-hidden", "true");
  const trap = document.createElement("input");
  trap.type = "text";
  trap.name = "website";
  trap.tabIndex = -1;
  trap.setAttribute("autocomplete", "off");
  trapWrap.appendChild(trap);

  const row = document.createElement("div");
  row.className = "pf-cfb-row";
  const status = document.createElement("span");
  status.className = "pf-cfb-status";
  status.setAttribute("role", "status");
  const count = document.createElement("span");
  count.className = "pf-cfb-status";
  const send = document.createElement("button");
  send.type = "submit";
  send.textContent = "보내기";
  const close = document.createElement("button");
  close.type = "button";
  close.textContent = "닫기";
  row.appendChild(status);
  row.appendChild(count);
  row.appendChild(close);
  row.appendChild(send);

  panel.appendChild(label);
  panel.appendChild(trapWrap);
  panel.appendChild(row);

  // #9554: the sent notice used to live only inside the panel that closes on
  // 201, so the confirmation and receipt vanished with it. Keep a dismissible
  // live-region toast on screen for a few seconds above the reopen button.
  const TOAST_MS = 6000; // tier-limit-keep: 3 받는 쪽 한계 — 의견 보낸 뒤 확인 문구를 보여 주는 표시 시간
  const isEnglish = () => /^en\b/i.test((document.documentElement && document.documentElement.lang) || "");
  const localeText = (key, variables) => {
    try {
      let value = "";
      if (key === "site-feedback-sent") value = globalThis.__padiemLocale?.text?.("site-feedback-sent");
      else if (key === "site-feedback-receipt") value = globalThis.__padiemLocale?.text?.("site-feedback-receipt", variables);
      else if (key === "site-feedback-dismiss") value = globalThis.__padiemLocale?.text?.("site-feedback-dismiss");
      return typeof value === "string" && value && value !== key ? value : "";
    } catch (_) {
      return "";
    }
  };
  const sentText = () => localeText("site-feedback-sent")
    || (isEnglish() ? "Your feedback has been sent. Thank you." : "의견을 보냈습니다. 감사합니다.");
  const receiptText = (id) => {
    const template = localeText("site-feedback-receipt", { id })
      || (isEnglish() ? "Reference: {id}" : "접수 번호: {id}");
    return template.replace("{id}", id);
  };
  const dismissText = () => localeText("site-feedback-dismiss")
    || (isEnglish() ? "Close" : "닫기");

  const toast = document.createElement("div");
  toast.className = "pf-cfb-panel pf-cfb-toast";
  toast.hidden = true;
  const toastLive = document.createElement("div");
  toastLive.setAttribute("role", "status");
  toastLive.setAttribute("aria-live", "polite");
  toastLive.setAttribute("aria-atomic", "true");
  const toastMessage = document.createElement("p");
  toastMessage.className = "pf-cfb-toast-message";
  const toastReceipt = document.createElement("p");
  toastReceipt.className = "pf-cfb-toast-receipt";
  toastLive.appendChild(toastMessage);
  toastLive.appendChild(toastReceipt);
  const toastRow = document.createElement("div");
  toastRow.className = "pf-cfb-row";
  const toastClose = document.createElement("button");
  toastClose.type = "button";
  toastClose.className = "pf-cfb-toast-close";
  toastRow.appendChild(toastClose);
  toast.appendChild(toastLive);
  toast.appendChild(toastRow);
  document.body.appendChild(openButton);
  document.body.appendChild(panel);
  document.body.appendChild(toast);

  let renderedAt = 0;
  let toastTimer = 0;
  const hideToast = () => {
    if (toastTimer) { clearTimeout(toastTimer); toastTimer = 0; }
    toast.hidden = true;
  };
  const showToast = (receipt) => {
    hideToast();
    toastClose.textContent = dismissText();
    toast.hidden = false;
    toastMessage.textContent = sentText();
    toastReceipt.textContent = receipt ? receiptText(receipt) : "";
    toastReceipt.hidden = !receipt;
    toastTimer = setTimeout(hideToast, TOAST_MS);
    if (toastTimer && typeof toastTimer.unref === "function") toastTimer.unref();
  };
  toastClose.addEventListener("click", hideToast);

  const updateCount = () => {
    count.textContent = Array.from(body.value).length + " / " + MAX;
  };
  const setStatus = (text) => { status.textContent = text || ""; };
  const openPanel = () => {
    hideToast();
    panel.hidden = false;
    openButton.hidden = true;
    renderedAt = Date.now();
    setStatus("");
    updateCount();
    body.focus();
  };
  const closePanel = () => {
    panel.hidden = true;
    openButton.hidden = false;
  };

  openButton.addEventListener("click", openPanel);
  close.addEventListener("click", closePanel);
  body.addEventListener("input", updateCount);
  panel.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = body.value.trim();
    if (!text) { setStatus("내용을 적어 주세요."); body.focus(); return; }
    if (Array.from(text).length > MAX) {
      setStatus(MAX + "자까지 적을 수 있습니다.");
      return;
    }
    if (trap.value) { setStatus("보내지 못했습니다. 잠시 후 다시 시도해 주세요."); return; }
    const screen = {
      url: location.origin + location.pathname,
      width: Math.round(window.innerWidth),
      height: Math.round(window.innerHeight),
    };
    send.disabled = true;
    setStatus("보내는 중입니다.");
    try {
      const response = await fetch(ENDPOINT, {
        method: "POST",
        mode: "cors",
        credentials: "omit",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          site: SITE,
          body: text,
          screen,
          rendered_at: renderedAt || Date.now() - 2000,
          honeypot: trap.value,
        }),
      });
      const data = await response.json().catch(() => null);
      if (response.status === 201 && data && data.ok === true) {
        const receipt = data.feedback && typeof data.feedback.id === "string" ? data.feedback.id : "";
        body.value = "";
        updateCount();
        setStatus("");
        closePanel();
        showToast(receipt);
      } else if (response.status === 429) {
        setStatus("오늘은 더 이상 보낼 수 없습니다. 내일 다시 시도해 주세요.");
      } else {
        setStatus("보내지 못했습니다. 잠시 후 다시 시도해 주세요.");
      }
    } catch (_) {
      setStatus("보내지 못했습니다. 잠시 후 다시 시도해 주세요.");
    } finally {
      send.disabled = false;
    }
  });
  updateCount();
})();
