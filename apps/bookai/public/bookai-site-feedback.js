(() => {
  "use strict";
  const openButton = document.getElementById("bookaiFeedbackOpen");
  const dialog = document.getElementById("bookaiFeedbackDialog");
  const form = document.getElementById("bookaiFeedbackForm");
  if (!openButton || !dialog || !form) return;
  const body = document.getElementById("bookaiFeedbackBody");
  const screenToggle = document.getElementById("bookaiFeedbackScreen");
  const trap = document.getElementById("bookaiFeedbackTrap");
  const status = document.getElementById("bookaiFeedbackStatus");
  const done = document.getElementById("bookaiFeedbackDone");
  const again = document.getElementById("bookaiFeedbackAgain");
  const closeDone = document.getElementById("bookaiFeedbackCloseDone");
  const closeX = document.getElementById("bookaiFeedbackClose");
  const send = form.querySelector(".bookai-feedback-send");
  const ENDPOINT = "https://chat.padiem.net/api/site-feedback";
  const SITE = "bookai";
  const MAX = 2000;
  let renderedAt = 0;
  let hadError = false;
  let returnFocus = null;

  /* #8804: 오류는 오류 색·아이콘으로 눈에 띄게, 평문은 그대로 둔다. */
  const setStatus = (text, { error = false } = {}) => {
    if (!status) return;
    status.textContent = text ? (error ? "⚠ " + text : text) : "";
    status.classList.toggle("error", Boolean(text && error));
  };
  const closeDialog = () => {
    if (typeof dialog.close === "function") { if (dialog.open) dialog.close(); }
    dialog.hidden = true;
    if (done) done.hidden = true;
    form.hidden = false;
    setStatus("");
    const fallback = document.getElementById('smalOverflowBtn') || document.getElementById('libOverflow');
    const target = returnFocus?.isConnected && returnFocus.getClientRects().length ? returnFocus : fallback;
    if (target?.isConnected) target.focus();
  };
  const showForm = () => {
    const active = document.activeElement;
    returnFocus = active && active !== document.body && active !== openButton ? active : document.getElementById('smalOverflowBtn');
    dialog.hidden = false;
    if (typeof dialog.showModal === "function" && !dialog.open) dialog.showModal();
    if (done) done.hidden = true;
    form.hidden = false;
    renderedAt = Date.now();
    setStatus("");
    if (send) send.textContent = hadError ? "다시 보내기" : "보내기";
    if (body) body.focus();
  };
  openButton.addEventListener("click", showForm);
  if (closeX) closeX.addEventListener("click", closeDialog);
  if (closeDone) closeDone.addEventListener("click", closeDialog);
  /* Escape is a cancel event on native dialogs; run the same cleanup as ×. */
  dialog.addEventListener('cancel', event => { event.preventDefault(); closeDialog(); });
  /* #8804: 바깥(뒷배경)을 누르면 닫는다. */
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) closeDialog();
  });
  /* #8804: 글이 비어 있으면 보내기 단추를 비활성으로 둔다. */
  const syncSendEnabled = () => {
    if (!send || !body) return;
    const empty = !body.value.trim();
    send.disabled = empty || send.dataset.sending === "1";
  };
  if (body) body.addEventListener("input", syncSendEnabled);

  // 오늘 화면도 서재·읽기와 같은 ⋯ 메뉴를 사용한다.
  const todayActions=document.querySelector("#today .today-top-actions");
  if(todayActions){
    const wrap=document.createElement("div");
    wrap.className="bookai-today-overflow";
    const toggle=document.createElement("button");
    toggle.type="button";toggle.id="bookaiTodayOverflow";
    toggle.textContent="⋯";toggle.setAttribute("aria-label","오늘 화면 더보기");
    toggle.setAttribute("aria-expanded","false");toggle.setAttribute("aria-haspopup","true");
    const menu=document.createElement("div");
    menu.id="bookaiTodayOverflowMenu";menu.className="bookai-today-overflow-menu";
    const themeItem=document.createElement("button");
    themeItem.type="button";themeItem.textContent="읽기 화면 테마";
    themeItem.className="bookai-feedback-menu-item sm-library-theme-item";
    themeItem.setAttribute("aria-haspopup","true");
    themeItem.addEventListener("click",(event)=>{
      event.stopPropagation();
      const api=window.__smReaderSettingsV1;
      if(api&&typeof api.openThemePicker==="function")api.openThemePicker(themeItem);
    });
    const item=document.createElement("button");
    item.type="button";item.textContent="의견 보내기";
    item.className="bookai-feedback-menu-item";
    menu.append(themeItem,item);
    const close=()=>{wrap.classList.remove("open");toggle.setAttribute("aria-expanded","false");};
    toggle.addEventListener("click",(event)=>{
      event.stopPropagation();
      const isOpen=wrap.classList.toggle("open");
      toggle.setAttribute("aria-expanded",String(isOpen));
      if(isOpen)item.focus();
    });
    item.addEventListener("click",()=>{close();showForm();});
    document.addEventListener("click",(event)=>{if(!wrap.contains(event.target))close();});
    document.addEventListener("keydown",(event)=>{if(event.key==="Escape"&&wrap.classList.contains("open")){close();toggle.focus();}});
    wrap.append(toggle,menu);todayActions.append(wrap);
  }
  if (again) again.addEventListener("click", () => { hadError = false; showForm(); });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = body ? body.value.trim() : "";
    if (!text) { setStatus("내용을 적어 주세요.", { error: true }); if (body) body.focus(); return; }
    if (Array.from(text).length > MAX) { setStatus(`${MAX}자까지 적을 수 있습니다.`, { error: true }); return; }
    if (trap && trap.value) { setStatus("보내지 못했습니다. 잠시 후 다시 시도해 주세요.", { error: true }); return; }
    const value = {
      site: SITE,
      body: text,
      rendered_at: renderedAt || Date.now() - 2000,
      honeypot: trap ? trap.value : ""
    };
    if (screenToggle && screenToggle.checked) {
      value.screen = {
        url: location.origin + location.pathname,
        width: Math.round(window.innerWidth),
        height: Math.round(window.innerHeight)
      };
    }
    if (send) { send.disabled = true; send.dataset.sending = "1"; send.textContent = "보내는 중…"; }
    setStatus("");
    try {
      const response = await fetch(ENDPOINT, {
        method: "POST",
        mode: "cors",
        credentials: "omit",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(value)
      });
      if (response.status === 201) {
        form.reset();
        setStatus("");
        hadError = false;
        form.hidden = true;
        if (send) { send.dataset.sending = "0"; send.textContent = "보내기"; }
        if (done) {
          done.hidden = false;
          if (closeDone) closeDone.focus(); else if (again) again.focus();
        }
      } else if (response.status === 429) {
        hadError = true;
        setStatus("오늘은 더 이상 보낼 수 없습니다. 내일 다시 시도해 주세요.", { error: true });
      } else if (response.status === 413) {
        hadError = true;
        setStatus(`${MAX}자까지 적을 수 있습니다.`, { error: true });
      } else {
        hadError = true;
        setStatus("보내지 못했습니다. 잠시 후 다시 시도해 주세요.", { error: true });
      }
    } catch (_) {
      hadError = true;
      setStatus("보내지 못했습니다. 잠시 후 다시 시도해 주세요.", { error: true });
    } finally {
      if (send) { send.disabled = !text; send.dataset.sending = "0"; send.textContent = hadError ? "다시 보내기" : "보내기"; }
      syncSendEnabled();
    }
  });
  dialog.hidden = true;
  form.hidden = false;
  if (done) done.hidden = true;
  syncSendEnabled();
})();
