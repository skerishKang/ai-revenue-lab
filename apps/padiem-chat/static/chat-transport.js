(() => {
  "use strict";

  let orchestrationPauseHandler = null;
  const orchestrationRequests = new WeakMap();
  const calendarTurnIdsByRequest = new WeakMap();

  function requestLanguage() {
    const lang = globalThis.__padiemLocale?.getCurrent?.();
    return lang === "en" ? "en" : "ko";
  }

  function errorFor(data, fallback, status) {
    // Keep server text out of the screen; retain the code for recovery and the reference note.
    const message = streamErrorMessage(data, status);
    const error = new Error(message);
    if (data && data.error && typeof data.error.code === "string") error.code = data.error.code;
    if (data && data.error && data.error.retryable === true) error.retryable = true;
    // #9632 후속: 실패로 저장된 턴의 대화 ID를 실어 재시도가 같은 대화에 닿는다.
    if (data && typeof data.conversation_id === "string") error.conversationId = data.conversation_id;
    if (status === 422 || (data && data.ok === false && data.error)) error.terminalRecord = true;
    // A refused submit POST is not a cut stream: the PC run handle is minted
    // before the request goes out, so when the HTTP response itself says no
    // (status >= 400 is passed only by the submit call sites), that run was
    // never created and reading its pending-result can only return 404. The
    // recovery guard in app.js uses this to skip the check entirely; a stream
    // that stopped after acceptance throws without a status and still recovers.
    if (Number.isInteger(status) && status >= 400) error.submissionRejected = true;
    return error;
  }

  // #5895: these two codes are produced when an Engine stream stops without a
  // verified result — the run itself keeps going and its answer is stored. A
  // refusal (authorization, tier, cancellation, execution failure) never uses
  // them, so only these may hand the turn to the pending-result recovery.
  const STREAM_LOSS_CODES = new Set(["invalid_engine_stream", "invalid_engine_stream_event"]);

  function isStreamLoss(data) {
    return STREAM_LOSS_CODES.has(data?.error?.code);
  }

  // #10045: a B14 refusal that proves the route or model itself is missing
  // keeps the existing error shape and code. Its fixed sentence is the only
  // signal, so it is matched exactly and returned like the other fixed copies
  // in this network-only module.
  const MODEL_ROUTE_NOT_READY_SERVER_COPY = "지금 이 요청을 처리할 수 있는 모델이 준비되어 있지 않습니다. 관리자에게 알려졌습니다.";

  function streamErrorText(key, korean) {
    const text = window.__padiemLocale?.text?.(key);
    return typeof text === "string" && text && text !== key ? text : korean;
  }

  function streamErrorMessage(data, status) {
    const code = data?.error?.code;
    switch (code) {
      case "stale_chat_client":
        return streamErrorText("stream-error-stale-client", "화면이 오래되었습니다. 새로고침한 뒤 다시 시도해 주세요.");
      case "chat_pc_b54_session_expired":
        // #7960: the sign-in itself is live, only the shared B54 canonical
        // session expired; the server's own message says the walk.
        return streamErrorText("stream-error-pc-b54-session-expired", "로그인이 오래돼 PC 연결 확인이 필요합니다. 로그아웃 후 다시 로그인해 주세요.");
      case "upstream_timeout":
        // #9632 후속: 서버가 원인별 고정 문구로 구분한다(멈춤/늦음). 고정
        // 문구와 정확히 일치할 때만 로컬 문구로 바꾸고, 그 외에는 종전 문구.
        if (data?.error?.message === "모델 응답이 멈췄습니다. 다시 시도해 주세요.") {
          return streamErrorText("stream-error-model-response-stopped", "모델 응답이 멈췄습니다. 다시 시도해 주세요.");
        }
        return streamErrorText("stream-error-response-late", "응답이 늦어 답변을 만들지 못했습니다. 다시 시도해 주세요.");
      case "empty_upstream_answer":
        return streamErrorText("stream-error-response-late", "응답이 늦어 답변을 만들지 못했습니다. 다시 시도해 주세요.");
      case "model_unavailable":
        return streamErrorText("stream-error-model-unavailable", "선택한 모델이 없어 등급 기본 모델로 바꿨습니다. 다시 시도해 주세요.");
      case "custom_credential_required":
        return streamErrorText("stream-error-api-key-required", "먼저 API 키를 등록해 주세요.");
      case "custom_key_invalid":
      case "custom_provider_auth_failed":
      case "byok_auth_failed":
        return streamErrorText("stream-error-api-key-invalid", "API 키를 확인해 주세요.");
      case "invalid_request":
        // Attachment validation currently shares invalid_request. Match only
        // known fixed messages and return local text, never arbitrary server text.
        switch (data?.error?.message) {
          case "HWPX 파일에서 읽을 내용을 찾지 못했습니다.":
            return streamErrorText("stream-error-hwpx-no-content", "HWPX 파일에서 읽을 내용을 찾지 못했습니다.");
          case "HWPX 파일에서 읽을 글자를 찾지 못했습니다. 이미지나 표는 일부 읽지 못할 수 있습니다.":
            return streamErrorText("stream-error-hwpx-no-text", "HWPX 파일에서 읽을 글자를 찾지 못했습니다. 이미지나 표는 일부 읽지 못할 수 있습니다.");
          case "HWPX 파일 형식을 확인해 주세요.":
            return streamErrorText("stream-error-hwpx-format", "HWPX 파일 형식을 확인해 주세요.");
          case "암호화된 문서라 열 수 없습니다. 암호를 풀고 다시 올려 주세요.":
            return streamErrorText("stream-error-encrypted-document", "암호화된 문서라 열 수 없습니다. 암호를 풀고 다시 올려 주세요.");
          case "암호화된 DOCX는 현재 붙일 수 없습니다.":
            return streamErrorText("stream-error-encrypted-docx", "암호화된 DOCX는 현재 붙일 수 없습니다.");
          case "암호화된 PDF는 현재 붙일 수 없습니다.":
            return streamErrorText("stream-error-encrypted-pdf", "암호화된 PDF는 현재 붙일 수 없습니다.");
          case "암호화된 PPTX는 현재 붙일 수 없습니다.":
            return streamErrorText("stream-error-encrypted-pptx", "암호화된 PPTX는 현재 붙일 수 없습니다.");
          case "암호화된 XLSX는 현재 붙일 수 없습니다.":
            return streamErrorText("stream-error-encrypted-xlsx", "암호화된 XLSX는 현재 붙일 수 없습니다.");
          case "암호화된 문서는 현재 붙일 수 없습니다.":
            return streamErrorText("stream-error-encrypted-file", "암호화된 문서는 현재 붙일 수 없습니다.");
        }
      case "input_schema_rejected":
        return streamErrorText("stream-error-input-schema-rejected", "보낸 내용을 확인할 수 없습니다. 내용을 확인한 뒤 다시 시도해 주세요.");
      case "input_too_long":
        return streamErrorText("stream-error-input-too-long", "보낼 수 있는 입력 길이를 넘었어요. 핵심만 남기거나 여러 메시지로 나눠 보내 주세요.");
      case "conversation_options_unavailable":
        return streamErrorText("stream-error-conversation-options-unavailable", "대화 옵션을 확인하지 못했어요. 잠시 후 다시 시도해 주세요.");
      case "orchestration_not_applicable":
        // The lane handed the turn back (connector-tool routing) or the
        // fallback could not finish. The user copy stays one general retry
        // sentence; the compact code note keeps the diagnostic detail.
        return streamErrorText("stream-error-answer-load-failed", "답변을 불러오지 못했습니다. 다시 시도해 주세요.");
      case "provider_server_error":
      case "provider_route_error":
        // #10045: the server splits only the fixed sentence; a transient
        // provider failure keeps the copy this code already had.
        if (data?.error?.message === MODEL_ROUTE_NOT_READY_SERVER_COPY) {
          return streamErrorText("stream-error-model-route-not-ready", MODEL_ROUTE_NOT_READY_SERVER_COPY);
        }
        return code === "provider_server_error"
          ? streamErrorText("stream-error-service-unavailable", "지금은 서비스를 이용할 수 없습니다. 잠시 후 다시 시도해 주세요.")
          : streamErrorText("stream-error-request-failed", "요청을 처리하지 못했습니다. 잠시 후 다시 시도해 주세요.");
      case "entitlement_unavailable":
      case "live_abuse_gate_unavailable":
      case "orchestration_unavailable":
      case "ai_chat_unavailable":
      case "engine_not_configured":
        return streamErrorText("stream-error-service-unavailable", "지금은 서비스를 이용할 수 없습니다. 잠시 후 다시 시도해 주세요.");
      case "unauthorized":
        return streamErrorText("stream-error-login-required", "로그인이 필요해요. 로그인한 뒤 다시 시도해 주세요.");
      case "chat_pc_login_expired":
        return streamErrorText("stream-error-login-expired", "로그인이 오래됐어요. 다시 로그인한 뒤 시도해 주세요.");
      case "tier_not_available":
        return streamErrorText("stream-error-tier-not-available", "지금 이용 등급에서는 쓸 수 없어요. 다른 AI 등급을 골라 주세요.");
      case "request_too_large":
        return streamErrorText("stream-error-request-too-large", "보낸 파일이나 글이 너무 커요. 줄여서 다시 보내 주세요.");
      case "project_not_found":
        return streamErrorText("stream-error-project-not-found", "프로젝트를 찾을 수 없어요. 프로젝트를 다시 골라 주세요.");
      case "conversation_not_found":
        return streamErrorText("stream-error-conversation-not-found", "대화를 찾을 수 없어요. 새 대화에서 다시 보내 주세요.");
      case "project_files_unavailable":
        return streamErrorText("stream-error-project-files-unavailable", "프로젝트 파일을 읽지 못했어요. 잠시 후 다시 시도해 주세요.");
      case "history_unavailable":
        return streamErrorText("stream-error-history-unavailable", "지난 대화를 읽지 못했어요. 잠시 후 다시 시도해 주세요.");
      case "conversation_context_incomplete":
        return streamErrorText("stream-error-conversation-context-incomplete", "지난 대화를 이어서 읽을 수 없어요. 새 대화에서 다시 물어봐 주세요.");
      case "model_context_transport_limit":
        return streamErrorText("stream-error-model-context-transport-limit", "대화가 너무 길어졌어요. 새 대화에서 이어서 물어봐 주세요.");
      case "image_model_unavailable":
        return streamErrorText("stream-error-image-model-unavailable", "지금은 사진을 읽을 수 없어요. 사진을 빼고 다시 보내 주세요.");
      case "deep_research_unavailable":
        return streamErrorText("stream-error-deep-research-unavailable", "지금은 심층 리서치를 쓸 수 없어요. 잠시 후 다시 시도해 주세요.");
      case "upstream_busy":
        return streamErrorText("stream-error-upstream-busy", "지금 요청이 많아요. 잠시 후 다시 시도해 주세요.");
      case "malformed_upstream":
      case "stream_error":
        return streamErrorText("stream-error-stream-interrupted", "답변이 중간에 끊겼어요. 다시 시도해 주세요.");
      case "connector_tool_unsupported":
      case "connector_tool_unavailable":
      case "connector_tool_arguments_invalid":
        return streamErrorText("stream-error-connector-tool-failed", "연결된 앱의 일을 끝내지 못했어요. 잠시 후 다시 시도해 주세요.");
      case "chat_pc_selection_revoked":
      case "chat_pc_selection_stale":
      case "chat_pc_target_mismatch":
        return streamErrorText("stream-error-pc-selection-changed", "고른 PC가 바뀌었어요. PC를 다시 골라 주세요.");
      case "chat_pc_target_unavailable":
      case "chat_pc_files_unavailable":
        return streamErrorText("stream-error-pc-unavailable", "PC에 연결하지 못했어요. PC가 켜져 있는지 확인한 뒤 다시 시도해 주세요.");
      case "continuation_expired":
        return streamErrorText("stream-error-continuation-expired", "이어서 할 수 있는 시간이 지났어요. 처음부터 다시 요청해 주세요.");
      default:
        if (!code && status === 503) return streamErrorText("stream-error-service-unavailable", "지금은 서비스를 이용할 수 없습니다. 잠시 후 다시 시도해 주세요.");
        return streamErrorText("stream-error-request-failed", "요청을 처리하지 못했습니다. 잠시 후 다시 시도해 주세요.");
    }
  }

  function normalizeStreamFrame(frame) {
    if (!frame) return frame;
    try {
      const data = JSON.parse(frame.data);
      if (data?.ok === false && data.error) return { ...frame, event: "error" };
      // A stream that stopped without its end mark is an error on the wire. The
      // text already on screen stays, marked as not finished, so the turn ends
      // through the same path as an answer the server cut at its length bound.
      if (frame.event === "error" && data?.answer_incomplete === true) {
        return { event: "done", data: JSON.stringify({ ...data, done: true }) };
      }
    } catch (_) { /* The consumer owns malformed record reporting. */ }
    return frame;
  }

  function isStreamResponse(response) {
    const type = (response?.headers?.get("content-type") || "").toLowerCase();
    return type.startsWith("text/event-stream") || type.startsWith("application/x-ndjson")
      || type.startsWith("application/ndjson");
  }

  function parseSseFrame(frame) {
    const lines = frame.replace(/\r\n/g, "\n").split("\n");
    let event = "message";
    const dataLines = [];
    lines.forEach((line) => {
      if (!line || line.startsWith(":")) return;
      const separator = line.indexOf(":");
      const field = separator >= 0 ? line.slice(0, separator) : line;
      let value = separator >= 0 ? line.slice(separator + 1) : "";
      if (value.startsWith(" ")) value = value.slice(1);
      if (field === "event") event = value;
      if (field === "data") dataLines.push(value);
    });
    if (!dataLines.length) return null;
    return normalizeStreamFrame({ event, data: dataLines.join("\n") });
  }

  async function readSseEvents(response, onEvent) {
    if (!response.body || typeof response.body.getReader !== "function") throw new Error("AI 답을 읽지 못했어요.");
    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    const ndjson = /application\/(?:x-)?ndjson/i.test(response.headers?.get("content-type") || "");
    let buffer = "";
    let reachedEof = false;
    let stoppedEarly = false;
    try {
      async function consume(frame) {
        if (frame && frame.event === "orchestration_pause" && orchestrationRequests.has(response)) {
          const data = JSON.parse(frame.data);
          notifyOrchestrationPause(data.orchestration, orchestrationRequests.get(response));
          const paused = new Error("approval paused");
          paused.name = "AbortError";
          throw paused;
        }
        return frame && await onEvent(frame);
      }
      function parseRecord(text) {
        if (!ndjson) return parseSseFrame(text);
        if (!text.trim()) return null;
        const data = JSON.parse(text);
        // Public Chat frames use type/text records; selected Engine progress
        // records use ok + event/text_delta/pc_progress/heartbeat/error.
        // Normalize them without forwarding private messages or IDs.
        if (typeof data.type === "string") {
          if (data.type === "delta" && typeof data.text === "string") {
            return { event: "delta", data: JSON.stringify({ delta: data.text }) };
          }
          if (data.type === "error") {
            if (data.answer_incomplete === true) return normalizeStreamFrame({ event: "error", data: text });
            const payload = { error: { code: data.code } };
            if (typeof data.save_notice === "string" && data.save_notice) payload.save_notice = data.save_notice;
            if (typeof data.conversation_id === "string") payload.conversation_id = data.conversation_id;
            return { event: "error", data: JSON.stringify(payload) };
          }
          if (data.type === "event") {
            return { event: "orchestration_event", data: JSON.stringify(data.event || {}) };
          }
          if (data.type === "tool") {
            return { event: "tool", data: JSON.stringify(data.tool || {}) };
          }
          if (data.type === "thought_summary") {
            return { event: "thought_summary", data: JSON.stringify({ summary: data.summary }) };
          }
          if (data.type === "pc_progress") {
            return { event: "pc_progress", data: JSON.stringify(data.pc_progress || data.progress || {}) };
          }
          if (data.type === "heartbeat") {
            return { event: "heartbeat", data: JSON.stringify(data.heartbeat || data) };
          }
          return normalizeStreamFrame({ event: data.type, data: text });
        }
        if (data.text_delta && typeof data.text_delta.delta === "string") {
          return { event: "delta", data: JSON.stringify({ delta: data.text_delta.delta }) };
        }
        if (data.thought_delta && typeof data.thought_delta.delta === "string") {
          return { event: "thought", data: JSON.stringify({ text: data.thought_delta.delta }) };
        }
        if (data.event && typeof data.event === "object") {
          return { event: "orchestration_event", data: JSON.stringify(data.event) };
        }
        if (data.pc_progress && typeof data.pc_progress === "object") {
          return { event: "pc_progress", data: JSON.stringify(data.pc_progress) };
        }
        if (data.heartbeat && typeof data.heartbeat === "object") {
          return { event: "heartbeat", data: JSON.stringify(data.heartbeat) };
        }
        const event = data.event || (data.done === true ? "done" : typeof data.delta === "string" ? "delta" : "message");
        return normalizeStreamFrame({ event, data: text });
      }
      while (true) {
        const item = await reader.read();
        if (item.done) {
          reachedEof = true;
          break;
        }
        buffer += decoder.decode(item.value, { stream: true });
        while (true) {
          const boundary = buffer.match(ndjson ? /\r?\n/ : /\r?\n\r?\n/);
          if (!boundary || boundary.index === undefined) break;
          const frameText = buffer.slice(0, boundary.index);
          buffer = buffer.slice(boundary.index + boundary[0].length);
          const frame = parseRecord(frameText);
          if (await consume(frame)) {
            stoppedEarly = true;
            return;
          }
        }
      }
      buffer += decoder.decode();
      if (ndjson && buffer.trim()) {
        await consume(parseRecord(buffer));
        buffer = "";
      }
      if (buffer.trim()) throw new Error("AI 답을 받다가 끊겼어요.");
    } finally {
      if (!reachedEof || stoppedEarly) {
        try { await reader.cancel(); } catch (_) { /* no-op */ }
      }
      reader.releaseLock();
    }
  }

  function createCalendarTurnId() {
    return typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID() : null;
  }

  // #7368: 연결 화면 상태 조회의 앞단 손실 1회 자동 재시도. 화면 최초 로드
  // burst에서 앞단(front)이 스스로 만든 실패로 상태 조회가 놓치면, 사용자가
  // 수동으로 다시 시도하기 전에 짧은 지연 뒤 한 번만 다시 묻는다.
  const STATUS_RETRY_DELAY_MS = 800;

  function delay(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  // front가 스스로 만든 실패(앞단 손실)는 x-padiem-front 응답 헤더로 표시된다.
  // Chat 서버가 직접 낸 4xx·5xx에는 이 표시가 없으므로 재시도 대상이 아니다.
  function isFrontLoss(response) {
    return Boolean(response && response.headers && response.headers.get("x-padiem-front") != null);
  }

  function isRetryableFrontLoss(response) {
    if (!isFrontLoss(response)) return false;
    return response.status === 502 || response.status === 503 || response.status === 504;
  }

  async function fetchStatusWithRetry(url, options = {}, hooks = null) {
    // 읽기 상태 조회(GET/HEAD)만 재시도한다. 쓰기 요청은 항상 한 번만 나가며,
    // 이 함수로 보내도 재시도 경로에 들어가지 않는다.
    const method = String(options?.method ?? "GET").toUpperCase();
    const retryable = method === "GET" || method === "HEAD";
    const delayMs = Number.isFinite(hooks?.delayMs) ? hooks.delayMs : STATUS_RETRY_DELAY_MS;
    let response;
    try {
      response = await fetch(url, options);
    } catch (error) {
      // 호출자가 의도한 중단(패널 닫기·계정 전환)은 재시도하지 않는다.
      if (!retryable || error?.name === "AbortError" || options?.signal?.aborted) throw error;
      if (typeof hooks?.onRetry === "function") hooks.onRetry();
      await delay(delayMs);
      return fetch(url, options);
    }
    if (!retryable || !isRetryableFrontLoss(response)) return response;
    if (typeof hooks?.onRetry === "function") hooks.onRetry();
    await delay(delayMs);
    return fetch(url, options);
  }

  // #7133: one neutral random request handle for idempotency-style keys.
  // Same fallback chain as createChatPcRunId; the caller owns the prefix, so
  // the shape stays honest for whichever surface mints it.
  function createRequestId() {
    if (typeof crypto === "undefined") return null;
    if (typeof crypto.randomUUID === "function") {
      return crypto.randomUUID().replace(/-/g, "");
    }
    if (typeof crypto.getRandomValues === "function") {
      const bytes = crypto.getRandomValues(new Uint8Array(16));
      return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
    }
    return null;
  }

  function createChatPcRunId() {
    if (typeof crypto === "undefined") return null;
    if (typeof crypto.randomUUID === "function") {
      return "chat_pcq_" + crypto.randomUUID().replace(/-/g, "");
    }
    if (typeof crypto.getRandomValues === "function") {
      const bytes = crypto.getRandomValues(new Uint8Array(16));
      return "chat_pcq_" + Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
    }
    return null;
  }

  function calendarRequestFields(payload) {
    const result = { ...payload };
    if (typeof result.timezone !== "string" || !result.timezone) {
      try { result.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch (_) { result.timezone = ""; }
    }
    if (typeof result.calendar_turn_id !== "string" || !result.calendar_turn_id) {
      let stableId = calendarTurnIdsByRequest.get(payload);
      if (!stableId) {
        stableId = createCalendarTurnId();
        if (stableId) calendarTurnIdsByRequest.set(payload, stableId);
      }
      if (stableId) result.calendar_turn_id = stableId;
    }
    if (!result.calendar_turn_id) delete result.calendar_turn_id;
    if (!result.timezone) delete result.timezone;
    return result;
  }

  function withDeviceSelection(payload) {
    // One shared preference for Chat and Claw. A hint only: the server
    // re-verifies the saved target against current authority and connection.
    const chosen = typeof window.padiemSelectedDeviceId === "function"
      ? window.padiemSelectedDeviceId()
      : (typeof window.padiemClawSelectedDeviceId === "function"
        ? window.padiemClawSelectedDeviceId() : null);
    const wire = calendarRequestFields(payload);
    return typeof chosen === "string" && chosen
      ? { ...wire, device_id: chosen }
      : wire;
  }

  // #9655 stage 2: cards are on by default (the same switch that lets this
  // screen draw a2ui cards); ?a2ui=off declares nothing. While on, declare
  // card capability on the request so the server may add the mail-card
  // guide to its context. Off: the payload travels untouched, as before.
  function cardCapabilityEnabled() {
    try {
      return new URLSearchParams(window.location.search).get("a2ui") !== "off";
    } catch (_) {
      return true;
    }
  }

  // This screen fills in a card's buttons and layout itself. A page opened before that sends no
  // such header, and the server then asks for no card, so the answer stays readable as text.
  const CARD_FORM = Object.freeze({ "X-Padiem-Card-Form": "content" });

  function withCardCapability(payload) {
    if (!payload || typeof payload !== "object" || !cardCapabilityEnabled()) return payload;
    return { ...payload, a2ui_cards: true };
  }

  // #2505: one attachment wire for both product lanes. A text document stays in
  // the JSON body; a binary original (PDF/DOCX/PPTX/XLSX) or an image travels as
  // the header+bytes frame the server decodes. Chat and Claw send the same
  // bytes, so neither lane grows its own attachment encoding.
  function attachmentRequestBody(wire) {
    const attachment = Array.isArray(wire.attachments) && wire.attachments.length === 1 ? wire.attachments[0] : null;
    const binary = attachment && attachment.file;
    if (!binary) return { body: JSON.stringify(wire), contentType: "application/json" };
    const metadata = { ...wire, attachments: [{ type: attachment.type, name: attachment.name, media_type: attachment.media_type }] };
    const header = new TextEncoder().encode(JSON.stringify(metadata));
    if (header.byteLength > 65536) throw new Error("붙인 파일 정보가 너무 큽니다.");
    const prefix = new Uint8Array(4);
    new DataView(prefix.buffer).setUint32(0, header.byteLength, false);
    return {
      body: new Blob([prefix, header, binary], { type: "application/octet-stream" }),
      contentType: "application/octet-stream",
    };
  }

  async function requestCompleted(payload, signal) {
    const wire = withDeviceSelection(withCardCapability(payload));
    const { body, contentType } = attachmentRequestBody(wire);
    const response = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": contentType, "Accept": "application/json", "Accept-Language": requestLanguage(), ...CARD_FORM },
      body,
      signal,
    });
    const data = await response.json().catch(() => null);
    // An empty answer is not an answer. The streaming path already refuses a
    // blank completion; without this the completed path committed an empty turn
    // and left the user staring at a bubble with nothing in it.
    if (!response.ok || !data || typeof data.answer !== "string") {
      throw errorFor(data, "AI 연결이 잠시 불안정합니다. 다시 시도해 주세요.", response.status);
    }
    if (!data.answer.trim()) {
      throw errorFor(data, "답변이 비어 왔습니다. 다시 시도해 주세요.", response.status);
    }
    return data;
  }

  async function postOrchestration(path, payload, signal, requestPayload) {
    const response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json", "Accept-Language": requestLanguage() },
      body: JSON.stringify(payload),
      signal,
    });
    if (response.ok && isStreamResponse(response)) {
      orchestrationRequests.set(response, requestPayload === undefined ? payload : requestPayload);
      return response;
    }
    const data = await response.json().catch(() => null);
    if (!response.ok || !data || data.ok === false) {
      throw errorFor(data, streamErrorMessage(data), response.status);
    }
    return data;
  }

  function setOrchestrationPauseHandler(handler) {
    if (handler !== null && typeof handler !== "function") throw new TypeError("orchestration pause handler must be a function or null");
    orchestrationPauseHandler = handler;
  }

  function notifyOrchestrationPause(orchestration, requestPayload) {
    if (typeof orchestrationPauseHandler !== "function") {
      throw new Error("확인 화면을 표시할 수 없습니다.");
    }
    orchestrationPauseHandler(Object.freeze({ orchestration, requestPayload }));
  }

  async function resumeOrchestration(intent, signal) {
    return postOrchestration("/api/orchestration/resume", intent, signal);
  }

  async function cancelOrchestration(intent, signal) {
    return postOrchestration("/api/orchestration/cancel", intent, signal);
  }

  async function requestPcSession(payload, signal) {
    const failure = () => new Error("PC 세션 요청을 확인하지 못했습니다.");
    let pending;
    try {
      pending = fetch("/api/chat/pc/session", {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        body: JSON.stringify(payload), signal,
      });
    } catch (_) { throw failure(); }
    finally { payload = null; }
    let response, data;
    try {
      response = await pending;
      data = await response.json();
    } catch (original) {
      const error = failure();
      if (original?.name === "AbortError") error.name = "AbortError";
      throw error;
    }
    if (!response.ok || !data || data.error) {
      const error = failure();
      error.code = ["pc_session_disabled", "pc_session_input_expired"].includes(data?.error?.code)
        ? data.error.code : "pc_session_request_failed";
      error.status = response.status;
      throw error;
    }
    return data;
  }

  // #9591 2단계: 끊긴 마지막 턴의 이어 쓰기 스트림. 서버가 저장된 일부 답의
  // 끝을 이어 쓰기 자료로 보내므로 본문은 대화 지정뿐이다.
  async function requestContinuation(payload, signal) {
    const response = await fetch("/api/chat/continue", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "text/event-stream", "Accept-Language": requestLanguage() },
      body: JSON.stringify(payload),
      signal,
    });
    const contentType = (response.headers.get("content-type") || "").toLowerCase();
    if (!response.ok || !contentType.startsWith("text/event-stream")) {
      const data = await response.json().catch(() => null);
      throw errorFor(data, "AI 연결이 잠시 불안정합니다. 다시 시도해 주세요.", response.status);
    }
    return response;
  }

  async function requestStreaming(payload, signal) {
    // #9655 stage 2: declare card capability on the direct stream request.
    // The declared copy is the wire payload only: the pause handler keeps
    // the caller's original object, passed along as the requestPayload.
    const requestPayload = payload;
    payload = withCardCapability(payload);
    const wire = withDeviceSelection(payload);
    // 시작 주소(/api/orchestration)는 늘 409로 채팅 길에 넘긴다. 먼저 물어보지
    // 않고 같은 요청을 /api/chat/stream에 바로 보낸다.
    const response = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "text/event-stream", "Accept-Language": requestLanguage(), ...CARD_FORM },
      body: JSON.stringify(wire),
      signal,
    });
    const contentType = (response.headers.get("content-type") || "").toLowerCase();
    if (!response.ok || !contentType.startsWith("text/event-stream")) {
      const data = await response.json().catch(() => null);
      const error = errorFor(data, "AI 연결이 잠시 불안정합니다. 다시 시도해 주세요.", response.status);
      if ((response.status === 200 || response.status === 502)
          && data?.error?.code === "engine_execution_failed"
          && data?.error?.detail === "engine_provider_rate_limited") {
        error.clawFailureDetail = "engine_provider_rate_limited";
      }
      throw error;
    }
    orchestrationRequests.set(response, requestPayload);
    return response;
  }

  window.PadiemChatTransport = Object.freeze({
    createCalendarTurnId,
    createChatPcRunId,
    createRequestId,
    errorFor,
    fetchStatusWithRetry,
    streamErrorMessage,
    isStreamLoss,
    parseSseFrame,
    readSseEvents,
    requestCompleted,
    requestStreaming,
    requestContinuation,
    resumeOrchestration,
    cancelOrchestration,
    requestPcSession,
    setOrchestrationPauseHandler,
  });
})();
