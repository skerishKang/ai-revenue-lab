/* Owner-only version notice and per-PC update preference. */
(() => {
  "use strict";
  const path = "/api/pc/helper-updates";
  const banner = document.getElementById("pcHelperUpdateBanner");
  const card = document.getElementById("accountSettingsSection");
  if (!banner || !card) return;
  const settings = document.createElement("section");
  settings.className = "pc-helper-update-settings settings-section";
  settings.hidden = true;
  const panel = card.closest(".settings-panel");
  const insertBefore = panel?.querySelector("#adminSettingsSection")
    || panel?.querySelector(".settings-advanced-entry");
  if (panel && insertBefore) panel.insertBefore(settings, insertBefore);
  else if (panel) panel.appendChild(settings);
  else card.append(settings);
  let epoch = 0, busy = false, rows = [], note = "";
  const authed = () => window.PadiemAuthGate?.authenticated() === true;
  function visiblePcCard() {
    if (document.visibilityState !== "visible") return false;
    const pc = document.getElementById("connectorComputerCard");
    if (!pc || !pc.isConnected || pc.hidden || pc.closest?.("[hidden]")) return false;
    const dialog = pc.closest?.("dialog");
    return !dialog || dialog.open === true;
  }
  const el = (tag, text) => {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    return node;
  };
  function language() { return document.documentElement.lang?.startsWith("en") ? "en" : "ko"; }
  const copy = {
    ko: {auto: "자동 업데이트", newVersion: "PC 연결 새 버전이 있어요", now: "지금 업데이트",
      required: "업데이트 후 사용할 수 있어요", close: "닫기", failed: "보내지 못했어요. PC 연결을 확인해 주세요.",
      waiting: "PC에 전하는 중이에요.", update: "PC가 업데이트 확인을 시작했어요. 새 버전이 있으면 잠시 뒤 바뀌어요.",
      auto_done: "자동 업데이트 설정을 바꿨어요.", working: "PC의 답을 기다리고 있어요. 잠시 뒤 다시 확인해 주세요.",
      not_run: "PC에서 실행하지 못했어요. PC 연결을 확인한 뒤 다시 눌러 주세요.",
      shared: "여러 계정이 함께 쓰는 PC라서 자동 업데이트를 바꿀 수 없어요.", install: "자동 업데이트 포함(여기에서 끌 수 있어요)", pending: "PC에 적용 중"},
    en: {auto: "Automatic updates", newVersion: "A new PC Connect version is available", now: "Update now",
      required: "Update to use PC commands", close: "Dismiss", failed: "Couldn't complete the request. Check the PC connection.",
      waiting: "Telling the PC…", update: "The PC started checking for an update. If there is one, it changes shortly.",
      auto_done: "Automatic updates changed.", working: "Waiting for the PC to answer. Check again shortly.",
      not_run: "The PC didn't run it. Check the PC connection and try again.",
      shared: "Several accounts use this PC, so automatic updates can't be changed here.", install: "Automatic updates included (can be turned off in settings)", pending: "Applying to PC"},
  };
  function render() {
    const t = copy[language()];
    banner.replaceChildren();
    settings.replaceChildren();
    banner.hidden = true;
    settings.hidden = true;
    if (!authed()) return;
    {
      settings.hidden = false;
      settings.append(el("strong", t.auto), el("p", t.install));
      for (const row of rows) {
        const line = el("label");
        const check = el("input");
        check.type = "checkbox";
        check.checked = row.auto_update === true;
        check.disabled = busy || row.online !== true || row.shared === true;
        check.addEventListener("change", () => mutate(row, {action:"auto", enabled:check.checked}));
        line.append(check, el("span", (row.label || "PC") + " · " + t.auto));
        if (row.auto_update_applied !== null && row.auto_update_applied !== undefined &&
            row.auto_update_applied !== row.auto_update) {
          line.append(el("span", t.pending));
        }
        settings.append(line);
        if (row.shared === true) settings.append(el("p", t.shared));
      }
      if (note) settings.append(el("p", note));
    }
    const eligible = rows.filter(row => row.online && (row.update_required || (!row.dismissed && row.notice)));
    for (const row of eligible) {
      const item = el("div");
      item.className = "pc-helper-update-row";
      const message = el("span", (row.label ? row.label + " · " : "") +
        (row.update_required ? t.required : t.newVersion));
      const update = el("button", t.now);
      update.type = "button"; update.className = "connector-retry"; update.disabled = busy;
      update.addEventListener("click", () => mutate(row, {action:"update"}));
      const close = el("button", t.close);
      close.type = "button"; close.className = "connector-retry"; close.disabled = busy;
      close.addEventListener("click", () => mutate(row, {action:"dismiss", version:row.latest_version}));
      item.append(message, update);
      if (!row.update_required) item.append(close);
      banner.append(item);
    }
    banner.hidden = eligible.length === 0;
    if (!banner.hidden && note) banner.append(el("p", note));
  }
  // A person opened this screen or came back to it: the server may read the PCs for the list. The timer below
  // only redraws what is stored, so a screen left open reads nobody.
  async function refresh(look) {
    const token = epoch;
    if (!authed()) { rows = []; note = ""; render(); return; }
    try {
      const response = await fetch(path, {credentials:"same-origin", headers: look === true
        ? {Accept:"application/json", "X-Padiem-Look":"1"} : {Accept:"application/json"}});
      const data = response.ok ? await response.json() : null;
      if (token !== epoch || !authed()) return;
      rows = Array.isArray(data?.devices) ? data.devices : [];
    } catch (_) { if (token !== epoch) return; rows = []; }
    render();
  }
  // Only what the PC itself answered is told as done; a queued request is not.
  function said(action, ok, answer) {
    const t = copy[language()];
    if (!ok) return {pc_update_not_run: t.not_run, pc_update_shared: t.shared}[answer?.error?.code] || t.failed;
    if (action === "dismiss") return "";
    if (answer?.state !== "applied") return t.working;
    return action === "auto" ? t.auto_done : t.update;
  }
  async function mutate(row, body) {
    if (!authed() || busy) return;
    const token = epoch;
    busy = true; note = copy[language()].waiting; render();
    try {
      const response = await fetch(path + "/" + encodeURIComponent(row.link_id), {
        method:"POST", credentials:"same-origin",
        headers:{"Content-Type":"application/json", Accept:"application/json"},
        body:JSON.stringify(body),
      });
      const answer = await response.json().catch(() => null);
      if (token === epoch && authed()) note = said(body.action, response.ok, answer);
    } catch (_) { if (token === epoch) note = copy[language()].failed; }
    finally {
      if (token === epoch) { busy = false; await refresh(); }
    }
  }
  function reset() { epoch++; busy = false; rows = []; note = ""; render(); void refresh(true); }
  // #9565 PR1: 부팅 첫 읽기는 첫 화면 뒤로. PC 연결 화면을 열면 열기 이벤트가 즉시 refresh한다.
  const deferBoot = window.PadiemBootIdle || { run: (fn) => fn() };
  for (const event of ["padiem:auth-state", "padiem:auth-changed", "padiem:account-changed"]) {
    window.addEventListener(event, () => deferBoot.run(reset));
  }
  window.addEventListener("focus", () => { void refresh(true); });
  document.addEventListener("visibilitychange", () => {
    if (visiblePcCard()) void refresh(true);
  });
  document.addEventListener("padiem:connectors-pc-open", () => {
    if (visiblePcCard()) void refresh(true);
  });
  setInterval(() => { if (visiblePcCard()) void refresh(); }, 300000);
  // #9565 PR1: 시작 시의 reset은 게스트 게이트 때문에 미로그인 상태에서 읽기를 건너뛴다.
  // 미루지 않는다(미루면 로그인 판정 뒤에 두 번 읽게 된다).
  reset();
})();
