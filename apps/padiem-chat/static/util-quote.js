/*
 * #7460 / #7173 PR4 · 견적서 초안 inside the Util app (#util/quote).
 *
 * File boundary: this screen and its sheet (util-quote.css) live in the Util
 * app; field definitions come from window.PadiemUtilManifest (util-manifest.js);
 * app.js gains nothing (R5 #7216).
 *
 * Layout (#7460): PC (>= 921px) places Left Input (.util-pane-input) and Right
 * Result (.util-pane-result) side by side; Phone (<= 920px) stacks them.
 */
(() => {
  "use strict";

  const T = Object.freeze({
    ko: Object.freeze({
      loginRequired: "로그인 후 이용할 수 있습니다.",
      loginUnknown: "로그인 상태를 확인하는 중입니다.",
      login: "로그인",
      required: "받은 원문을 입력해 주세요.",
      previewing: "초안을 만드는 중…",
      result: "초안 미리보기",
      emptyResult: "왼쪽에 받은 원문을 넣고 초안 만들기를 누르면 견적서·발주서·답장 초안이 표시됩니다.",
      copy: "복사",
      copied: "복사됨",
      copyFailed: "복사하지 못했습니다.",
      download: "내려받기",
      workStart: "작업 시작",
      working: "실제 작업을 시작하는 중…",
      workingElapsed: "{seconds}초 경과",
      longWait: "PC에서 작업 중입니다. 오래 걸리면 실행 이력에서 결과를 확인할 수 있습니다.",
      approvalText: "승인이 필요합니다. 승인하면 실제 작업이 이어집니다.",
      approve: "승인",
      deny: "거부",
      approvalProcessing: "승인을 처리하는 중…",
      approvalFailed: "승인 처리에 실패했습니다. 다시 시도해 주세요.",
      workDoc: "작업 문서 내려받기",
      workFailed: "실제 작업을 시작하지 못했습니다. 잠시 후 다시 시도해 주세요.",
      executeForbidden: "이 계정은 PC 작업을 실행할 권한이 아직 없습니다. 실행 이력이나 PC 연결 상태를 확인해 주세요.",
      regenerate: "다시 만들기",
      refineChat: "대화로 다듬기",
      requestLabel: "받은 원문",
      requestPlaceholder: "받은 메시지를 그대로 붙여넣어 주세요. 견적서·발주서·답장 초안을 만듭니다.",
      channelLabel: "채널",
      actionLabel: "작업",
      senderLabel: "보낸 사람 또는 거래처 (선택)",
      senderPlaceholder: "예: A상사 담당자",
      generate: "초안 만들기",
      authNeeded: "로그인이 필요합니다. 다시 로그인한 뒤 시도해 주세요.",
      rateLimited: "너무 자주 보냈어요. 잠시 후 다시 시도해 주세요.",
      tooLong: "내용이 너무 깁니다. 12,000자 이내로 줄여 주세요.",
      generic: "초안을 만들지 못했습니다. 잠시 후 다시 시도해 주세요.",
      invalid: "미리보기 답을 확인하지 못했습니다. 다시 시도해 주세요.",
    }),
    en: Object.freeze({
      loginRequired: "Sign in to use this tool.",
      loginUnknown: "Checking your sign-in state.",
      login: "Sign in",
      required: "Enter the request text.",
      previewing: "Drafting…",
      result: "Draft preview",
      emptyResult: "Paste the received request on the left and build the draft to preview it here.",
      copy: "Copy",
      copied: "Copied",
      copyFailed: "Couldn’t copy.",
      download: "Download",
      workStart: "Start work",
      working: "Starting the work…",
      workingElapsed: "{seconds}s elapsed",
      longWait: "The work is running on your PC. If it takes a while, you can check the result in run history.",
      approvalText: "Approval is needed. Approving continues the work.",
      approve: "Approve",
      deny: "Deny",
      approvalProcessing: "Processing your decision…",
      approvalFailed: "Couldn’t process the decision. Try again.",
      workDoc: "Download work document",
      workFailed: "Couldn’t start the work. Try again shortly.",
      executeForbidden: "This account does not have permission to run a PC task yet. Please check your run history or PC connection status.",
      regenerate: "Draft again",
      refineChat: "Refine in chat",
      requestLabel: "Request",
      requestPlaceholder: "Paste the request or message as received. This drafts a quotation, purchase order or reply.",
      channelLabel: "Channel",
      actionLabel: "Action",
      senderLabel: "Sender or company (optional)",
      senderPlaceholder: "e.g. the contact at Company A",
      generate: "Draft it",
      authNeeded: "Sign in first, then try again.",
      rateLimited: "Too many requests for a moment. Try again shortly.",
      tooLong: "The request is too long. Keep it within 12,000 characters.",
      generic: "Couldn’t build the draft. Try again shortly.",
      invalid: "The preview response could not be verified. Try again.",
    }),
  });

  const CHANNELS = Object.freeze([
    ["other", "기타", "Other"],
    ["kakao", "카카오톡", "KakaoTalk"],
    ["sms", "문자", "SMS"],
    ["email", "이메일", "Email"],
    ["telegram", "텔레그램", "Telegram"],
    ["discord", "디스코드", "Discord"],
  ]);

  const ACTIONS = Object.freeze([
    ["quote", "견적서 초안", "Quote draft"],
    ["order", "발주서 초안", "Purchase order draft"],
    ["reply", "답장 초안", "Reply draft"],
    ["summary", "받은 항목 정리", "Summarize the request"],
    ["extract_candidates", "후보 추출", "Extract candidates"],
  ]);

  const MAX_REQUEST_CHARS = 12000; // tier-limit-keep: 3 P01 executable task receiving contract
  const MAX_SENDER_CHARS = 120; // tier-limit-keep: 5 회원 발신자 힌트 기본값
  // #9663 follow-up: screen-only elapsed readout while work runs (no polling).
  const WORK_WAIT_TICK_MS = 1000; // tier-limit-keep: 2 중복 방지 — 경과 문구를 다시 쓰는 표시 간격
  const WORK_LONG_WAIT_SECONDS = 20; // tier-limit-keep: 3 받는 쪽 한계 — 화면 대기 구간이 바뀌는 표시 상한
  let activeWorkWaitStop = null;
  function stopActiveWorkWait() {
    if (typeof activeWorkWaitStop === "function") activeWorkWaitStop();
  }

  const QUOTE_CHAT_COPY = Object.freeze({
    ko: Object.freeze({
      refinePlaceholder: "추가할 품목·수량이나 조건을 적어 주세요 (예: A4 용지 5박스 추가)",
      allReadyIdle: "받은 원문이 준비되었습니다. 바로 초안을 만들거나 품목·조건을 덧붙여 주세요.",
      allReadyWithDraft: "현재 견적 초안과 입력값을 유지하고 있습니다. 품목·수량·조건을 덧붙이면 같은 계산 경로로 다시 만듭니다.",
      generatingTurn: "모은 항목으로 견적 초안을 계산하고 있습니다…",
      generatedTurn: "오른쪽에 계산된 초안을 표시했습니다. 항목을 덧붙이거나 '폼으로 열기'로 칸을 수정할 수 있습니다.",
    }),
    en: Object.freeze({
      refinePlaceholder: "Add items, quantities or terms (e.g. add 5 boxes of A4 paper)",
      allReadyIdle: "Request text is ready. Generate now or add items and terms below.",
      allReadyWithDraft: "Keeping your draft and inputs. Add items or terms to rebuild via the same calculation path.",
      generatingTurn: "Building the quote draft from the collected items…",
      generatedTurn: "Your calculated draft is in the result pane. Reply to add items, or choose 'Open in form'.",
    }),
  });

  function lang() {
    return document.documentElement && document.documentElement.lang === "en" ? "en" : "ko";
  }

  function t(key) {
    const table = T[lang()] || T.ko;
    return table[key] !== undefined ? table[key] : T.ko[key];
  }

  function manifestField(key) {
    const reg = window.PadiemUtilManifest;
    const tool = reg && typeof reg.getTool === "function" ? reg.getTool("quote") : null;
    if (!tool || !Array.isArray(tool.fields)) return null;
    return tool.fields.find((f) => f.key === key) || null;
  }

  function optionEntries(fieldKey, fallbackEntries) {
    const spec = manifestField(fieldKey);
    if (spec && Array.isArray(spec.options) && spec.options.length) {
      return spec.options.map((opt) => [opt.value, opt.label.ko, opt.label.en]);
    }
    return fallbackEntries;
  }

  function optionLabel(entry) {
    return entry[lang() === "en" ? 2 : 1];
  }

  function element(tagName, className, text) {
    const node = document.createElement(tagName);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function markdownModule() {
    const markdown = window.PadiemUtilMarkdown;
    return markdown && typeof markdown.render === "function" ? markdown : null;
  }

  function renderAnswer(host, value) {
    host.setAttribute("data-empty", "false");
    const markdown = markdownModule();
    if (markdown) {
      markdown.render(host, value);
      return;
    }
    host.textContent = value;
  }

  function paintEmptyResult(host) {
    host.setAttribute("data-empty", "true");
    host.replaceChildren(element("p", "util-result-empty", t("emptyResult")));
  }

  function plainAnswer(value) {
    const markdown = window.PadiemUtilMarkdown;
    return markdown && typeof markdown.plain === "function"
      ? markdown.plain(value)
      : String(value == null ? "" : value);
  }

  function authSession() {
    try {
      if (window.PadiemAuthSession && typeof window.PadiemAuthSession.get === "function") {
        const session = window.PadiemAuthSession.get();
        return session && typeof session === "object" ? session : null;
      }
    } catch (_) { /* an unreadable session is treated as unknown */ }
    return null;
  }

  function loginGate(known) {
    const gate = element("div", "util-gate");
    gate.appendChild(element("p", "util-gate-text", known ? t("loginRequired") : t("loginUnknown")));
    const login = element("button", "util-gate-login", t("login"));
    login.type = "button";
    login.addEventListener("click", () => {
      const button = document.getElementById("loginButton");
      if (button && typeof button.click === "function") button.click();
    });
    gate.appendChild(login);
    return gate;
  }

  function labelledField(labelText, control) {
    const label = element("label", "util-field");
    label.appendChild(element("span", "util-field-label", labelText));
    label.setAttribute("for", control.id);
    label.appendChild(control);
    return label;
  }

  function buildSelect(name, labelText, entries, selected) {
    const select = element("select", "util-input");
    select.name = name;
    select.id = "utilQuoteField-" + name;
    entries.forEach((entry) => {
      const option = element("option", null, optionLabel(entry));
      option.value = entry[0];
      option.selected = entry[0] === selected;
      select.appendChild(option);
    });
    return labelledField(labelText, select);
  }

  function errorMessage(err) {
    const status = err && err.status;
    // #9663 stage 4 follow-up: a signed-in caller the server refuses for the
    // Claw execute lane (403 canonical_b54_session_unavailable) is not a
    // sign-in problem; show the permission sentence instead of 로그인 안내.
    if (err && err.code === "canonical_b54_session_unavailable") return t("executeForbidden");
    if (status === 401 || status === 403) return t("authNeeded");
    if (status === 429) return t("rateLimited");
    const code = err && err.code;
    if (code === "content_too_long" || code === "request_too_large" || code === "sender_hint_too_long") {
      return t("tooLong");
    }
    if (code === "invalid_content") return t("required");
    if (code === "invalid_preview") return t("invalid");
    if (code === "invalid_work") return t("workFailed");
    return t("generic");
  }

  async function requestPreview(values) {
    const response = await window.fetch("/api/util/quote/preview", {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify({
        content: values.content,
        channel: values.channel,
        action: values.action,
        sender_hint: values.sender_hint || null,
      }),
    });
    if (!response.ok) {
      const error = new Error("preview failed");
      error.status = response.status;
      try {
        const body = await response.json();
        error.code = body && body.error && typeof body.error.code === "string" ? body.error.code : "";
      } catch (_) { /* a non-JSON refusal keeps the status sentence */ }
      throw error;
    }
    const data = await response.json().catch(() => null);
    if (!data || data.ok !== true || !data.preview || typeof data.preview.result_text !== "string") {
      const error = new Error("invalid preview");
      error.code = "invalid_preview";
      throw error;
    }
    return data.preview;
  }

  function buildScreen(initialMode) {
    const chatApi = window.PadiemUtilChatMode;
    const hasChatMode = Boolean(
      chatApi
      && typeof chatApi.create === "function"
      && typeof chatApi.buildModeSwitch === "function"
    );
    const wrap = element("div", "util-tool-form util-tool-workbench util-quote-form");
    wrap.setAttribute("data-util-form", "quote");

    const inputPane = element("div", "util-pane-input");
    inputPane.setAttribute("data-util-pane", "input");

    const form = element("form", "util-form");
    form.id = "utilToolForm-quote";
    form.noValidate = true;

    const content = element("textarea", "util-input util-quote-request");
    content.name = "content";
    content.id = "utilQuoteField-content";
    content.rows = 6;
    content.required = true;
    content.setAttribute("aria-invalid", "false");
    content.addEventListener("input", () => {
      if (String(content.value || "").trim()) content.setAttribute("aria-invalid", "false");
    });
    content.maxLength = MAX_REQUEST_CHARS;
    content.placeholder = t("requestPlaceholder");
    form.appendChild(labelledField(t("requestLabel"), content));

    const row = element("div", "util-field-row");
    row.appendChild(buildSelect("channel", t("channelLabel"), optionEntries("channel", CHANNELS), "other"));
    row.appendChild(buildSelect("action", t("actionLabel"), optionEntries("action", ACTIONS), "quote"));
    form.appendChild(row);

    const sender = element("input", "util-input");
    sender.type = "text";
    sender.name = "sender_hint";
    sender.id = "utilQuoteField-sender_hint";
    sender.maxLength = MAX_SENDER_CHARS; // tier-limit-keep: 5 회원 기본 제한 (등급 검증 전)
    let senderCap = MAX_SENDER_CHARS;
    async function refreshSenderCap() {
      try {
        const response = await window.fetch("/api/util/quote/preview", {
          method: "POST", credentials: "include",
          headers: { "Content-Type": "application/json", "X-Padiem-Util-Limits": "quote" },
          body: "{}",
        });
        if (!response.ok) return;
        const payload = await response.json();
        if (payload && payload.sender_hint_chars === null) {
          senderCap = null;
          sender.maxLength = -1;
        }
      } catch (_) { /* Unknown authority keeps member limits. */ }
    }
    sender.addEventListener("focus", () => { void refreshSenderCap(); }, { once: true });
    sender.placeholder = t("senderPlaceholder");
    form.appendChild(labelledField(t("senderLabel"), sender));

    const actions = element("div", "util-form-actions");
    const primary = element("button", "util-generate tool-primary", t("generate"));
    primary.type = "submit";
    primary.id = "utilQuoteGenerate";
    actions.appendChild(primary);
    form.appendChild(actions);

    const status = element("p", "util-status");
    status.id = "utilQuoteStatus";
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    status.hidden = true;

    // Elapsed readout ticks every second, so it stays out of the polite
    // status region (role=timer is implicitly aria-live off).
    const workWait = element("p", "util-quote-note");
    workWait.id = "utilQuoteWorkWait";
    workWait.setAttribute("role", "timer");
    workWait.setAttribute("aria-live", "off");
    workWait.hidden = true;

    const resultPane = element("div", "util-pane-result");
    resultPane.setAttribute("data-util-pane", "result");

    const result = element("section", "util-result");
    result.id = "utilQuoteResult";
    result.hidden = false;
    const resultTitle = element("h4", "util-result-title", t("result"));
    const output = element("div", "util-result-output");
    output.id = "utilQuoteOutput";
    output.setAttribute("role", "region");
    output.setAttribute("aria-label", t("result"));
    output.setAttribute("tabindex", "0");
    paintEmptyResult(output);

    const resultActions = element("div", "util-result-actions");
    const copyBtn = element("button", "util-result-button", t("copy"));
    copyBtn.type = "button";
    copyBtn.disabled = true;
    copyBtn.setAttribute("data-util-copy", "");
    const downloadBtn = element("button", "util-result-button", t("download"));
    downloadBtn.type = "button";
    downloadBtn.disabled = true;
    downloadBtn.setAttribute("data-util-download", "");
    const workBtn = element("button", "util-result-button", t("workStart"));
    workBtn.type = "button";
    workBtn.disabled = true;
    workBtn.setAttribute("data-util-work-start", "");
    const againBtn = element("button", "util-result-button util-result-generate", t("regenerate"));
    againBtn.type = "button";
    againBtn.disabled = true;
    againBtn.setAttribute("data-util-regenerate", "");
    resultActions.appendChild(copyBtn);
    resultActions.appendChild(downloadBtn);
    resultActions.appendChild(workBtn);
    resultActions.appendChild(againBtn);
    let refineBtn = null;
    if (hasChatMode) {
      refineBtn = element("button", "util-result-button", t("refineChat"));
      refineBtn.type = "button";
      refineBtn.disabled = true;
      refineBtn.setAttribute("data-util-refine-chat", "");
      resultActions.appendChild(refineBtn);
    }
    const approvalBox = element("div", "util-work-approval");
    approvalBox.hidden = true;
    result.appendChild(resultTitle);
    result.appendChild(output);
    result.appendChild(resultActions);
    result.appendChild(approvalBox);
    resultPane.appendChild(result);

    function setStatus(text, tone) {
      status.textContent = text || "";
      status.hidden = !text;
      status.setAttribute("data-tone", tone || "info");
    }

    let busy = false;
    let workBusy = false;
    let lastPreview = null;
    let workWaitTimer = null;
    let workWaitSeconds = 0; // tier-limit-keep: 3 표시 상태 기본값
    let workWaitLongShown = false;

    function stopWorkWait() {
      if (workWaitTimer !== null) {
        clearInterval(workWaitTimer);
        workWaitTimer = null;
      }
      if (activeWorkWaitStop === stopWorkWait) activeWorkWaitStop = null;
      workWait.hidden = true;
      workWait.textContent = "";
    }

    function startWorkWait() {
      stopWorkWait();
      activeWorkWaitStop = stopWorkWait;
      workWaitSeconds = 0; // tier-limit-keep: 3 표시 상태 기본값
      workWaitLongShown = false;
      if (typeof setInterval !== "function") return;
      workWaitTimer = setInterval(() => {
        workWaitSeconds += 1;
        workWait.hidden = false;
        workWait.textContent = t("workingElapsed").replace("{seconds}", String(workWaitSeconds));
        if (workWaitSeconds >= WORK_LONG_WAIT_SECONDS && !workWaitLongShown) {
          workWaitLongShown = true;
          setStatus(t("working") + " " + t("longWait"), "busy");
        }
      }, WORK_WAIT_TICK_MS);
    }

    function readValues() {
      return {
        content: String(content.value || "").trim(),
        channel: String((form.querySelector("#utilQuoteField-channel") || {}).value || "other"),
        action: String((form.querySelector("#utilQuoteField-action") || {}).value || "quote"),
        sender_hint: String(sender.value || "").trim(),
      };
    }

    function writeValues(incoming) {
      if (!incoming || typeof incoming !== "object") return;
      if (Object.prototype.hasOwnProperty.call(incoming, "content")) {
        content.value = String(incoming.content == null ? "" : incoming.content).slice(0, MAX_REQUEST_CHARS);
        if (String(content.value || "").trim()) content.setAttribute("aria-invalid", "false");
      }
      if (Object.prototype.hasOwnProperty.call(incoming, "sender_hint")) {
        const senderText = String(incoming.sender_hint == null ? "" : incoming.sender_hint);
        sender.value = senderCap === null ? senderText : senderText.slice(0, senderCap);
      }
      ["channel", "action"].forEach((fieldKey) => {
        if (!Object.prototype.hasOwnProperty.call(incoming, fieldKey)) return;
        const sel = form.querySelector("#utilQuoteField-" + fieldKey);
        if (!sel) return;
        const nextVal = String(incoming[fieldKey] == null ? "" : incoming[fieldKey]);
        sel.value = nextVal;
        if (Array.isArray(sel.children)) {
          sel.children.forEach((opt) => { opt.selected = opt.value === nextVal; });
        }
      });
    }

    async function runPreview(overrideValues, refinementNote) {
      if (busy || workBusy) return false;
      if (overrideValues) writeValues(overrideValues);
      if (refinementNote) {
        const currentText = String(content.value || "").trim();
        const combined = currentText ? currentText + "\n" + String(refinementNote).trim() : String(refinementNote).trim();
        content.value = combined.slice(0, MAX_REQUEST_CHARS);
      }
      const values = readValues();
      if (!values.content) {
        content.setAttribute("aria-invalid", "true");
        setStatus(t("required"), "error");
        if (typeof content.focus === "function") content.focus();
        return false;
      }
      busy = true;
      primary.disabled = true;
      copyBtn.disabled = true;
      downloadBtn.disabled = true;
      workBtn.disabled = true;
      againBtn.disabled = true;
      if (refineBtn) refineBtn.disabled = true;
      setStatus(t("previewing"), "busy");
      result.hidden = false;
      const previousPreview = lastPreview;
      lastPreview = null;
      output.setAttribute("data-empty", "false");
      output.replaceChildren();
      try {
        const preview = await requestPreview(values);
        lastPreview = preview;
        resultTitle.textContent = preview.title ? String(preview.title) : t("result");
        renderAnswer(output, preview.result_text);
        result.hidden = false;
        setStatus("", null);
        return true;
      } catch (err) {
        setStatus(errorMessage(err), "error");
        if (previousPreview && previousPreview.result_text) {
          lastPreview = previousPreview;
          renderAnswer(output, previousPreview.result_text);
        } else {
          paintEmptyResult(output);
        }
        return false;
      } finally {
        busy = false;
        primary.disabled = false;
        const hasPreview = Boolean(lastPreview && lastPreview.result_text);
        copyBtn.disabled = !hasPreview;
        downloadBtn.disabled = !hasPreview;
        workBtn.disabled = !hasPreview;
        againBtn.disabled = !hasPreview;
        if (refineBtn) refineBtn.disabled = !hasPreview;
      }
    }

    // #9663 2단계: 수동 흐름과 같은 실행·승인 창구를 유틸에서 그대로 쓴다.
    function setWorkControlsDisabled(disabled) {
      primary.disabled = disabled;
      copyBtn.disabled = disabled;
      downloadBtn.disabled = disabled;
      workBtn.disabled = disabled;
      againBtn.disabled = disabled;
      if (refineBtn) refineBtn.disabled = disabled;
    }

    function restoreResultControls() {
      const hasPreview = Boolean(lastPreview && lastPreview.result_text);
      primary.disabled = false;
      copyBtn.disabled = !hasPreview;
      downloadBtn.disabled = !hasPreview;
      workBtn.disabled = !hasPreview;
      againBtn.disabled = !hasPreview;
      if (refineBtn) refineBtn.disabled = !hasPreview;
    }

    async function requestWork(values) {
      const headers = { "Content-Type": "application/json", "Accept": "application/json" };
      const transport = window.PadiemChatTransport;
      const minted = transport && typeof transport.createRequestId === "function" ? transport.createRequestId() : "";
      if (minted) headers["Idempotency-Key"] = `claw-${minted}`;
      const response = await window.fetch("/api/claw/manual-intake/execute", {
        method: "POST",
        credentials: "include",
        headers: headers,
        body: JSON.stringify({
          content: values.content,
          channel: values.channel,
          action: values.action,
          sender_hint: values.sender_hint || null,
        }),
      });
      if (!response.ok) {
        const error = new Error("work failed");
        error.status = response.status;
        try {
          const body = await response.json();
          error.code = body && body.error && typeof body.error.code === "string" ? body.error.code : "";
        } catch (_) { /* a non-JSON refusal keeps the status sentence */ }
        throw error;
      }
      const data = await response.json().catch(() => null);
      if (!data || data.ok !== true || !data.result || typeof data.result !== "object") {
        const error = new Error("invalid work");
        error.code = "invalid_work";
        throw error;
      }
      return data.result;
    }

    async function downloadWorkArtifact(documentId, filename) {
      try {
        const resp = await window.fetch(`/api/claw/manual-intake/artifact/${encodeURIComponent(documentId)}`, { credentials: "include", cache: "no-store" });
        if (!resp.ok) throw new Error("artifact failed");
        const blob = await resp.blob();
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement("a");
        anchor.href = url;
        anchor.download = filename || "document.docx";
        anchor.hidden = true;
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 4000);
      } catch (_) {
        setStatus(t("workFailed"), "error");
      }
    }

    function renderWorkArtifact(artifact) {
      approvalBox.replaceChildren();
      approvalBox.hidden = true;
      if (!artifact || typeof artifact.document_id !== "string"
          || !/^doc_[A-Za-z0-9]{32}$/.test(artifact.document_id)) return;
      const btn = element("button", "util-result-button", t("workDoc"));
      btn.type = "button";
      btn.setAttribute("data-util-work-artifact", "");
      const documentId = artifact.document_id;
      const filename = typeof artifact.filename === "string" ? artifact.filename : "";
      btn.addEventListener("click", () => { void downloadWorkArtifact(documentId, filename); });
      approvalBox.appendChild(btn);
      approvalBox.hidden = false;
    }

    function renderWorkApproval(runId) {
      approvalBox.replaceChildren();
      approvalBox.hidden = false;
      approvalBox.appendChild(element("p", "util-work-approval-copy", t("approvalText")));
      const approve = element("button", "util-result-button", t("approve"));
      approve.type = "button";
      approve.setAttribute("data-util-work-approve", "");
      const deny = element("button", "util-result-button", t("deny"));
      deny.type = "button";
      deny.setAttribute("data-util-work-deny", "");
      const status = element("p", "util-status");
      status.setAttribute("role", "status");
      status.setAttribute("aria-live", "polite");
      status.hidden = true;
      async function decide(decision) {
        if (workBusy) return;
        workBusy = true;
        approve.disabled = true;
        deny.disabled = true;
        workBtn.disabled = true;
        status.hidden = false;
        status.textContent = t("approvalProcessing");
        try {
          const response = await window.fetch("/api/claw/approvals/decision", {
            method: "POST",
            credentials: "include",
            headers: { "Content-Type": "application/json", "Accept": "application/json" },
            body: JSON.stringify({ run_id: runId, decision: decision }),
          });
          const data = await response.json().catch(() => null);
          if (!response.ok || !data || data.ok !== true || !data.result
              || typeof data.result.run_id !== "string") {
            throw new Error("approval failed");
          }
          applyWorkResult(data.result);
          setStatus("", null);
        } catch (_) {
          status.hidden = false;
          status.textContent = t("approvalFailed");
        } finally {
          workBusy = false;
          if (approvalBox.querySelector("[data-util-work-approve]")) {
            approve.disabled = false;
            deny.disabled = false;
          } else {
            restoreResultControls();
          }
        }
      }
      approve.addEventListener("click", () => { void decide("approve"); });
      deny.addEventListener("click", () => { void decide("deny"); });
      approvalBox.appendChild(approve);
      approvalBox.appendChild(deny);
      approvalBox.appendChild(status);
    }

    function applyWorkResult(workResult) {
      if (workResult.status === "waiting_approval" && workResult.approval_required === true
          && typeof workResult.request_id === "string" && workResult.request_id) {
        renderWorkApproval(workResult.request_id);
        return;
      }
      approvalBox.replaceChildren();
      approvalBox.hidden = true;
      if (typeof workResult.result_text === "string" && workResult.result_text) {
        const priorTitle = lastPreview && lastPreview.title;
        lastPreview = {
          title: typeof workResult.title === "string" && workResult.title ? workResult.title : priorTitle,
          result_text: workResult.result_text,
        };
        if (lastPreview.title) resultTitle.textContent = String(lastPreview.title);
        renderAnswer(output, workResult.result_text);
      }
      renderWorkArtifact(workResult.artifact);
    }

    async function runWork() {
      if (workBusy || busy || !lastPreview || !lastPreview.result_text) return;
      workBusy = true;
      setWorkControlsDisabled(true);
      approvalBox.replaceChildren();
      approvalBox.hidden = true;
      setStatus(t("working"), "busy");
      startWorkWait();
      try {
        const workResult = await requestWork(readValues());
        applyWorkResult(workResult);
        setStatus("", null);
      } catch (err) {
        setStatus(errorMessage(err), "error");
      } finally {
        stopWorkWait();
        workBusy = false;
        if (!approvalBox.querySelector("[data-util-work-approve]")) {
          restoreResultControls();
        }
      }
    }

    let modeSwitch = null;
    let chatIntake = null;
    function setMode(nextMode, focusChat) {
      if (!chatIntake || !modeSwitch) return;
      const toChat = nextMode === "chat";
      wrap.setAttribute("data-active-mode", toChat ? "chat" : "form");
      modeSwitch.setActive(toChat ? "chat" : "form");
      if (toChat) {
        setStatus("", null);
        form.hidden = true;
        chatIntake.root.hidden = false;
        chatIntake.enter({ focusInput: Boolean(focusChat) });
      } else {
        writeValues(chatIntake.getValues());
        chatIntake.root.hidden = true;
        form.hidden = false;
      }
    }

    if (hasChatMode) {
      chatIntake = chatApi.create({
        toolId: "quote",
        copy: QUOTE_CHAT_COPY,
        getValues: () => readValues(),
        setValues: (vals) => writeValues(vals),
        hasDraft: () => Boolean(lastPreview && lastPreview.result_text),
        onGenerate: (vals, note) => runPreview(vals, note),
        onSwitchToForm: () => setMode("form", false),
      });
      if (chatIntake) {
        const startMode = initialMode === "chat" ? "chat" : "form";
        modeSwitch = chatApi.buildModeSwitch(startMode, (picked) => setMode(picked, picked === "chat"));
        inputPane.appendChild(modeSwitch.root);
        inputPane.appendChild(form);
        inputPane.appendChild(chatIntake.root);
        inputPane.appendChild(status);
        inputPane.appendChild(workWait);
        setMode(startMode, false);
      }
    }
    if (!chatIntake) {
      inputPane.appendChild(form);
      inputPane.appendChild(status);
      inputPane.appendChild(workWait);
    }

    wrap.appendChild(inputPane);
    wrap.appendChild(resultPane);

    form.addEventListener("submit", (event) => {
      if (event && typeof event.preventDefault === "function") event.preventDefault();
      void runPreview(null, "");
    });
    againBtn.addEventListener("click", () => { void runPreview(null, ""); });
    if (refineBtn) {
      refineBtn.addEventListener("click", () => { setMode("chat", true); });
    }
    copyBtn.addEventListener("click", () => {
      const text = plainAnswer(lastPreview && lastPreview.result_text).trim();
      if (!text) return;
      const copier = window.PadiemAnswerCopy && typeof window.PadiemAnswerCopy.copyText === "function"
        ? window.PadiemAnswerCopy.copyText
        : null;
      const done = (ok) => setStatus(ok ? t("copied") : t("copyFailed"), ok ? "info" : "error");
      if (copier) {
        Promise.resolve(copier(text)).then(done, () => done(false));
        return;
      }
      const nav = typeof navigator !== "undefined" ? navigator : null;
      if (nav && nav.clipboard && typeof nav.clipboard.writeText === "function") {
        Promise.resolve(nav.clipboard.writeText(text)).then(() => done(true), () => done(false));
        return;
      }
      done(false);
    });
    downloadBtn.addEventListener("click", () => {
      const text = plainAnswer(lastPreview && lastPreview.result_text).trim();
      if (!text) return;
      const blob = new Blob(["\uFEFF", text], { type: "text/plain;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      const entry = ACTIONS.find((item) => item[0] === readValues().action) || ACTIONS[0];
      anchor.download = `${optionLabel(entry)}.txt`;
      anchor.hidden = true;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    });
    workBtn.addEventListener("click", () => { void runWork(); });
    return wrap;
  }

  let current = null;

  function mount(host) {
    if (!host || typeof host.appendChild !== "function") return false;
    stopActiveWorkWait();
    host.setAttribute("data-util-mounted", "form");
    const session = authSession();
    if (session && session.authenticated !== true) {
      host.appendChild(loginGate(true));
      current = { host: host };
      return true;
    }
    if (session === null) {
      host.appendChild(loginGate(false));
      current = { host: host };
      return true;
    }
    const initMode = host.getAttribute && host.getAttribute("data-util-initial-mode") === "chat" ? "chat" : "form";
    host.appendChild(buildScreen(initMode));
    current = { host: host };
    return true;
  }

  function remount() {
    stopActiveWorkWait();
    if (!current || !current.host) return;
    const host = current.host;
    if (host.isConnected === false) {
      stopActiveWorkWait();
      return;
    }
    if (typeof host.replaceChildren !== "function") return;
    host.replaceChildren();
    mount(host);
  }

  window.addEventListener("padiem:auth-state", remount);
  window.addEventListener("padiem:util-route", (event) => {
    const detail = event && event.detail;
    if (detail && detail.screen === "tool" && detail.id === "quote") return;
    stopActiveWorkWait();
  });
  window.addEventListener("pagehide", stopActiveWorkWait);

  window.PadiemUtilQuote = Object.freeze({ mount: mount });
})();
