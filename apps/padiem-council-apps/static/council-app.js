/*
 * PADIEM 의원3종 — council apps modules (one IIFE, three independent tools).
 *
 * Shared contract layer + three product modules (speech / sns / meeting).
 * The shared layer re-states the SAME shipped contracts as the original
 * util-menu.js (apps/padiem-chat/static/util-menu.js, after PR #5916):
 *
 *   - generation:  POST /api/chat/stream {messages:[{role:"user",content}],
 *     tier, util:"speech"|"sns"|"meeting"} — the answer is painted as it
 *     streams (#6556). There is no "mode" field: automatic model routing
 *     was retired (2026-11-02) and the stream contract refuses the key.
 *     The util scope is the #5916 routing label that keeps a declared
 *     utility out of the shared native-calendar branch (a meeting text
 *     containing 확인/추가/일정 must reach the model, not the calendar
 *     clarify); unknown scopes are refused server-side before any model
 *     call. tier comes from window.PadiemTierSelection when it returns one
 *     of free/plus/pro/max/admin, otherwise "free". No timezone, no
 *     calendar_turn_id.
 *   - storage:     /api/projects, /api/projects/{pid}/files (text/plain JSON
 *     writes; details read back via data.file.content)
 *   - session:     cookie credentials on every call ("include"), signed-in
 *     state read from GET /api/auth/status (fail-closed gate like
 *     the retired councillor screen: tools stay locked until authenticated === true).
 *     #10280: this page holds NO password field. A signed-out visitor who picks
 *     a tool or 로그인 remembers the tool and goes (same tab) to the shared
 *     login entry /auth/shared/start?return_to=%2Fapps%2Fcouncil%2F, which
 *     returns here; the remembered tool opens. When the session lapses mid-use
 *     nothing moves: a dialog offers the shared login in a NEW tab, and the tab
 *     checks /api/auth/status once on return (same account resumes in place,
 *     another account blocks saving and asks for copy + refresh). A status the
 *     server could not answer never navigates.
 *
 * Nothing here POSTs to /auth/* or calls /api/b66*, /api/claw* or any other
 * path, and no second authority, store or model lane is introduced. The
 * three tools never reference each other, so each can ship as its own
 * product later; the entry page merely hosts all three.
 *
 * Storage (#A): every tool saves into ONE pinned project ("의원3종", created
 * once when genuinely absent and never after a failed read), stamps the
 * doc_kind its screen saved, and lists only its own kind. A name collision
 * asks 새 이름/덮어쓰기 through the same project-file contract as the Chat
 * util, and a save failure says the server's sentence.
 *
 * SNS photo storage follows the same #5728 composition contract: originals
 * upload through the project-file channel after the browser shrinks them
 * (static/photo-resize.js ships inside this app), and one version-2 roster
 * JSON — updated in place — carries order, positions and the saved draft.
 */
(() => {
  "use strict";

  // ── shared contract layer (same shape as util-menu.js 12-140) ────────────

  // ── #6046 콘텐츠 국가 ─────────────────────────────────────────────────
  // 국가는 **출력 언어와 표현**을 고르는 라벨이다(법적 관할·데이터 거주지 아님).
  // kr 은 지시문이 비어 있어 프롬프트가 지금과 문자 단위로 같고, 요청에도 country 를 싣지 않는다.
  const COUNTRY_KEY = "padiem-council-country";
  const COUNTRY_INSTRUCTIONS = Object.freeze({
    kr: "",
    us: "\n\nWrite the entire answer in natural English (US conventions). " +
        "Keep every personal name, date, place and amount exactly as given. " +
        "Do not invent a named member, a real person's activity, or an event that was not provided.",
    uk: "\n\nWrite the entire answer in natural English with British spelling and UK conventions. " +
        "Keep every personal name, date, place and amount exactly as given. " +
        "Do not invent a named member, a real person's activity, or an event that was not provided.",
    fr: "\n\nRédigez toute la réponse en français naturel. " +
        "Conservez exactement les noms, dates, lieux et montants fournis. " +
        "N'inventez ni élu nommé, ni activité, ni événement non fournis.",
  });
  function currentCountry() {
    try {
      const value = (window.localStorage && window.localStorage.getItem(COUNTRY_KEY)) || "";
      return Object.prototype.hasOwnProperty.call(COUNTRY_INSTRUCTIONS, value) ? value : "kr";
    } catch (_) { return "kr"; }
  }
  function countryInstruction(country) {
    return COUNTRY_INSTRUCTIONS[country] || "";
  }

  // ── 생성 실패 문구 ────────────────────────────────────────────────────────
  // Same local copy as util-menu.js (#5783/#6199): a generation failure is
  // said in Korean, and the sentence names what the person can do next. The
  // server's own free-text message is never echoed as if it were a product
  // sentence.
  const GEN_ERROR_COPY = Object.freeze({
    401: "로그인이 필요합니다. 다시 로그인해 주세요.",
    403: "이 계정에서는 할 수 없는 요청입니다. 로그인 상태를 확인해 주세요.",
    429: "요청이 잠시 많습니다. 조금 뒤에 다시 시도해 주세요.",
    500: "만드는 중 문제가 생겼습니다. 잠시 후 다시 시도해 주세요.",
    502: "서버 연결이 잠시 끊겼습니다. 잠시 후 다시 시도해 주세요.",
    503: "서버가 잠시 과부하 상태입니다. 잠시 후 다시 시도해 주세요.",
    504: "서버 응답이 늦어집니다. 잠시 후 다시 시도해 주세요.",
  });
  const GEN_ERROR_FALLBACK = "생성에 실패했습니다. 잠시 후 다시 시도해 주세요.";
  const GEN_OFFLINE_COPY = "인터넷 연결을 확인해 주세요.";
  // #10579 4: '세 글 모두 저장' shows from this many unsaved posts up.
  const SNS_SAVE_ALL_MIN = 2;
  // 임시 완화(2026-11-02 한도 감사): 120초는 긴 생성을 시간으로 죽인다. 근본 해결은 진행 표시 전환.
  const GEN_TIMEOUT_MS = 300000;
  // 261220 B: 축사·SNS·회의 요청 글은 본문만 받는다. 활동집 사실 확인 규칙은 그대로 둔다.
  const DRAFT_ONLY_INSTRUCTION = "본문만 쓴다. 굵게 표시 기호(**)·제목 표시·작성 설명('작성 결과', '남은 일')을 쓰지 않는다.";
  // SNS(제목·본문·해시태그)와 회의 정리(번호 항목)는 구분 형식을 지키므로 기호·설명만 막는다.
  const DRAFT_PLAIN_INSTRUCTION = "굵게 표시 기호(**)와 작성 설명('작성 결과', '남은 일')을 쓰지 않는다.";
  // #10344: 그대로 밖으로 나가는 글이다. 입력에 없는 사실과 AI 가 덧붙이는 말을 막는다.
  const DRAFT_FACTS_INSTRUCTION = "입력한 내용에 없는 단체·사람 이름, 숫자, 날짜, 있었던 일을 지어내지 마세요. 모르는 것은 쓰지 말고 넘어가세요.";
  const SNS_POST_ONLY_INSTRUCTION = "게시글에 올릴 글만 쓰세요. 오늘 날짜나 행사 날짜·요일에 대한 설명, 확인 질문, '참고로'로 시작하는 덧붙임을 쓰지 마세요. 소제목 앞에 ###를 붙이지 마세요."
    + " 제목부터 마지막 해시태그까지 그대로 게시할 내용만 쓰세요. 기호를 빼라는 말, 편집·게시 방법, 작성자에게 보내는 안내나 주석은 앞뒤 어디에도 넣지 마세요.";

  function generationFailureText(error) {
    if (error && error.emptyResult) return "생성 실패: 답을 받지 못했습니다. 다시 시도해 주세요.";
    const known = error && error.status ? GEN_ERROR_COPY[error.status] : null;
    const message = known || (error && error.message === GEN_OFFLINE_COPY ? GEN_OFFLINE_COPY : GEN_ERROR_FALLBACK);
    return "생성 실패: " + message;
  }

  function emptyResult() {
    const error = new Error("empty result");
    error.emptyResult = true;
    return error;
  }

  function streamError(data) {
    const code = data && data.error && typeof data.error.code === "string" ? data.error.code : "";
    const error = new Error(GEN_ERROR_FALLBACK);
    error.code = code;
    if (code === "empty_upstream_answer") error.emptyResult = true;
    return error;
  }

  function parseSseBlock(block) {
    let event = "message";
    const dataLines = [];
    String(block).replace(/\r\n/g, "\n").split("\n").forEach((line) => {
      if (!line || line.startsWith(":")) return;
      const separator = line.indexOf(":");
      const field = separator >= 0 ? line.slice(0, separator) : line;
      let value = separator >= 0 ? line.slice(separator + 1) : "";
      if (value.startsWith(" ")) value = value.slice(1);
      if (field === "event") event = value;
      if (field === "data") dataLines.push(value);
    });
    if (!dataLines.length) return null;
    return { event: event, data: dataLines.join("\n") };
  }

  // #6556 streaming: the answer is painted as it arrives. The same reader
  // refuses a frame that says error, an unfinished stream and an empty answer,
  // so a partial stream is never presented as a complete draft.
  async function readStreamAnswer(res, onDelta) {
    const type = String(res.headers?.get?.("content-type") || "").toLowerCase();
    const streamType = /text\/event-stream|application\/(?:x-)?ndjson/.test(type);
    const ndjson = /application\/(?:x-)?ndjson/.test(type);
    if (!streamType || !res.body || typeof res.body.getReader !== "function") {
      // A server/proxy that answered the stream route with one JSON body is
      // still a complete answer; an empty one is still a failed generation.
      const data = await res.json().catch(() => null);
      if (!data || typeof data.answer !== "string" || !data.answer.trim()) throw emptyResult();
      return data.answer;
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    let answer = "";
    let done = false;
    function consume(text) {
      const frame = ndjson
        ? (text.trim() ? { event: "message", data: text.trim() } : null)
        : parseSseBlock(text);
      if (!frame) return;
      let data = null;
      try { data = JSON.parse(frame.data); } catch (_) { data = null; }
      if (frame.event === "error" || (data && data.error)) throw streamError(data);
      if (data && typeof data.delta === "string") {
        answer += data.delta;
        if (onDelta) onDelta(answer);
      }
      if (frame.event === "done" || (data && data.done === true)) done = true;
    }
    try {
      while (!done) {
        const item = await reader.read();
        if (item.done) break;
        buffer += decoder.decode(item.value, { stream: true });
        const boundary = ndjson ? /\r?\n/ : /\r?\n\r?\n/;
        let match = boundary.exec(buffer);
        while (match) {
          const text = buffer.slice(0, match.index);
          buffer = buffer.slice(match.index + match[0].length);
          consume(text);
          if (done) break;
          match = boundary.exec(buffer);
        }
      }
      buffer += decoder.decode();
      if (!done && buffer.trim()) consume(buffer);
    } finally {
      try { await reader.cancel(); } catch (_) { /* no-op */ }
    }
    if (!done && !answer.trim()) throw emptyResult();
    if (!answer.trim()) throw emptyResult();
    return answer;
  }

  async function apiChat(prompt, util, onDelta) {
    // Same rule as util-menu.js apiChat / app.js selectedProductTier().
    // The util scope (PR #5916 contract) is the request's routing label:
    // it keeps a declared utility out of the shared native-calendar branch
    // (including try_native_calendar_chat's own second classification) and
    // the server refuses unknown scopes before any model call. It grants no
    // identity, tier, entitlement or tool scope and is not an auth input.
    const tier = currentTier();
    const country = currentCountry();
    const content = prompt + countryInstruction(country);
    const payload = { messages: [{ role: "user", content: content }], tier };
    if (util) payload.util = util;
    // util-menu.js waits 120s and then aborts. A stalled upstream must end as
    // one Korean sentence, not as a page that never answers.
    const controller = typeof AbortController === "function" ? new AbortController() : null;
    const timer = controller ? setTimeout(() => controller.abort(), GEN_TIMEOUT_MS) : null;
    try {
      let res;
      try {
        res = await fetch("/api/chat/stream", {
          method: "POST",
          credentials: "include",
          headers: { "Content-Type": "application/json", "Accept": "text/event-stream" },
          body: JSON.stringify(payload),
          ...(controller ? { signal: controller.signal } : {}),
        });
      } catch (_) {
        throw new Error(GEN_OFFLINE_COPY);
      }
      if (!res.ok) {
        const data = await res.json().catch(() => null);
        if (res.status === 401) markSessionLost();
        const error = new Error(GEN_ERROR_COPY[res.status] || GEN_ERROR_FALLBACK);
        error.status = res.status;
        error.code = typeof data?.error?.code === "string" ? data.error.code : "";
        if (error.code === "empty_upstream_answer") error.emptyResult = true;
        throw error;
      }
      return await readStreamAnswer(res, onDelta);
    } finally {
      if (timer !== null) clearTimeout(timer);
    }
  }

  // ── 저장 프로젝트: "의원3종" 하나 ────────────────────────────────────────
  // The three tools share ONE project. A save must never land in whatever
  // project happens to be first: the pinned name is looked up, created once
  // when it is genuinely absent, and remembered. A read that failed is not
  // "there are no projects", so no create follows it.
  const COUNCIL_PROJECT_NAME = "의원3종";

  async function getProjects() {
    let res;
    try { res = await fetch("/api/projects", { credentials: "include" }); } catch (_) { return null; }
    if (!res.ok) return null;
    const data = await res.json().catch(() => null);
    return data && Array.isArray(data.projects) ? data.projects : null;
  }

  const councilProject = (() => {
    let currentPid = null;
    let pending = null;
    async function resolve() {
      const projects = await getProjects();
      if (projects === null) return null;
      const pinned = projects.find((p) => p && p.name === COUNCIL_PROJECT_NAME);
      if (pinned && pinned.id) return pinned.id;
      let res;
      try {
        res = await fetch("/api/projects", {
          method: "POST",
          credentials: "include",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: COUNCIL_PROJECT_NAME }),
        });
      } catch (_) { return null; }
      if (!res.ok) return null;
      const data = await res.json().catch(() => null);
      return data && data.project && data.project.id ? data.project.id : null;
    }
    return {
      get() { return currentPid; },
      ensure() {
        // #10280: 다른 계정으로 로그인된 화면에서는 이어 쓰지 않는다 — 저장·목록 요청을 내지 않는다.
        if (session.otherAccount) { showOtherAccountPanel(); return Promise.resolve(null); }
        if (currentPid) return Promise.resolve(currentPid);
        // One shared promise for all three tools: opening two panels must not
        // race two GETs (or two creates) for the same project.
        if (!pending) {
          pending = resolve().then(
            (pid) => { currentPid = pid || null; if (!pid) pending = null; return pid; },
            () => { pending = null; return null; },
          );
        }
        return pending;
      },
    };
  })();

  // ── 저장 결과: 성공·충돌·실패를 구분한다 ──────────────────────────────────
  // The same shipped contract as util-menu.js (#5731): a stored writing
  // carries the kind its screen saved it as, a name already used by the same
  // kind comes back as 409 with the existing file, and the owner chooses
  // between a new name (default) and an overwrite that keeps the displaced
  // body as a version.
  async function saveProjectFile(pid, name, text, mediaType, docKind) {
    const body = { name: name, media_type: mediaType || "text/plain", text: text };
    if (docKind) body.doc_kind = docKind;
    if (currentCountry() !== "kr") body.country = currentCountry();
    let res;
    try {
      res = await fetch("/api/projects/" + pid + "/files", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
    } catch (_) {
      return { failure: { status: 0 } };
    }
    if (res.status === 409) {
      const body = await res.json().catch(() => null);
      const existing = body && body.error && body.error.existing;
      return existing && existing.id ? { conflict: existing } : { failure: { status: res.status } };
    }
    if (!res.ok) {
      const body = await res.json().catch(() => null);
      const message = body && body.error && typeof body.error.message === "string" ? body.error.message : "";
      const size = res.status === 422 && !!(body && body.error && body.error.code === "project_file_limit");
      return { failure: { status: res.status, size: size, message: message } };
    }
    const data = await res.json().catch(() => null);
    return data && data.file ? { file: data.file } : { failure: { status: res.status } };
  }

  async function overwriteProjectFile(pid, fileId, text, docKind) {
    const body = { text: text };
    if (docKind) body.doc_kind = docKind;
    let res;
    try {
      res = await fetch(
        "/api/projects/" + encodeURIComponent(pid) + "/files/" + encodeURIComponent(fileId),
        {
          method: "PUT",
          credentials: "include",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        },
      );
    } catch (_) {
      return { failure: { status: 0 } };
    }
    if (!res.ok) return { failure: { status: res.status } };
    const data = await res.json().catch(() => null);
    return data && data.file ? { file: data.file, previous: data.previous || null } : { failure: { status: res.status } };
  }

  /** `행사.txt` -> `행사 (2).txt`: the offered default is a NEW file, never a silent overwrite. */
  function nextFreeName(name, taken) {
    const used = new Set((taken || []).map((item) => String(item || "")));
    if (!used.has(name)) return name;
    const stem = name.replace(/\.[^.]+$/, "");
    const ext = (name.match(/\.[^.]+$/) || [""])[0];
    let n = 2;
    while (used.has(stem + " (" + n + ")" + ext)) n += 1;
    return stem + " (" + n + ")" + ext;
  }

  function askSaveChoice(anchor, name, suggested) {
    return new Promise((resolve) => {
      const box = el("div", "council-save-choice");
      box.setAttribute("role", "group");
      box.setAttribute("aria-label", "같은 이름의 글이 이미 있습니다");
      const heading = el("p", "council-save-choice-text", "같은 이름의 글이 이미 있습니다: ");
      const filename = el("span", "council-save-file-name", name);
      filename.setAttribute("title", name);
      heading.appendChild(filename);
      box.appendChild(heading);
      const asNew = el("button", "council-save-as-new", "새 이름으로 저장 (" + suggested + ")");
      asNew.type = "button";
      asNew.setAttribute("title", suggested);
      const overwrite = el("button", "council-save-overwrite", "덮어쓰기 (이전 내용은 버전으로 남김)");
      overwrite.type = "button";
      const cancel = el("button", "council-save-cancel", "취소");
      cancel.type = "button";
      const finish = (choice) => {
        if (box.parentNode) box.parentNode.removeChild(box);
        resolve(choice);
      };
      asNew.addEventListener("click", () => finish("new"));
      overwrite.addEventListener("click", () => finish("overwrite"));
      cancel.addEventListener("click", () => finish(null));
      box.append(asNew, overwrite, cancel);
      // A 409 is waiting for the owner, not writing bytes.
      if (anchor) anchor.textContent = "내 기록에 저장";
      const hostNode = anchor && anchor.parentNode ? anchor.parentNode : anchor;
      if (hostNode && typeof hostNode.appendChild === "function") hostNode.appendChild(box);
      else resolve(null);
    });
  }

  function clearSaveFailure(actions) {
    const hostNode = actions && actions.parentNode;
    const old = hostNode && hostNode.querySelector(".council-save-failure");
    if (old) old.remove();
  }
  function showSaveFailure(notice, actions, failure, retry) {
    const message = saveFailureText(failure);
    // The old notice still carries the contract for module clients, but it is
    // hidden while the visible error belongs directly below the Save action.
    setNotice(notice, message, "error");
    notice.hidden = true;
    clearSaveFailure(actions);
    const box = el("div", "council-tool-notice council-notice-error council-save-failure", message);
    box.dataset.tone = "error";
    box.setAttribute("role", "status");
    const button = el("button", "council-notice-retry", "다시 시도");
    button.type = "button";
    button.addEventListener("click", () => {
      clearSaveFailure(actions);
      retry();
    });
    box.appendChild(button);
    if (actions && actions.parentNode) {
      actions.parentNode.insertBefore(box, actions.nextSibling);
    }
  }

  function saveFailureText(failure) {
    if (!failure) return "저장하지 못했습니다. 잠시 후 다시 시도해 주세요.";
    // #5783: a server sentence about why nothing was stored is shown as-is
    // only when the server actually said one; otherwise the local copy names
    // the concrete condition.
    if (failure.message) return "저장하지 못했습니다: " + failure.message;
    if (failure.status === 401) return "로그인이 필요합니다. 다시 로그인해 주세요.";
    if (failure.status === 403 || failure.status === 404) return "이 글을 저장할 권한이 없습니다.";
    if (failure.size || failure.status === 413) return "파일이 너무 커서 저장하지 못했습니다.";
    return "저장하지 못했습니다. 잠시 후 다시 시도해 주세요.";
  }

  async function saveCouncilText(options) {
    if (!options.pid) return { none: true };
    const first = await saveProjectFile(
      options.pid, options.name, options.text, "text/plain", options.kind,
    );
    if (first.failure) return first;
    if (!first.conflict) { markSaved(); return { file: first.file }; }
    const files = await listProjectFiles(options.pid);
    const suggested = nextFreeName(options.name, files.map((f) => f.name));
    const choice = await askSaveChoice(options.anchor, options.name, suggested);
    if (choice === "overwrite") {
      const replaced = await overwriteProjectFile(options.pid, first.conflict.id, options.text, options.kind);
      if (replaced.failure) return replaced;
      markSaved();
      return { file: replaced.file };
    }
    if (choice === "new") {
      const second = await saveProjectFile(options.pid, suggested, options.text, "text/plain", options.kind);
      if (second.failure) return second;
      markSaved();
      return { file: second.file };
    }
    return { none: true };
  }

  async function listProjectFiles(pid) {
    const res = await fetch("/api/projects/" + pid + "/files", { credentials: "include" });
    if (!res.ok) return [];
    const data = await res.json();
    return (data && data.files) ? data.files : [];
  }

  // #10578: a read that failed is not an empty list. The SNS roster asks this
  // one so a failed read never rewrites the stored composition; every other
  // caller keeps listProjectFiles and its [] fallback.
  async function listProjectFilesOrNull(pid) {
    try {
      const res = await fetch("/api/projects/" + pid + "/files", { credentials: "include" });
      if (!res.ok) return null;
      const data = await res.json().catch(() => null);
      return (data && Array.isArray(data.files)) ? data.files : null;
    } catch (_) { return null; }
  }

  // #8778 A / E: keep the original filename in title/identity while showing
  // a readable manuscript name, update date, and only a genuinely known count.
  // 261220 D: the list date is the browser's local date, not a UTC string cut.
  function localDateStamp(value) {
    const raw = String(value || "").trim();
    if (!raw) return "";
    if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) return raw;
    const parsed = new Date(raw);
    if (Number.isNaN(parsed.getTime())) {
      return /^\d{4}-\d{2}-\d{2}/.test(raw) ? raw.slice(0, 10) : "";
    }
    const pad = (n) => (n < 10 ? "0" + n : String(n));
    return parsed.getFullYear() + "-" + pad(parsed.getMonth() + 1) + "-" + pad(parsed.getDate());
  }

  // 화면 제목은 파일을 찾는 키가 아니다. 읽기와 저장은 원래 id와 이름을 쓴다.
  function savedFileCaptionParts(file) {
    const name = storedName(file);
    const platform = /^SNS_(블로그|페이스북|인스타그램)_/.exec(name)?.[1] || "";
    const stem = name.replace(/\.txt(?=\s*(?:\(\d+\))?$)/i, "");
    let title = stem.replace(/^(?:축사_|회의_|활동집 - |SNS_(?:블로그|페이스북|인스타그램)_)/, "") || stem;
    const stamp = localDateStamp(file.updated_at || file.created_at)
      || ((name.match(/\d{4}-\d{2}-\d{2}/) || [])[0]);
    // #8778 #8788: the date is already displayed separately; do not repeat
    // a matching _YYYY-MM-DD suffix in the visible title. The file name used
    // for reading and saved on the button title attribute stays unchanged.
    if (stamp) {
      title = title.replace(/_(\d{4}-\d{2}-\d{2})(\s*\(\d+\))?$/,
        (suffix, date, number) => date === stamp ? (number || "") : suffix) || title;
    }
    const count = Number(file.content_chars);
    const chars = Number.isFinite(count) && count > 0 ? count + "자" : "";
    return { title, platform, stamp, chars, fullName: name };
  }

  function savedFileCaption(file) {
    const parts = savedFileCaptionParts(file);
    return [parts.title, parts.stamp, parts.chars].filter(Boolean).join(" · ");
  }

  // #10192 3: keep the title, date and count as separate pieces so the 390
  // list can clamp only the title and never split the date.
  function applySavedFileCaption(button, file) {
    const parts = savedFileCaptionParts(file);
    const title = el("span", "council-saved-title", parts.title);
    title.setAttribute("title", parts.fullName || parts.title);
    if (parts.platform) button.appendChild(el("span", "council-saved-platform", parts.platform + " "));
    button.appendChild(title);
    if (parts.stamp || parts.chars) {
      const meta = el("span", "council-saved-meta");
      meta.appendChild(el("span", "council-saved-meta-sep", " · "));
      if (parts.stamp) meta.appendChild(el("span", "council-saved-date", parts.stamp));
      if (parts.stamp && parts.chars) meta.appendChild(el("span", "council-saved-meta-sep", " · "));
      if (parts.chars) meta.appendChild(el("span", "council-saved-count", parts.chars));
      button.appendChild(meta);
    }
    return button;
  }

  // 날짜를 읽을 수 없는 글은 서버 역순의 자리에 두고, 날짜가 있는 자리끼리만
  // 정렬한다. 두 기준을 한 비교 함수에 섞으면 세 글의 순서가 순환할 수 있다.
  function newestSavedFiles(files) {
    const rows = files.map((file) => ({ file, time: Date.parse(file.updated_at || file.created_at) }));
    const dated = rows.filter((row) => Number.isFinite(row.time)).sort((a, b) => b.time - a.time);
    let next = 0;
    return rows.reverse().map((row) => Number.isFinite(row.time) ? dated[next++].file : row.file);
  }

  function addPagedSavedRows(container, list, files, render) {
    const sorted = newestSavedFiles(files);
    let count = 0;
    let more = null;
    const grow = () => {
      const next = sorted.slice(count, count + 10);
      next.forEach((file) => list.appendChild(render(file)));
      count += next.length;
      if (more && more.parentNode) more.parentNode.removeChild(more);
      if (count < sorted.length) {
        more = el("button", "council-saved-more", "더 보기");
        more.type = "button";
        more.addEventListener("click", grow);
        container.appendChild(more);
      }
    };
    grow();
  }

  async function fetchProjectFile(pid, fileId) {
    const res = await fetch("/api/projects/" + pid + "/files/" + encodeURIComponent(fileId), { credentials: "include" });
    if (!res.ok) return null;
    const data = await res.json();
    const content = data && data.file && (data.file.content || data.file.text);
    return typeof content === "string" ? content : null;
  }

  function downloadText(text, filename) {
    const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }

  // 2026-11-01: 한글(HWPX)·워드(DOCX) 내려받기 — 결과 텍스트를 문서 구조로
  // 옮겨 브라우저에서 바로 만든다(static/document-export.js, 서버 왕복 없음).
  // 텍스트 규칙(파일명·내용)은 그대로다.
  let documentExportLoading = null;
  function loadDocumentExport() {
    if (window.PadiemDocumentExport) return Promise.resolve(window.PadiemDocumentExport);
    if (documentExportLoading) return documentExportLoading;
    documentExportLoading = new Promise((resolve, reject) => {
      const head = document.head || document.body;
      const script = document.createElement("script");
      // ?v=<content hash> from the served map; the bare URL stays the fallback.
      // Version the relative string first: reading script.src back is absolute.
      script.src = versionedAsset("./static/document-export.js");
      script.addEventListener("load", () => {
        if (window.PadiemDocumentExport) resolve(window.PadiemDocumentExport);
        else reject(new Error("document-export-unavailable"));
      }, { once: true });
      script.addEventListener("error", () => reject(new Error("document-export-unavailable")), { once: true });
      head.appendChild(script);
    });
    return documentExportLoading;
  }

  function downloadBytes(bytes, filename, mime) {
    const blob = new Blob([bytes], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    // The harness export test reads the payload the anchor would deliver.
    a.__exportBytes = bytes;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }

  function resultExportBlocks(kind, text, meta) {
    // #7575: every download rides the same markdown-to-document conversion in
    // document-export.js. The book keeps its first-line-title contract; the
    // other three results take the title from their form.
    const lib = window.PadiemDocumentExport;
    if (lib && typeof lib.blocksFromText === "function") {
      const blocks = lib.blocksFromText(text, { firstLineTitle: kind === "book", headings: true });
      // 문서 변환기는 '1. '을 소제목보다 번호 목록으로 먼저 읽는다.
      // 정해진 항목과 원래 소제목이던 줄만 복원하고, 일반 번호 목록은 그대로 둔다.
      if (kind === "meeting") {
        const section = /^(?:\d+[.)]\s*)?(?:회의\s*요약|주요\s*논의\s*사항|결정\s*사항|후속\s*업무|미해결\s*사항)\s*[:：]?$/;
        for (const block of blocks) {
          const label = (block.text || "").trim();
          if (label && (section.test(label) || meta?.headings?.has(label))) block.kind = "heading";
        }
      }
      if (kind !== "book" && meta && meta.title && (!blocks.length || blocks[0].kind !== "title")) {
        blocks.unshift({ kind: "title", text: meta.title });
      }
      return blocks;
    }
    return [{ kind: "para", text: String(text || "") }];
  }

  function wireResultDownloads(options) {
    const wire = (format, button) => {
      if (!button) return;
      button.addEventListener("click", async () => {
        const text = options.text();
        if (!text) return;
        let lib;
        try { lib = await loadDocumentExport(); }
        catch (_) { return; }
        const blocks = resultExportBlocks(options.kind, text, { title: options.title(), headings: options.headings });
        const titleBlock = blocks.find((block) => block.kind === "title");
        const docTitle = (titleBlock && titleBlock.text) || options.title() || "문서";
        const bytes = format === "hwpx"
          ? lib.buildHwpx({ title: docTitle, creator: "PADIEM 의원3종", blocks })
          : lib.buildDocx({ title: docTitle, blocks });
        downloadBytes(bytes, options.baseName() + "." + format, lib.MIME[format]);
      });
    };
    wire("hwpx", options.hwpxBtn);
    wire("docx", options.docxBtn);
  }

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }

  // #5728 binary photo upload — the SAME project-file channel as text
  // drafts (original bytes, owner/project scoped). The browser shrinks a big
  // photo BEFORE this call (static/photo-resize.js), so the uploaded bytes
  // keep the picture while staying inside the Worker's decode budget.
  async function uploadProjectImage(pid, blob, name, type) {
    const res = await fetch("/api/projects/" + pid + "/files", {
      method: "POST",
      credentials: "include",
      headers: {
        "Content-Type": "application/octet-stream",
        "X-Padiem-Filename": encodeURIComponent(name),
        "X-Padiem-Media-Type": type || "application/octet-stream",
      },
      body: blob,
    });
    if (!res.ok) return null;
    const data = await res.json().catch(() => null);
    return data && data.file ? data.file : null;
  }

  async function deleteProjectFile(pid, fileId) {
    const res = await fetch("/api/projects/" + pid + "/files/" + encodeURIComponent(fileId), {
      method: "DELETE",
      credentials: "include",
    });
    return res.ok || res.status === 404;
  }

  // #9911: the project-file DELETE only marks the row for the 30-day trash;
  // the same file comes back through the per-file restore route.
  async function restoreProjectFile(pid, fileId) {
    const res = await fetch("/api/projects/" + pid + "/files/" + encodeURIComponent(fileId) + "/restore", {
      method: "POST",
      credentials: "include",
    });
    if (!res.ok) return null;
    const data = await res.json().catch(() => null);
    return data && data.file ? data.file : null;
  }

  // #10578 1: a replaced SNS photo roster is taken out of the trash too. Called
  // only for a file whose name is exactly the roster and whose type is
  // application/json — never for a photo or a saved draft.
  async function deleteProjectFilePermanent(pid, fileId) {
    const gone = await deleteProjectFile(pid, fileId).catch(() => false);
    if (!gone) return false;
    try {
      const res = await fetch(
        "/api/projects/" + encodeURIComponent(pid) + "/files/" + encodeURIComponent(fileId) + "/permanent",
        { method: "DELETE", credentials: "include" },
      );
      return res.ok || res.status === 404;
    } catch (_) { return false; }
  }

  async function fetchOriginalDataUrl(pid, fileId) {
    const res = await fetch("/api/projects/" + pid + "/files/" + encodeURIComponent(fileId) + "/original", {
      credentials: "include",
    });
    if (!res.ok) return null;
    const blob = await res.blob();
    return new Promise((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ""));
      reader.onerror = () => resolve(null);
      reader.readAsDataURL(blob);
    });
  }

  // ── one file-name rule for the four stored document families (#5942) ──────
  // A book is a derived product, not a meeting record, and a draft SNS post is
  // not a speech manuscript. The prefixes below are the ones the Chat util
  // already writes (#5608), so a book saved from either surface lists in both;
  // no new store, table or media type is introduced.
  const BOOK_PREFIX = "활동집 - ";
  const SNS_POST_SUFFIX = "게시글.txt";
  const SNS_ROSTER_NAME = "SNS 사진 구성.json";

  function storedName(file) { return String((file && file.name) || ""); }
  function isStoredBook(file) { return storedName(file).startsWith(BOOK_PREFIX); }
  function isSnsPostFile(file) {
    const name = storedName(file);
    return name.endsWith(SNS_POST_SUFFIX) && !isStoredBook(file);
  }
  function isSnsRosterFile(file) { return storedName(file) === SNS_ROSTER_NAME; }
  /** Plain manuscripts: neither a book, an SNS post draft nor the photo roster. */
  // #6046 — 저장 문서의 국가가 선택 국가와 같은 것만 보인다.
  // 컬럼이 없는 기존 문서는 kr 로 읽어 한국어를 선택한 사용자 화면이 비지 않는다.
  function sameCountry(file) {
    return String((file && file.country) || "kr") === currentCountry();
  }

  function isManuscriptFile(file) {
    const name = storedName(file);
    return name.endsWith(".txt") && !isStoredBook(file) && !isSnsPostFile(file);
  }
  // #5731: a stored writing carries the kind its screen saved it as, so each
  // list asks for its own kind instead of reading every .txt in the project.
  // Documents stored before a kind was recorded keep the name rule above.
  function hasDocKind(file, kind) {
    return String((file && file.doc_kind) || "") === kind;
  }
  // 2026-11-05: the lists show the text drafts only. The 한글/워드 copies that
  // "내 PC에 저장" uploads carry the same doc_kind (so the Chat library can
  // group them), but they are not a second manuscript — they stay in the
  // project and never sit beside the .txt in these lists. A record without a
  // media type (older rows) is read as text.
  function isTextDocument(file) {
    const type = String((file && file.media_type) || "text/plain");
    return type === "text/plain";
  }
  function isSpeechFile(file) {
    return isTextDocument(file)
      && (hasDocKind(file, "speech") || (!(file && file.doc_kind) && isManuscriptFile(file)));
  }
  function isMeetingFile(file) {
    return isTextDocument(file)
      && (hasDocKind(file, "meeting") || (!(file && file.doc_kind) && isManuscriptFile(file)));
  }
  function isBookFile(file) {
    return isTextDocument(file)
      && (hasDocKind(file, "book") || (!(file && file.doc_kind) && isStoredBook(file)));
  }
  /** Strip markdown markers, a leading number and heading words such as
   *  '제목 후보' from the draft's first line. What remains is the title the
   *  writer actually sees; the document title and the file name share it. */
  function bookTitleFromDraft(text) {
    return String(text || "").split("\n", 1)[0].trim()
      .replace(/^#{1,6}\s*/, "")
      .replace(/^[-*+]\s+/, "")
      .replace(/^[0-9]+\.\s*/, "")
      .replace(/^(?:책\s*\/\s*)?(?:활동집\s*)?(?:책\s*)?제목\s*후보\s*[:：]?\s*/i, "")
      .replace(/[\\/:*?"<>|]/g, "")
      .trim();
  }
  // #10201 3: a long generated first line is trimmed to a short title:
  // drop sentence-like boilerplate tails, stop at sentence punctuation, then
  // cap at 30 characters on a word boundary.
  function bookShortTitle(text) {
    let title = fileNamePart(bookTitleFromDraft(text)).replace(/\.*$/, "").trim();
    title = title.replace(/\s*(?:을|를)\s*바탕으로.*$/, "").trim();
    title = title.replace(/\s*에\s*(?:대한|관한).*$/, "").trim();
    title = title.replace(/\s*(?:내용|기록|활동집)?\s*(?:입니다|이다)\.?$/, "").trim();
    title = title.replace(/[.!?。？！].*$/, "").trim();
    if (title.length > 30) {
      title = title.slice(0, 30).trim();
      const cut = title.lastIndexOf(" ");
      if (cut >= 2) title = title.slice(0, cut).trim();
    }
    return title;
  }
  function bookBaseName(text) {
    const safe = bookShortTitle(text).slice(0, 30).trim();
    if (safe.length < 2) {
      const from = document.getElementById("councilBookStart")?.value || "";
      const to = document.getElementById("councilBookEnd")?.value || "";
      return "활동집_" + (from && to ? from + "~" + to : "기간미정") + "_" + todayStamp();
    }
    return BOOK_PREFIX + safe;
  }
  function bookFileName(text) {
    return bookBaseName(text) + ".txt";
  }

  // ── 한 줄 안내와 결과 상자 ────────────────────────────────────────────────
  // "생성 중"과 실패 문구는 결과 본문이 아니라 그 위의 안내줄에 산다. A failure
  // therefore never looks like a draft, and the save button is disabled while
  // the line is not a success.
  function noticeLine(id) {
    const line = el("p", "council-tool-notice");
    line.id = id;
    line.hidden = true;
    line.setAttribute("role", "status");
    line.setAttribute("aria-live", "polite");
    return line;
  }
  // #7575: unfinished results must survive an accidental reload, and the
  // visitor must see that generation actually finished.
  let councilUnsaved = false;
  function markUnsaved() { councilUnsaved = true; }
  function markSaved() { councilUnsaved = false; }
  function finishGeneration(line, result) {
    markUnsaved();
    if (line) setNotice(line, "초안이 준비됐습니다", "success");
    if (result && typeof result.scrollIntoView === "function" && window.innerWidth && window.innerWidth <= 768) {
      try { result.scrollIntoView({ block: "start" }); } catch (_) {}
    }
  }

  function markRequiredFields() {
    document.querySelectorAll(".council-form label").forEach((label) => {
      const input = label.querySelector("input[required], textarea[required], select[required]");
      if (!input) return;
      const old = label.querySelector(".council-required");
      if (old) old.remove();
      // The label is a grid: a bare text node, the input and the marker would each
      // become their own row. Wrap the label text and the marker in one inline item
      // so "(필수)" sits on the same line as the label, above the input.
      const textNodes = Array.from(label.childNodes)
        .filter((node) => node.nodeType === 3 && node.textContent.trim());
      const words = textNodes.map((node) => node.textContent.trim()).join(" ");
      if (!words) return;
      textNodes.forEach((node) => node.remove());
      const wrap = el("span", "council-label-text", words + " ");
      wrap.appendChild(el("span", "council-required", "(필수)"));
      label.insertBefore(wrap, input);
    });
  }

  // #10262 3: 빈 필수 칸을 비우고 생성을 누르면 브라우저 말풍선 대신 그 칸
  // 바로 아래에 '행사명을 적어 주세요.' 같은 안내를 보인다. 첫 빈 칸으로
  // 초점을 옮기고 aria-invalid·aria-describedby 로 잇는다. 글을 쓰면 사라진다.
  function owningForm(node) {
    let cur = node;
    while (cur && cur.tagName !== "FORM") cur = cur.parentNode;
    return cur || null;
  }
  function requiredHintId(input) {
    const form = owningForm(input);
    const owner = (form && form.id) || "council";
    return owner + "-" + (input.name || "required") + "-required-hint";
  }
  function koreanObjectParticle(word) {
    const value = String(word || "").trim();
    const code = value ? value.charCodeAt(value.length - 1) : 0;
    if (code >= 0xAC00 && code <= 0xD7A3) return (code - 0xAC00) % 28 ? "을" : "를";
    return "을";
  }
  function requiredFieldLabel(input) {
    let node = input;
    while (node && node.tagName !== "LABEL") node = node.parentNode;
    if (!node) return "";
    const words = node.querySelector(".council-label-text");
    const raw = words ? words.textContent : node.textContent;
    return String(raw || "").replace(/\(필수\)/g, " ").replace(/\s+/g, " ").trim();
  }
  function setRequiredHint(input) {
    if (!owningForm(input)) return;
    const id = requiredHintId(input);
    let hint = document.getElementById(id);
    if (!hint) {
      const name = requiredFieldLabel(input) || "내용";
      hint = el("span", "council-required-hint", name + koreanObjectParticle(name) + " 적어 주세요.");
      hint.id = id;
      let label = input;
      while (label && label.tagName !== "LABEL") label = label.parentNode;
      if (label && typeof label.appendChild === "function") label.appendChild(hint);
      else if (input.parentNode) input.parentNode.appendChild(hint);
    }
    input.setAttribute("aria-invalid", "true");
    const ids = String(input.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean);
    if (ids.indexOf(id) < 0) ids.push(id);
    input.setAttribute("aria-describedby", ids.join(" "));
  }
  function clearRequiredHint(input) {
    const id = requiredHintId(input);
    const hint = document.getElementById(id);
    if (hint && hint.parentNode) hint.parentNode.removeChild(hint);
    if (typeof input.removeAttribute === "function") input.removeAttribute("aria-invalid");
    else input.setAttribute("aria-invalid", "false");
    const ids = String(input.getAttribute("aria-describedby") || "").split(/\s+/).filter((x) => x && x !== id);
    if (ids.length) input.setAttribute("aria-describedby", ids.join(" "));
    else if (typeof input.removeAttribute === "function") input.removeAttribute("aria-describedby");
    else input.setAttribute("aria-describedby", "");
  }
  /** 폼 하나에 안내를 붙이고, 제출 전에 부를 검사 함수를 돌려준다. */
  function attachRequiredGuidance(form) {
    form.setAttribute("novalidate", "");
    form.addEventListener("input", (event) => {
      const field = event && event.target;
      if (!field || !field.getAttribute) return;
      if (field.getAttribute("aria-invalid") !== "true") return;
      if (String(field.value || "").trim()) clearRequiredHint(field);
    });
    return function checkRequiredFields() {
      const fields = Array.from(form.querySelectorAll("[required]"));
      const missing = [];
      fields.forEach((field) => {
        const marked = field.getAttribute("aria-invalid") === "true";
        if (String(field.value || "").trim()) {
          if (marked) clearRequiredHint(field);
        } else {
          missing.push(field);
        }
      });
      missing.forEach((field) => setRequiredHint(field));
      if (missing.length) {
        if (typeof missing[0].focus === "function") missing[0].focus();
        return false;
      }
      return true;
    };
  }

  function autoGrowResult(field) {
    if (!field || typeof field.style === "undefined") return;
    const grow = () => {
      field.style.height = "auto";
      field.style.height = Math.max(96, field.scrollHeight || 0) + "px";
    };
    field.addEventListener("input", grow);
    field.__growResult = grow;
    grow();
    return grow;
  }

  /** Assign generated/restored text and immediately resize its result box. */
  function setResultValue(field, text) {
    field.value = text;
    const grow = field.__growResult;
    if (typeof grow === "function") {
      grow();
      // The result panel may still be hidden at this instant (a saved draft
      // being opened, the first stream chunk). Re-measure once it is laid out.
      if (typeof requestAnimationFrame === "function") requestAnimationFrame(grow);
      else setTimeout(grow, 0);
    }
    return field.value;
  }

  function setNotice(line, text, tone) {
    if (!line) return;
    line.textContent = text || "";
    line.hidden = !text;
    if (text && tone) line.dataset.tone = tone;
    else if (line.dataset) delete line.dataset.tone;
    if (line.classList) {
      line.classList.remove("council-notice-busy", "council-notice-success",
                            "council-notice-error", "council-notice-info");
      if (text && tone && ["busy", "success", "error", "info"].includes(tone)) {
        line.classList.add("council-notice-" + tone);
      }
    }
  }
  function showInlineNotice(line, text, tone) {
    setNotice(line, text, tone);
    if (text) line.scrollIntoView?.({ block: "nearest" });
  }
  // 탭 순서와 보이는 순서를 함께 바꾼다. 입력한 값과 열림 상태는 같은 노드에 둔다.
  function positionReference(form, reference, actions) {
    if (typeof window.matchMedia !== "function") return;
    const phone = window.matchMedia("(max-width: 620px)");
    function place() {
      const before = phone.matches ? actions : form.firstElementChild;
      if (before === reference || reference.nextElementSibling === before) return;
      const focused = reference.contains(document.activeElement) ? document.activeElement : null;
      form.insertBefore(reference, before);
      if (focused) focused.focus({ preventScroll: true });
    }
    place();
    phone.addEventListener("change", place);
  }

  function showSavedName(line, file) {
    const name = savedFileCaptionParts(file).title;
    showInlineNotice(line, "내 기록에 저장했습니다 — " + name, "success");
  }
  function beginGeneration(button) {
    const original = button.textContent;
    button.textContent = "생성 중…";
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    button.classList.add("council-generating");
    const spin = el("span", "council-loading-spinner");
    spin.setAttribute("aria-hidden", "true");
    button.appendChild(spin);
    return original;
  }
  function endGeneration(button, original) {
    button.textContent = original;
    button.disabled = false;
    button.setAttribute("aria-busy", "false");
    button.classList.remove("council-generating");
  }
  // 261220 B: keep the draft body intact; strip only paired ** markers and a
  // trailing 작성 결과/남은 일 explanation paragraph (never middle body text).
  function cleanCouncilDraft(text) {
    let value = String(text == null ? "" : text).replace(/\r\n?/g, "\n");
    value = value.replace(/\*\*([\s\S]*?)\*\*/g, "$1");
    let end = value.replace(/\s+$/, "");
    let removedRemaining = false;
    for (;;) {
      const separator = /\n[ \t]*\n/g;
      let match = null;
      let last = null;
      while ((match = separator.exec(end))) last = match;
      if (!last) break;
      const paragraph = end.slice(last.index + last[0].length).replace(/^\s+/, "");
      const startsResult = paragraph.startsWith("작성 결과");
      const startsRemaining = paragraph.startsWith("남은 일");
      if (!startsResult && !startsRemaining) break;
      if (startsRemaining && removedRemaining) break;
      const head = end.slice(0, last.index).replace(/\s+$/, "");
      if (!head.trim()) break;
      end = head;
      if (startsResult) break;
      removedRemaining = true;
    }
    return end;
  }
  // #10578 2: 그래도 남는 '제목'·'본문'·'해시태그' 표시줄은 결과에서 뺀다. 줄 전체가
  // 그 말 하나(뒤에 : 가 붙은 것 포함)뿐인 줄만 빼고, 문장 안의 같은 말은 그대로 둔다.
  function cleanSnsDraft(text) {
    const lines = cleanCouncilDraft(text).split("\n");
    const kept = [];
    let blank = 0;
    lines.forEach((line) => {
      if (/^[ \t]*(?:제목|본문|해시태그)[ \t]*[:：]?[ \t]*$/.test(line)) return;
      if (!line.trim()) {
        blank += 1;
        if (blank > 1) return;
      } else { blank = 0; }
      kept.push(line);
    });
    return kept.join("\n").replace(/^\n+/, "").replace(/\s+$/, "");
  }
  function cleanMeetingDraft(text, headings) {
    headings.clear();
    return cleanCouncilDraft(text)
      .replace(/^[ \t]*#{1,6}(?:[ \t]+|(?=\d+[.)]))(.*)$/gm, (_, title) => {
        headings.add(title.trim());
        return title;
      })
      .replace(/^([ \t]*)[-*][ \t]+/gm, "$1· ");
  }
  // #10192 2: activity-book display cleanup. Only display markers are removed;
  // the prose itself is untouched. Applied before and after the fact-check pass.
  function cleanBookDraft(text) {
    let value = String(text == null ? "" : text).replace(/\r\n?/g, "\n");
    value = value.replace(/\*\*([\s\S]*?)\*\*/g, "$1");
    const lines = value.split("\n")
      .filter((line) => !/^[ \t]*---[ \t]*$/.test(line))
      .map((line) => {
        let next = line.replace(/^[ \t]*#{1,6}[ \t]*/, "");
        next = next.replace(/^([ \t]*)[*-][ \t]+/, "$1· ");
        // #10246 1: 같은 줄 안 홑별표 기울임 *글* 은 별표만 지운다. 곱하기
        // (3*4*5 처럼 숫자만 사이에 둔 별표)와 짝 없는 별표는 그대로 둔다.
        next = next.replace(/\*([^\s*](?:[^*\n]*[^\s*])?)\*/g, (whole, inner) => (
          /^\d[\d.,]*$/.test(inner) ? whole : inner
        ));
        return next;
      });
    return lines.join("\n");
  }
  // #10344 1: 본문과 확인할 곳을 나눈다. "[확인할 곳]" 줄 아래는 모두 확인 글이 되고,
  // 본문에 남은 "근거 기록: …" 줄과 줄 끝 "(근거: …)" 는 본문에서 빼 확인 글로 옮긴다
  // (같은 이름은 한 번만). 그 밖의 괄호와 문장은 건드리지 않는다.
  const BOOK_CHECK_MARK = "[확인할 곳]";
  const BOOK_NOTE_LINE = /^\s*(?:\d+\.\s*|[·•*-]\s*)?근거 기록\s*[:：]\s*(.*)$/;
  // 저장 이름에 붙는 " (2)" 처럼 한 겹 안쪽 괄호가 있는 기록 이름까지 읽는다.
  // 예전 활동집은 장 끝을 "근거: 이름.txt" 로 적었다. 기록 파일 이름이 있을 때만 옮긴다.
  const BOOK_NOTE_OLD_LINE = /^\s*(?:[·•*-]\s*)?근거\s*[:：]\s*(.*\.txt.*)$/;
  const BOOK_NOTE_END = /\s*\(근거\s*[:：]\s*((?:[^()]|\([^()]*\))*)\)([.。]?)\s*$/;
  // 대괄호를 빼고 "확인할 곳:" 만 한 줄로 써도 같은 표시로 읽는다.
  const BOOK_MARK_LINE = /^\s*(?:\[확인할 곳\]|확인할 곳\s*[:：]?\s*$)/;
  function splitBookDraft(text) {
    const lines = cleanBookDraft(text).split("\n");
    const mark = lines.findIndex((line) => BOOK_MARK_LINE.test(line));
    const bodyLines = mark < 0 ? lines.slice() : lines.slice(0, mark);
    const checks = [];
    if (mark >= 0) {
      const first = lines[mark].replace(BOOK_MARK_LINE, "").trim();
      if (first) checks.push(first);
      lines.slice(mark + 1).forEach((line) => { if (line.trim()) checks.push(line.trim()); });
    } else {
      // A stream that stops inside the marker ("[확") is not body text yet.
      const last = bodyLines.length ? bodyLines[bodyLines.length - 1].trim() : "";
      if (last && last.charAt(0) === "[" && BOOK_CHECK_MARK.indexOf(last) === 0) bodyLines.pop();
    }
    const names = [];
    const addNames = (text) => {
      text.split(/\s*,\s*/).forEach((name) => {
        const value = name.trim();
        if (value && names.indexOf(value) < 0) names.push(value);
      });
    };
    const kept = [];
    bodyLines.forEach((line) => {
      const note = BOOK_NOTE_LINE.exec(line) || BOOK_NOTE_OLD_LINE.exec(line);
      if (note) { addNames(note[1]); return; }
      const end = BOOK_NOTE_END.exec(line);
      if (end) { addNames(end[1]); kept.push(line.slice(0, end.index) + end[2]); return; }
      kept.push(line);
    });
    while (kept.length && !kept[kept.length - 1].trim()) kept.pop();
    while (kept.length && !kept[0].trim()) kept.shift();
    const notes = checks.slice();
    const listed = notes.join("\n");
    const missing = names.filter((name) => listed.indexOf(name) < 0);
    if (missing.length) notes.push("근거 기록: " + missing.join(", "));
    return { body: kept.join("\n").replace(/\s+$/, ""), notes: notes };
  }
  // #10344 1: 대조한 답을 첫 초안과 합친다. '고친 곳: N' 은 [확인할 곳] 앞에 와도 본문에
  // 남기지 않고, 대조 답에 확인 글이 없으면 첫 초안의 것을, 본문이 비면 첫 초안을 쓴다.
  function mergeBookCheck(first, checked) {
    let count = 0;
    const text = String(checked == null ? "" : checked).replace(/\r\n?/g, "\n").split("\n").filter((line) => {
      const hit = /^[\s*]*고친\s*곳\s*[:：]\s*(\d+)\s*곳?[\s*.]*$/.exec(line);
      if (hit) count = Number(hit[1]);
      return !hit;
    }).join("\n");
    const second = splitBookDraft(text);
    if (!second.body) return { body: first.body, notes: first.notes, count: 0 };
    return { body: second.body, notes: second.notes.length ? second.notes : first.notes, count };
  }
  // #10641: 활동집 '고친 곳 보기' — AI 를 다시 부르지 않고, 첫 초안(first.body)과
  // 대조한 글(final.body)을 화면에서 문장 단위로 맞춘다. 여기서는 읽기만 한다.
  const BOOK_SENTENCE_END = ".!?。！？";
  // 목록 기호만 다른 글은 달라진 것으로 세지 않는다. "3.5도"처럼 숫자 사이의 점은
  // 목록 기호가 아니므로 기호 뒤에 빈칸(또는 줄 끝)이 있을 때만 떼어 낸다.
  function bookStripListMarker(text) {
    let value = String(text == null ? "" : text);
    let before;
    do {
      before = value;
      value = value.replace(/^(?:[-*•·‣–—]+|[0-9]{1,2}[.)‥]|[①-⑳])[\s\u3000]+/, "");
      value = value.replace(/^(?:[-*•·‣–—]+|[0-9]{1,2}[.)‥]|[①-⑳])$/, "");
    } while (value !== before);
    return value;
  }
  // 문장을 견줄 때 쓰는 열쇠 — 줄바꿈·앞뒤 빈칸·목록 기호를 없앤 글.
  function bookCompareKey(text) {
    return bookStripListMarker(String(text == null ? "" : text).replace(/\s+/g, " ").trim())
      .replace(/\s+/g, " ").trim();
  }
  // 마침표로만 나누면 "3.5도" 와 "2027. 1. 5." 가 잘린다. 숫자 사이의 점은 문장 끝이 아니다.
  function bookNumericDot(text, index) {
    const before = text.charAt(index - 1);
    const after = text.charAt(index + 1);
    if (/[0-9]/.test(after)) return true;
    if (!/[0-9]/.test(before)) return false;
    let next = index + 1;
    while (next < text.length && /\s/.test(text.charAt(next))) next += 1;
    return next < text.length && /[0-9]/.test(text.charAt(next));
  }
  // "2027. 1. 5." 처럼 날짜를 적은 점은 문장 끝이 아니다.
  const BOOK_DATE_DOT = /(?:^|[^0-9])[0-9]{4}\.[\s\u3000]*[0-9]{1,2}\.[\s\u3000]*[0-9]{1,2}\.$/;
  function splitBookSentences(text) {
    const out = [];
    String(text == null ? "" : text).replace(/\r\n?/g, "\n").split("\n").forEach((line) => {
      const value = bookStripListMarker(line.trim()).trim();
      if (!value) return;
      let start = 0;
      let index = 0;
      while (index < value.length) {
        const ch = value.charAt(index);
        if (BOOK_SENTENCE_END.indexOf(ch) < 0) { index += 1; continue; }
        if (ch === "." && (bookNumericDot(value, index)
            || BOOK_DATE_DOT.test(value.slice(start, index + 1)))) { index += 1; continue; }
        let end = index + 1;
        while (end < value.length && BOOK_SENTENCE_END.indexOf(value.charAt(end)) >= 0) end += 1;
        const piece = value.slice(start, end).trim();
        if (piece) out.push(piece);
        start = end;
        index = end;
      }
      const tail = value.slice(start).trim();
      if (tail) out.push(tail);
    });
    return out;
  }
  // 두 글의 문장을 맞세운다. 같은 문장(자리까지 같은 것)은 빼고, 남은 것끼리
  // 자리 순서대로 짝지어 '바뀐 문장'을, 한쪽에만 남은 것을 '뺀 문장'/'더한 문장'으로
  // 만든다. 자리만 옮긴 문장은 양쪽에서 함께 걷어 낸다.
  function bookChangeList(beforeText, afterText) {
    const before = splitBookSentences(beforeText);
    const after = splitBookSentences(afterText);
    const beforeKeys = before.map(bookCompareKey);
    const afterKeys = after.map(bookCompareKey);
    const n = before.length;
    const m = after.length;
    const anchors = [[-1, -1]];
    if (n && m && n * m <= 400000) {
      const width = m + 1;
      const table = new Uint32Array((n + 1) * width);
      for (let i = n - 1; i >= 0; i -= 1) {
        for (let j = m - 1; j >= 0; j -= 1) {
          table[i * width + j] = beforeKeys[i] === afterKeys[j]
            ? table[(i + 1) * width + j + 1] + 1
            : Math.max(table[(i + 1) * width + j], table[i * width + j + 1]);
        }
      }
      let i = 0;
      let j = 0;
      while (i < n && j < m) {
        if (beforeKeys[i] === afterKeys[j]) { anchors.push([i, j]); i += 1; j += 1; continue; }
        if (table[(i + 1) * width + j] >= table[i * width + j + 1]) i += 1;
        else j += 1;
      }
    }
    anchors.push([n, m]);
    // 자리까지 같은 문장을 먼저 걷어 내고, 남은 문장 중 양쪽에 같은 것이 있으면
    // 자리만 옮긴 문장이다 — 뺀 것도 더한 것도 아니므로 함께 걷어 낸다.
    const anchoredA = new Set();
    const anchoredB = new Set();
    for (let r = 1; r < anchors.length - 1; r += 1) {
      anchoredA.add(anchors[r][0]);
      anchoredB.add(anchors[r][1]);
    }
    const movedA = new Set();
    const movedB = new Set();
    {
      const pool = new Map();
      for (let k = 0; k < m; k += 1) {
        if (anchoredB.has(k)) continue;
        const key = afterKeys[k];
        pool.set(key, (pool.get(key) || 0) + 1);
      }
      for (let k = 0; k < n; k += 1) {
        if (anchoredA.has(k)) continue;
        const key = beforeKeys[k];
        const count = pool.get(key) || 0;
        if (count > 0) { pool.set(key, count - 1); movedA.add(k); }
      }
      const poolA = new Map();
      for (let k = 0; k < n; k += 1) {
        if (anchoredA.has(k)) continue;
        const key = beforeKeys[k];
        poolA.set(key, (poolA.get(key) || 0) + 1);
      }
      for (let k = 0; k < m; k += 1) {
        if (anchoredB.has(k)) continue;
        const key = afterKeys[k];
        const count = poolA.get(key) || 0;
        if (count > 0) { poolA.set(key, count - 1); movedB.add(k); }
      }
    }
    const items = [];
    for (let r = 0; r < anchors.length - 1; r += 1) {
      const lo = anchors[r];
      const hi = anchors[r + 1];
      const keepA = [];
      const keepB = [];
      for (let k = lo[0] + 1; k < hi[0]; k += 1) {
        if (!anchoredA.has(k) && !movedA.has(k)) keepA.push(k);
      }
      for (let k = lo[1] + 1; k < hi[1]; k += 1) {
        if (!anchoredB.has(k) && !movedB.has(k)) keepB.push(k);
      }
      const pairs = Math.min(keepA.length, keepB.length);
      for (let k = 0; k < pairs; k += 1) {
        items.push({ kind: "changed", before: before[keepA[k]], after: after[keepB[k]] });
      }
      for (let k = pairs; k < keepA.length; k += 1) {
        items.push({ kind: "removed", before: before[keepA[k]] });
      }
      for (let k = pairs; k < keepB.length; k += 1) {
        items.push({ kind: "added", after: after[keepB[k]] });
      }
    }
    return items;
  }
  // 261220 C: the submit button and notice line tick together every second as
  // '생성 중… N초' and stop as soon as generation ends.
  function setGeneratingLabel(button, label) {
    const spin = button.querySelector ? button.querySelector(".council-loading-spinner") : null;
    button.textContent = label;
    if (spin && spin.parentNode !== button) button.appendChild(spin);
  }
  function startGenerationClock(button, line) {
    const startedAt = Date.now();
    let stopped = false;
    const tick = () => {
      if (stopped) return;
      const seconds = Math.max(0, Math.floor((Date.now() - startedAt) / 1000));
      const label = "생성 중… " + seconds + "초";
      setGeneratingLabel(button, label);
      setNotice(line, label, "busy");
    };
    tick();
    const id = typeof setInterval === "function" ? setInterval(tick, 1000) : null;
    return function stopGenerationClock() {
      if (stopped) return;
      stopped = true;
      if (id !== null && typeof clearInterval === "function") clearInterval(id);
    };
  }
  // #10262 5: 입력과 무관한 결과 알림 — 생성이 끝난 뒤 결과 글 바로 위에 보인다.
  // 저장·복사·내려받기는 막지 않고, 알림 문구는 결과 글이나 파일에 들어가지 않는다.
  // 비교 기준(생성 당시의 입력 낱말)은 생성할 때 고정하고, 화면 글을 고쳐 낱말이
  // 들어오면 알림을 거둔다.
  const OFFTOPIC_NOTICE_TEXT = "입력한 내용과 다른 글일 수 있습니다. 확인한 뒤 써 주세요.";
  function topicWords(value, minLength) {
    const words = [];
    String(value || "").split(/\s+/).forEach((word) => {
      const token = word.replace(/\s+/g, "");
      if (token.length >= minLength) words.push(token);
    });
    return words;
  }
  /** 축사·SNS: 행사명 낱말(두 글자 이상). 그런 낱말이 없으면 행사명 전체. */
  function eventTopicWords(value) {
    const words = topicWords(value, 2);
    if (words.length) return Array.from(new Set(words));
    const whole = String(value || "").replace(/\s+/g, "");
    return whole ? [whole] : [];
  }
  /** 회의정리: 회의명·회의 내용의 낱말(세 글자 이상). 없으면 빈 목록(알리지 않음). */
  function meetingTopicWords(title, content) {
    return Array.from(new Set(topicWords(title, 3).concat(topicWords(content, 3))));
  }
  function resultMissesTopic(text, words) {
    const list = Array.isArray(words) ? words.filter(Boolean) : [];
    if (!list.length) return false;
    const flat = String(text || "").replace(/\s+/g, "");
    if (!flat) return false;
    return !list.some((word) => flat.indexOf(word) >= 0);
  }
  function setOfftopicNotice(notice, visible) {
    if (notice) notice.hidden = !visible;
  }
  function createOfftopicWatch(notice, output) {
    let words = [];
    const refresh = () => setOfftopicNotice(notice, resultMissesTopic(output.value, words));
    if (output && typeof output.addEventListener === "function") output.addEventListener("input", refresh);
    return {
      snapshot(list) { words = Array.isArray(list) ? list : []; setOfftopicNotice(notice, false); },
      evaluate() { refresh(); },
      clear() { words = []; setOfftopicNotice(notice, false); },
    };
  }

  // 복사(주 버튼)·저장·다운로드는 모두 결과 본문 바로 아래 한 줄이다.
  function resultPanel(options) {
    const result = el("div", "council-result");
    result.id = options.id;
    result.hidden = true;
    const heading = options.titleNode || (options.title ? el("h3", null, options.title) : null);
    if (heading) result.appendChild(heading);
    // 결과 글 바로 위 알림 자리(기본은 숨김). 색만 아니라 문장으로 알린다.
    const offtopic = el("p", "council-offtopic-notice", OFFTOPIC_NOTICE_TEXT);
    offtopic.id = options.id + "Offtopic";
    offtopic.hidden = true;
    offtopic.setAttribute("role", "status");
    result.appendChild(offtopic);
    const output = document.createElement("textarea");
    output.id = options.outputId;
    output.rows = Math.min(options.rows || 3, 3);
    result.appendChild(output);
    autoGrowResult(output);
    // The SNS preview sits between the draft and its action row.
    if (options.afterOutput) result.appendChild(options.afterOutput);
    const actions = el("div", "council-actions");
    const copyBtn = el("button", "council-primary", "복사");
    copyBtn.type = "button";
    copyBtn.id = options.copyId;
    const saveBtn = el("button", "council-save", options.saveLabel || "내 기록에 저장");
    saveBtn.type = "button";
    saveBtn.id = options.saveId;
    // [한글(HWPX)] [워드(DOCX)] [텍스트] — 2026-11-01부터 세 가지.
    const dlHwpxBtn = el("button", null, "한글(HWPX)");
    dlHwpxBtn.type = "button";
    dlHwpxBtn.id = options.downloadHwpxId;
    dlHwpxBtn.setAttribute("aria-label", "한글(HWPX) 파일로 내려받기");
    const dlDocxBtn = el("button", null, "워드(DOCX)");
    dlDocxBtn.type = "button";
    dlDocxBtn.id = options.downloadDocxId;
    dlDocxBtn.setAttribute("aria-label", "워드(DOCX) 파일로 내려받기");
    const dlBtn = el("button", null, "텍스트");
    dlBtn.type = "button";
    dlBtn.id = options.downloadId;
    // #5895: the same draft can go to the owner's own PC, through the shared
    // file-exchange dialog. It always offers a NEW dated name.
    const pcSaveBtn = el("button", null, PC_REF_COPY.save);
    pcSaveBtn.type = "button";
    pcSaveBtn.id = options.pcSaveId;
    actions.append(copyBtn, saveBtn, dlHwpxBtn, dlDocxBtn, dlBtn, pcSaveBtn);
    actions.querySelectorAll("button").forEach((button) => button.classList.add("council-result-action"));
    result.appendChild(actions);
    return { result, output, copyBtn, saveBtn, dlHwpxBtn, dlDocxBtn, dlBtn, pcSaveBtn, actions, offtopic };
  }

  function wireCopy(button, output) {
    button.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(output.value);
        button.textContent = "복사됨";
        setTimeout(() => { button.textContent = "복사"; }, 1500);
      } catch (_) { /* clipboard refusal leaves the draft editable */ }
    });
  }

  // ── 파일 이름과 사진 줄이기 ─────────────────────────────────────────────
  function fileNamePart(value) {
    return String(value || "").replace(/[\\/:*?"<>|]/g, "").replace(/\s+/g, " ").trim();
  }
  // #10201 3: a reopened manuscript keeps its stored file name for downloads
  // with only the extension swapped.
  function stripFileExtension(name) {
    return String(name || "").replace(/\.[^./\\]+$/, "");
  }
  function todayStamp() {
    const now = new Date();
    const pad = (n) => (n < 10 ? "0" + n : String(n));
    return now.getFullYear() + "-" + pad(now.getMonth() + 1) + "-" + pad(now.getDate());
  }
  /** 축사_행사명_날짜 — the event and date the form already carries. The
   *  download buttons append the extension; .txt keeps the original rule. */
  function speechBaseName(form) {
    const d = new FormData(form);
    const event = fileNamePart(d.get("event")) || "행사";
    const date = String(d.get("date") || "").trim() || todayStamp();
    return "축사_" + event + "_" + date;
  }
  function speechFileName(form) {
    return speechBaseName(form) + ".txt";
  }
  /** #10262 1: 목록에서 다시 연 원고의 문서 제목은 저장된 파일 이름에서 온다.
   *  축사_<행사명>_<날짜>.txt → 행사명. 그 꼴이 아니면 확장자를 뺀 이름. */
  function speechTitleFromStoredName(name) {
    const stem = stripFileExtension(String(name || ""));
    const match = /^축사_(.+)_\d{4}-\d{2}-\d{2}(?: \(\d+\))?$/.exec(stem);
    return String(match ? match[1] : stem).trim();
  }

  // #5728: the browser does the shrinking (static/photo-resize.js in THIS app
  // carries the Worker CPU reason). Loaded on first big photo, so a page that
  // never adds one touches no extra script.
  let photoResizeLoading = null;
  function loadPhotoResize() {
    if (window.PadiemPhotoResize) return Promise.resolve(window.PadiemPhotoResize);
    if (photoResizeLoading) return photoResizeLoading;
    photoResizeLoading = new Promise((resolve, reject) => {
      const head = document.head || document.body;
      const script = document.createElement("script");
      // ?v=<content hash> from the served map; the bare URL stays the fallback.
      // Version the relative string first: reading script.src back is absolute.
      script.src = versionedAsset("./static/photo-resize.js");
      script.addEventListener("load", () => {
        if (window.PadiemPhotoResize) resolve(window.PadiemPhotoResize);
        else reject(new Error("photo-resize-unavailable"));
      }, { once: true });
      script.addEventListener("error", () => reject(new Error("photo-resize-unavailable")), { once: true });
      head.appendChild(script);
    });
    return photoResizeLoading;
  }

  function dataUrlToBlob(dataUrl) {
    const comma = String(dataUrl || "").indexOf(",");
    if (comma < 0) return null;
    const head = dataUrl.slice(0, comma);
    const body = dataUrl.slice(comma + 1);
    const isBase64 = head.indexOf(";base64") >= 0;
    const mime = (head.match(/^data:([^;,]+)/) || [])[1] || "image/jpeg";
    try {
      if (!isBase64) return new Blob([decodeURIComponent(body)], { type: mime });
      const binary = atob(body);
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
      return new Blob([bytes], { type: mime });
    } catch (_error) {
      return null;
    }
  }

  // ── 내 PC 연결: 예전 글 가져오기 · 내 PC에 저장 (#5895) ───────────────────
  // The independent app keeps the same PC file exchange the Chat util uses:
  // the same pairing read, the same reference read, the same shared dialog and
  // the same save contract. No second connector, no second pairing screen.
  const COMPUTER_CONNECT_HREF = "/#padiem-connectors";
  const PC_REF_COPY = Object.freeze({
    pick: "내 PC에서 예전 글 가져오기",
    again: "내 PC에서 더 가져오기",
    remove: "빼기",
    preview: "가져온 글",
    unavailable: "PC 파일 창을 열지 못했습니다. 잠시 후 다시 시도해 주세요.",
    unreadable: "이 파일은 참고 글로 읽지 못했어요. 글자가 들어 있는 문서를 골라 주세요.",
    // #6598의 구형 .hwp 안내(사유 코드 legacy_hwp_unsupported와 같은 문장).
    // 구형 .hwp는 어느 경로로도 읽지 않고 곧바로 이 안내로 거절한다 — 거절
    // 이유가 아니라 다음에 할 일(HWPX로 저장)을 말한다. 2026-11-05: #6630
    // 통합 때 같은 키가 한 번 더 들어가 이 문장이 "아직 지원하지 않습니다"에
    // 덮였던 것을 되돌렸다. 키는 하나만 둔다.
    hwpLegacy: "한글에서 ‘다른 이름으로 저장 → HWPX’로 저장한 뒤 다시 올려 주세요. HWPX로 저장하기: ① 한글에서 문서를 열고 ② 파일 - 다른 이름으로 저장을 고른 뒤 ③ 파일 형식을 HWPX로 정해 저장하세요.",
    hwpEncrypted: "암호가 걸린 한글 파일은 읽을 수 없어요.",
    hwpDistributable: "배포용으로 저장된 한글 파일은 읽을 수 없어요.",
    laneDown: "파일 읽기 서비스에 연결하지 못했습니다. 잠시 후 다시 시도해 주세요.",
    docReading: "가져온 문서를 읽는 중…",
    noPc: "컴퓨터를 연결하면 예전 글을 가져올 수 있습니다.",
    connect: "컴퓨터 연결하기",
    save: "내 PC에 저장",
    saveNoPc: "컴퓨터를 연결하면 내 PC에 저장할 수 있습니다.",
    saveUnavailable: "PC에 저장할 창을 열지 못했습니다. 잠시 후 다시 시도해 주세요.",
    chooseFormat: "어떤 형식으로 저장할까요?",
    prepare: "PC에 저장할 준비 중…",
    uploadFailed: "문서를 프로젝트에 올리지 못했습니다. 잠시 후 다시 시도해 주세요.",
    savedIn: "내 PC의 {folder} 폴더에 저장했어요.",
    saved: "내 PC에 저장했습니다.",
  });

  // The shared dialog reads its Korean copy from the host locale. This app
  // ships no Chat locale bundle, so it provides the dialog's own sentences —
  // and never overwrites a host locale that already exists.
  const PC_EXCHANGE_COPY_KO = Object.freeze({
    "pc-exchange-import-title": "내 PC에서 가져오기",
    "pc-exchange-import-note": "PC 안의 파일을 직접 보지 않고, 필요한 파일만 골라요.",
    "pc-exchange-save-title": "내 PC에 저장",
    "pc-exchange-save-note": "폴더를 고르고 파일 이름을 적어 주세요.",
    "pc-exchange-save-name": "파일 이름",
    "pc-exchange-save-button": "저장",
    "pc-exchange-save-failed": "PC에서 파일을 저장하지 못했어요. 잠시 후 다시 시도해 주세요.",
    "pc-exchange-move-button": "이동",
    "pc-exchange-delete-button": "삭제",
    "pc-exchange-move-failed": "PC에서 파일을 옮기지 못했어요. 잠시 후 다시 시도해 주세요.",
    "pc-exchange-delete-failed": "PC에서 파일을 지우지 못했어요. 잠시 후 다시 시도해 주세요.",
    "pc-exchange-stop": "그만",
    "pc-exchange-stopped": "그만뒀어요 — 이미 찾은 목록은 그대로 남아 있어요.",
    "pc-exchange-searching": "{folders}개 폴더를 봤습니다 — 지금까지 {files}개를 찾았습니다.",
    "pc-exchange-working": "PC에서 작업 중 — 경과 {elapsed}",
    "pc-exchange-searched": "허용한 폴더를 다 봤습니다.",
    "pc-exchange-searched-empty": "허용한 폴더를 다 봤는데 그 이름의 파일은 없었어요.",
    "pc-exchange-partial": "일부만 받았어요 · 다시 시도해 주세요",
    "pc-exchange-choose-pc": "어느 PC를 열까요?",
    "pc-exchange-choose-folder": "어느 폴더를 열까요?",
    "pc-exchange-my-pc": "내 PC",
    "pc-exchange-up": "이전 폴더",
    "pc-exchange-search-placeholder": "이름으로 찾기",
    "pc-exchange-search": "찾기",
    "pc-exchange-contents": "이 폴더의 내용",
    "pc-exchange-more": "더 보기",
    "pc-exchange-more-remaining": "더 보기 (남은 {count}개)",
    "pc-exchange-filter-scope": "받은 {received}개 / 전체 {total}개 중에서 찾는 중",
    "pc-exchange-search-all": "폴더 전체에서 찾기",
    "pc-exchange-folder-search-empty": "폴더 전체에서 찾았지만 없어요",
    "pc-exchange-close": "닫기",
    "pc-exchange-open-file": "이 파일 열기",
    "pc-exchange-no-pc": "아직 연결된 PC가 없어요. PC를 연결한 뒤 다시 시도해 주세요.",
    "pc-exchange-no-answer": "PC에서 답이 왔는지 확인하지 못했어요. 잠시 후 다시 시도해 주세요.",
    "pc-exchange-file-locked": "파일이 다른 프로그램에서 열려 있거나 열 권한이 없으면 파일을 닫거나 권한을 확인한 뒤 다시 시도해 주세요.",
    "pc-exchange-file-changed": "읽는 중에 파일이 바뀌었으니 파일을 저장한 뒤 다시 시도해 주세요.",
    "pc-exchange-file-too-large": "파일이 20MB를 넘어 가져올 수 없으니 파일을 나누거나 크기를 줄인 뒤 다시 시도해 주세요.",
    "pc-exchange-file-not-found": "파일이 없어졌으니 폴더를 새로 열어 파일을 다시 골라 주세요.",
    "pc-exchange-pc-unavailable": "PC가 꺼져 있거나 답이 없으니 PC의 전원과 연결을 확인한 뒤 다시 시도해 주세요.",
    "pc-exchange-file-unsupported": "지원하지 않는 파일 형식이니 다른 형식으로 저장한 뒤 다시 시도해 주세요.",
  });

  function ensurePcLocale() {
    if (window.__padiemLocale && typeof window.__padiemLocale.text === "function") return;
    window.__padiemLocale = {
      text(key, variables) {
        const text = PC_EXCHANGE_COPY_KO[key];
        if (typeof text !== "string") return key;
        if (!variables) return text;
        return text.replace(/\{(\w+)\}/g, (match, name) =>
          (Object.prototype.hasOwnProperty.call(variables, name) ? String(variables[name]) : match));
      },
    };
  }

  let pcExchangeLoading = null;
  function loadPcExchange() {
    ensurePcLocale();
    if (window.PadiemPcFileExchange) return Promise.resolve(window.PadiemPcFileExchange);
    if (pcExchangeLoading) return pcExchangeLoading;
    pcExchangeLoading = new Promise((resolve, reject) => {
      const head = document.head || document.body;
      if (head && !document.querySelector("link[data-council-pc-exchange]")) {
        const css = document.createElement("link");
        css.rel = "stylesheet";
        // ?v=<content hash> from the served map; the bare URL stays the fallback.
        css.href = versionedAsset("./static/pc-file-exchange.css");
        css.setAttribute("data-council-pc-exchange", "1");
        head.appendChild(css);
      }
      const script = document.createElement("script");
      // ?v=<content hash> from the served map; the bare URL stays the fallback.
      // Version the relative string first: reading script.src back is absolute.
      script.src = versionedAsset("./static/pc-file-exchange.js");
      script.addEventListener("load", () => {
        if (window.PadiemPcFileExchange) resolve(window.PadiemPcFileExchange);
        else reject(new Error("pc-exchange-unavailable"));
      }, { once: true });
      script.addEventListener("error", () => reject(new Error("pc-exchange-unavailable")), { once: true });
      head.appendChild(script);
    });
    return pcExchangeLoading;
  }

  // 문서 참고 글의 tus 업로더(#6584): 공용 화면 모듈(tus-upload.js)과 프로젝트
  // 파일 레인 어댑터(project-file-upload.js) — 둘 다 이 앱의 사본이고, 내 PC에
  // 저장이 문서를 프로젝트에 올릴 때 쓰는 것과 같은 경로다. 진행률·끊김 이어
  // 올리기·1차 한국어 안내는 공용 모듈이 한 곳에서 맡는다.
  let projectUploadLoading = null;
  function loadProjectUpload() {
    if (window.PadiemProjectFileUpload) return Promise.resolve(window.PadiemProjectFileUpload);
    if (projectUploadLoading) return projectUploadLoading;
    projectUploadLoading = new Promise((resolve, reject) => {
      const head = document.head || document.body;
      const load = (src) => new Promise((done, fail) => {
        const script = document.createElement("script");
        // ?v=<content hash> from the served map; the bare URL stays the fallback.
        script.src = versionedAsset(src);
        script.addEventListener("load", done, { once: true });
        script.addEventListener("error", () => fail(new Error("project-upload-unavailable")), { once: true });
        head.appendChild(script);
      });
      load("./static/tus-upload.js")
        .then(() => load("./static/project-file-upload.js"))
        .then(() => {
          if (window.PadiemProjectFileUpload) resolve(window.PadiemProjectFileUpload);
          else reject(new Error("project-upload-unavailable"));
        })
        .catch(() => reject(new Error("project-upload-unavailable")));
    });
    return projectUploadLoading;
  }

  async function pcLinked() {
    try {
      const res = await fetch("/api/pc/pairings", { credentials: "include", cache: "no-store" });
      if (!res.ok) return null;
      const body = await res.json().catch(() => null);
      const links = body && Array.isArray(body.links) ? body.links : [];
      return links.some((link) => link && link.state === "active");
    } catch (_) {
      return null;
    }
  }

  function openComputerConnect() {
    try { window.location.assign(COMPUTER_CONNECT_HREF); } catch (_) {}
  }

  function pcRefExtension(name) {
    const value = String(name || "");
    const dot = value.lastIndexOf(".");
    return dot < 0 ? "" : value.slice(dot).toLowerCase();
  }

  async function pcReferenceEntry(picked) {
    if (!picked) return null;
    if (typeof picked.content === "string" && picked.content.trim()) {
      return { name: picked.name || "가져온 글", text: picked.content };
    }
    if (!picked.fileId) return null;
    try {
      const res = await fetch("/api/pc/reference", {
        method: "POST",
        credentials: "include",
        cache: "no-store",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ file_id: picked.fileId }),
      });
      if (!res.ok) {
        const refused = await res.json().catch(() => null);
        const code = refused && refused.error && typeof refused.error.code === "string"
          ? refused.error.code : "";
        // #6598: the server's legacy-.hwp refusal carries the same sentence.
        if (code === "legacy_hwp_unsupported") return { error: PC_REF_COPY.hwpLegacy };
        if (code === "hwp_encrypted") return { error: PC_REF_COPY.hwpEncrypted };
        if (code === "hwp_distributable") return { error: PC_REF_COPY.hwpDistributable };
        if (code === "file_lane_unavailable") return { error: PC_REF_COPY.laneDown };
        return null;
      }
      const body = await res.json().catch(() => null);
      if (!body || body.ok !== true || typeof body.text !== "string" || !body.text.trim()) return null;
      return {
        name: typeof body.name === "string" && body.name ? body.name : (picked.name || "가져온 글"),
        text: body.text,
      };
    } catch (_) {
      return null;
    }
  }

  // 참고 글로 가져올 수 있는 문서 형식과 그 형식이 다니는 길. 텍스트(.txt·.md)는
  // #5895의 /api/pc/reference 읽기를 그대로 쓰고, 문서(.hwpx·.docx·.pdf)는 PC에서
  // 읽은 원본 바이트를 #6584의 tus 프로젝트 파일 경로로 올린다 — 완료 때 Chat의
  // 문서 해석 권위가 추출한 본문이 곧 참고 글이 된다. 새 업로드·추출 경로는
  // 만들지 않는다. 구형 .hwp는 지원 목록이 아니라 #6598의 안내 대상이다 —
  // 목록에서 숨기지 않고, 골랐을 때 같은 사유 코드의 문장으로 거절한다.
  const PC_REF_DOC_MEDIA = Object.freeze({
    ".hwpx": "application/hwp+zip",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pdf": "application/pdf",
  });
  const PC_REF_ACCEPT = Object.freeze([".hwpx", ".docx", ".txt", ".md", ".pdf", ".hwp"]);

  // 문서 한 편을 참고 글로: 원본 바이트는 기존 소유자 검증 경로(/api/pc/file)로
  // 읽고, 올리는 곳은 이 앱이 초안을 저장하는 같은 프로젝트의 tus 레인이다.
  // 어떤 실패든 참고 글 하나가 오류 화면이 되지 않게 안내 문장으로 끝난다.
  async function pcReferenceDocumentEntry(picked, mediaType) {
    if (!picked || !picked.fileId) return null;
    const name = picked.name || "가져온 문서";
    let bytes;
    try {
      const res = await fetch(
        "/api/pc/file?dispatch_id=" + encodeURIComponent(picked.fileId),
        { credentials: "include", cache: "no-store" },
      );
      if (!res.ok) return { error: PC_REF_COPY.unreadable };
      bytes = new Uint8Array(await (await res.blob()).arrayBuffer());
    } catch (_) {
      return { error: PC_REF_COPY.laneDown };
    }
    const pid = await councilProject.ensure();
    if (!pid) return { error: PC_REF_COPY.uploadFailed };
    let uploader;
    try { uploader = await loadProjectUpload(); } catch (_) { uploader = null; }
    if (!uploader || typeof uploader.upload !== "function") {
      return { error: PC_REF_COPY.uploadFailed };
    }
    let stored = null;
    try {
      const data = await uploader.upload({
        file: new File([bytes], name, { type: mediaType }),
        projectId: pid,
        mediaType,
      });
      stored = data && data.file ? data.file : null;
    } catch (_) { stored = null; }
    if (!stored || !stored.id) return { error: PC_REF_COPY.uploadFailed };
    // tus 완료분은 저장 때 Chat의 해석 권위가 추출한 본문을 이미 품고 있다 —
    // 프로젝트 파일 읽기 계약(GET …/files/{id} → file.content)으로 그대로 꺼낸다.
    let text = "";
    try {
      const res = await fetch(
        "/api/projects/" + pid + "/files/" + encodeURIComponent(stored.id),
        { credentials: "include", cache: "no-store" },
      );
      if (res.ok) {
        const body = await res.json().catch(() => null);
        text = body && body.file && typeof body.file.content === "string" ? body.file.content : "";
      }
    } catch (_) { text = ""; }
    if (!String(text).trim()) return { error: PC_REF_COPY.unreadable };
    return { name, text };
  }

  // One section per tool: the pick button, the files the owner chose with their
  // preview, and — when no PC is linked — one calm sentence with the way to
  // connect, never an error.
  // options (2026-11-05, all optional): pickLabel/againLabel replace the
  // reference wording, preview=false lists only name and size (the text has
  // its own home), onAdded(entry) hands each imported text to the caller.
  function createPcReferenceSection(options) {
    const opts = options || {};
    const pickLabel = opts.pickLabel || PC_REF_COPY.pick;
    const againLabel = opts.againLabel || PC_REF_COPY.again;
    const box = el("div", "council-pc-ref");
    const pick = el("button", "council-pc-ref-pick", pickLabel);
    pick.type = "button";
    const note = el("p", "council-pc-ref-note");
    note.hidden = true;
    const status = el("p", "council-pc-ref-status");
    status.hidden = true;
    const list = el("ul", "council-pc-ref-list");
    list.hidden = true;
    box.append(pick, note, list, status);
    // #10192 4: on a phone the whole reference section folds into one line;
    // desktop CSS hides this toggle and keeps the original open box.
    const wrap = el("div", "council-pc-ref-wrap");
    const toggle = el("button", "council-pc-ref-toggle", "PC 글 참고 열기");
    toggle.type = "button";
    toggle.setAttribute("aria-expanded", "false");
    toggle.addEventListener("click", () => {
      const open = !wrap.classList.contains("is-open");
      if (open) wrap.classList.add("is-open");
      else wrap.classList.remove("is-open");
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
      toggle.textContent = open ? "PC 글 참고 닫기" : "PC 글 참고 열기";
    });
    wrap.append(toggle, box);
    const files = [];

    function say(text) {
      status.textContent = text || "";
      status.hidden = !text;
    }
    function showNoPc() {
      pick.hidden = true;
      note.textContent = opts.helpText || "PADIEM PC 연결 프로그램으로 이 컴퓨터에 있는 예전 글을 가져옵니다.";
      const connect = el("a", "council-pc-ref-connect", PC_REF_COPY.connect);
      connect.href = COMPUTER_CONNECT_HREF;
      note.appendChild(connect);
      note.hidden = false;
    }
    function render() {
      list.replaceChildren();
      files.forEach((file, index) => {
        const item = el("li", "council-pc-ref-item");
        const head = el("div", "council-pc-ref-head");
        head.append(el("strong", "council-pc-ref-name", file.name));
        head.append(el("span", "council-pc-ref-chars", file.text.length.toLocaleString("ko-KR") + "자"));
        const drop = el("button", "council-pc-ref-remove", PC_REF_COPY.remove);
        drop.type = "button";
        drop.addEventListener("click", () => {
          files.splice(index, 1);
          render();
        });
        head.append(drop);
        item.append(head);
        if (opts.preview !== false) item.append(el("pre", "council-pc-ref-preview", file.text));
        list.append(item);
      });
      list.hidden = files.length === 0;
      pick.textContent = files.length ? againLabel : pickLabel;
    }

    async function addPicked(picked) {
      say("");
      const ext = pcRefExtension(picked && picked.name);
      // 구형 .hwp: 어떤 읽기도 부르지 않고 형식에 대한 안내로 거절한다 —
      // 서비스 상태가 아니라 형식이 거절 이유다.
      if (ext === ".hwp") { say(PC_REF_COPY.hwpLegacy); return; }
      let entry;
      if (PC_REF_DOC_MEDIA[ext]) {
        say(PC_REF_COPY.docReading);
        entry = await pcReferenceDocumentEntry(picked, PC_REF_DOC_MEDIA[ext]);
      } else {
        entry = await pcReferenceEntry(picked);
      }
      if (entry && typeof entry.error === "string") { say(entry.error); return; }
      if (!entry) { say(PC_REF_COPY.unreadable); return; }
      files.push(entry);
      render();
      if (typeof opts.onAdded === "function") opts.onAdded(entry);
    }

    pick.addEventListener("click", async () => {
      say("");
      let component;
      try { component = await loadPcExchange(); } catch (_) { component = null; }
      if (!component || typeof component.open !== "function") {
        say(PC_REF_COPY.unavailable);
        return;
      }
      component.open({
        accept: PC_REF_ACCEPT,
        onSelect: (picked) => { void addPicked(picked); },
      });
    });

    let checked = false;
    function check() {
      if (checked) return;
      checked = true;
      void pcLinked().then((linked) => {
        if (linked === false) showNoPc();
      });
    }

    return {
      box: wrap,
      check,
      read() {
        const lineBreak = String.fromCharCode(10);
        return files
          .map((file, index) => "[참고 글 " + (index + 1) + ": " + file.name + "]" + lineBreak + file.text)
          .join(lineBreak + lineBreak);
      },
    };
  }

  function pcSaveFileName(base, ext) {
    const title = fileNamePart(base) || "글";
    return title + "_" + todayStamp() + "." + (ext || "txt");
  }

  // Returns "empty" | "no-pc" | "unavailable" | "opened". A save always offers
  // a NEW dated name; the original document is never the destination.
  async function saveTextToPc(text, baseName, onSaved) {
    const content = String(text || "").trim();
    if (!content) return "empty";
    const linked = await pcLinked();
    if (linked !== true) return "no-pc";
    let component;
    try { component = await loadPcExchange(); } catch (_) { component = null; }
    if (!component || typeof component.open !== "function") return "unavailable";
    component.open({
      mode: "save",
      content,
      fileName: pcSaveFileName(baseName),
      onSave: () => { if (onSaved) onSaved(); },
    });
    return "opened";
  }

  function wirePcSave(button, output, notice, baseName, document) {
    if (!button) return;
    const hint = el("span", "council-pc-save-hint");
    hint.id = (button.id || "pc-save") + "Hint";
    hint.setAttribute("role", "status");
    hint.hidden = true;
    if (button.parentElement && typeof button.parentElement.appendChild === "function") {
      button.parentElement.appendChild(hint);
    }
    const noPc = () => {
      hint.textContent = PC_REF_COPY.saveNoPc;
      hint.hidden = false;
      setNoticeWithLink(notice, PC_REF_COPY.saveNoPc, PC_REF_COPY.connect, COMPUTER_CONNECT_HREF);
    };
    button.addEventListener("click", async () => {
      if (!document) {
        // 텍스트: #5895의 원래 흐름 그대로.
        const outcome = await saveTextToPc(output.value, baseName(), () => setNotice(notice, PC_REF_COPY.saved, "info"));
        if (outcome === "no-pc") {
          noPc();
        } else if (outcome === "unavailable") {
          setNotice(notice, PC_REF_COPY.saveUnavailable, "error");
        }
        return;
      }
      // 2026-11-02: 한글(HWPX)·워드(DOCX) — PC 연결을 먼저 확인해 어느 글자도
      // 올리지 않고 안내하고, 형식을 고르게 한다(기본은 한글, 첫 버튼).
      const linked = await pcLinked();
      if (linked !== true) {
        noPc();
        return;
      }
      pcSaveChooser(button, {
        hwpx: () => void saveDocumentToPc(notice, document, "hwpx", output),
        docx: () => void saveDocumentToPc(notice, document, "docx", output),
        text: async () => {
          const outcome = await saveTextToPc(output.value, baseName(), () => setNotice(notice, PC_REF_COPY.saved, "info"));
          if (outcome === "no-pc") {
            noPc();
          } else if (outcome === "unavailable") {
            setNotice(notice, PC_REF_COPY.saveUnavailable, "error");
          }
        },
      });
    });
  }

  function pcSaveChooser(anchor, options) {
    if (!anchor || !anchor.parentNode) return;
    const parent = anchor.parentNode;
    const old = parent.querySelector(".council-pc-format-choice");
    if (old) old.remove();
    const box = el("div", "council-pc-format-choice");
    box.setAttribute("role", "group");
    box.setAttribute("aria-label", PC_REF_COPY.chooseFormat);
    box.appendChild(el("span", "council-pc-format-title", PC_REF_COPY.chooseFormat));
    const choose = (label, run) => {
      const button = el("button", "council-pc-format-button", label);
      button.type = "button";
      button.addEventListener("click", () => {
        if (box.parentNode) box.parentNode.removeChild(box);
        run();
      });
      box.appendChild(button);
    };
    choose("한글", options.hwpx);
    choose("워드", options.docx);
    choose("텍스트", options.text);
    choose("취소", () => {});
    parent.insertBefore(box, anchor.nextSibling);
  }

  async function saveDocumentToPc(notice, document, format, output) {
    const text = String(output.value || "").trim();
    if (!text) return;
    let lib;
    try { lib = await loadDocumentExport(); }
    catch (_) { setNotice(notice, PC_REF_COPY.saveUnavailable, "error"); return; }
    const blocks = resultExportBlocks(document.kind, text, { title: document.title(), headings: document.headings });
    const titleBlock = blocks.find((block) => block.kind === "title");
    const docTitle = (titleBlock && titleBlock.text) || document.title() || "문서";
    const bytes = format === "hwpx"
      ? lib.buildHwpx({ title: docTitle, creator: "PADIEM 의원3종", blocks })
      : lib.buildDocx({ title: docTitle, blocks });
    const pid = await councilProject.ensure();
    if (!pid) {
      setNotice(notice, "저장할 프로젝트를 찾지 못했습니다. 잠시 후 다시 시도해 주세요.", "error");
      return;
    }
    // 새 이름 저장 규칙 유지: 종류_이름_날짜.확장자 — 프로젝트 원본과 PC 사본이
    // 같은 이름을 쓴다. 원본은 프로젝트에 남아 라이브러리에서 다시 받을 수 있다.
    const name = pcSaveFileName(document.baseName(), format);
    setNotice(notice, PC_REF_COPY.prepare, "busy");
    let file = null;
    try {
      file = await uploadProjectDocument(pid, name, bytes, lib.MIME[format], document.kind);
    } catch (_) { file = null; }
    if (!file || !file.id) {
      setNoticeWithRetry(notice, PC_REF_COPY.uploadFailed,
        () => void saveDocumentToPc(notice, document, format, output));
      return;
    }
    let component;
    try { component = await loadPcExchange(); } catch (_) { component = null; }
    if (!component || typeof component.open !== "function") {
      setNotice(notice, PC_REF_COPY.saveUnavailable, "error");
      return;
    }
    component.open({
      mode: "save",
      fileId: file.id,
      fileName: name,
      onSave: (_saved, folder) => {
        const label = String(folder || "");
        setNotice(notice, label
          ? PC_REF_COPY.savedIn.replace("{folder}", label)
          : PC_REF_COPY.saved, "info");
      },
    });
  }

  async function uploadProjectDocument(pid, name, bytes, mediaType, docKind) {
    const res = await fetch("/api/projects/" + pid + "/files", {
      method: "POST",
      credentials: "include",
      headers: {
        "Content-Type": "application/octet-stream",
        "X-Padiem-Filename": encodeURIComponent(name),
        "X-Padiem-Media-Type": mediaType,
        "X-Padiem-Doc-Kind": docKind || "",
      },
      body: bytes,
    });
    if (!res.ok) return null;
    const data = await res.json().catch(() => null);
    return data && data.file ? data.file : null;
  }

  function setNoticeWithLink(line, text, label, href) {
    if (!line) return;
    line.textContent = text;
    const link = el("a", "council-notice-link", label);
    link.href = href;
    line.appendChild(link);
    line.hidden = false;
    line.dataset.tone = "info";
  }

  // A failed generation carries its own 다시 시도 — the owner does not have to
  // find the form button again (#5895).
  function setNoticeWithRetry(line, text, run) {
    if (!line) return;
    setNotice(line, text, "error");
    const retry = el("button", "council-notice-retry", "다시 시도");
    retry.type = "button";
    retry.addEventListener("click", () => {
      setNotice(line, "");
      retry.disabled = true;
      run();
    });
    line.appendChild(retry);
    line.hidden = false;
    line.dataset.tone = "error";
  }

  // #10579: one line per medium that failed, each with its own action. A medium
  // that worked is never named here. Pressing one row drops only that row.
  function showSnsFailureRows(line, rows, onPress) {
    if (!line) return;
    setNotice(line, "", "error");
    line.hidden = false;
    line.dataset.tone = "error";
    if (line.classList) line.classList.add("council-notice-error");
    const box = el("span", "council-sns-failure-rows");
    rows.forEach((row) => {
      const item = el("span", "council-sns-failure-row");
      item.appendChild(el("span", "council-sns-failure-text", row.text));
      if (row.action) {
        const button = el("button", "council-notice-retry", row.action.label);
        button.type = "button";
        button.addEventListener("click", () => {
          button.disabled = true;
          // Only the pressed row leaves; another medium's row stays usable.
          if (item.parentNode) item.parentNode.removeChild(item);
          if (!box.children.length) setNotice(line, "");
          if (typeof onPress === "function") onPress(row);
          row.action.run();
        });
        item.appendChild(button);
      }
      box.appendChild(item);
    });
    line.appendChild(box);
  }

  // ── speech module (prompt template ported verbatim from util-menu.js) ────

  function buildSpeechPrompt(form, references) {
    const d = new FormData(form);
    const event = (d.get("event") || "").trim();
    const date = (d.get("date") || "").trim();
    const place = (d.get("place") || "").trim();
    const nature = (d.get("nature") || "").trim();
    const audience = (d.get("audience") || "").trim();
    const author = (d.get("author") || "").trim();
    const message = (d.get("message") || "").trim();
    const emphasis = (d.get("emphasis") || "").trim();
    const length = d.get("length") || "medium";
    const tone = d.get("tone") || "formal";
    const style = (d.get("style") || "").trim();
    const lengthMap = { short: "짧게(300자 내외)", medium: "보통(600자 내외)", long: "길게(1000자 내외)" };
    const toneMap = { formal: "공식적이고 격식 있는", warm: "따뜻하고 친근한", concise: "간결하고 명료한" };
    let prompt = "다음 행사 정보를 바탕으로 축사/인사말 초안을 작성해 주세요.\n\n";
    prompt += `행사명: ${event}\n`;
    if (date) prompt += `행사 날짜: ${date}\n`;
    if (place) prompt += `장소: ${place}\n`;
    if (nature) prompt += `행사 성격: ${nature}\n`;
    if (audience) prompt += `참석 대상: ${audience}\n`;
    if (author) prompt += `작성자/직책: ${author}\n`;
    if (message) prompt += `주요 메시지: ${message}\n`;
    if (emphasis) prompt += `강조 내용: ${emphasis}\n`;
    prompt += `분량: ${lengthMap[length] || "보통"}\n`;
    prompt += `말투: ${toneMap[tone] || "공식적"}\n`;
    if (style) prompt += `\n아래는 사용자의 기존 축사/인사말 샘플입니다. 이 문체와 어휘, 표현 특성을 반영하여 작성해 주세요:\n---\n${style}\n---\n`;
    // #5895: texts brought from the owner's PC are references, never copies.
    if (references) prompt += `\n아래는 사용자의 PC에서 가져온 예전 글입니다. 문체와 어휘, 글의 구성을 참고하되 그대로 옮기지 마세요:\n---\n${references}\n---\n`;
    prompt += "\n축사 초안을 작성해 주세요. 행사 성격에 맞는 공식 축사 형식으로 작성하고, 인사말과 마무리 인사를 포함해 주세요.";
    prompt += "\n" + DRAFT_FACTS_INSTRUCTION;
    prompt += "\n" + DRAFT_ONLY_INSTRUCTION;
    return prompt;
  }

  const speechModule = (() => {
    // #B8: only 행사명·참석 대상·직책과 이름·분량 face the writer first; the
    // rest of the form folds under "더 자세히". The last 직책과 이름 is
    // remembered on this host, so a repeat writer does not retype it.
    const AUTHOR_KEY = "padiem-council-speech-author";

    function field(name, label, type, required, placeholder, rows) {
      const l = el("label", null, label + " ");
      let input;
      if (type === "textarea") {
        input = document.createElement("textarea");
        input.rows = rows || 3;
      } else {
        input = document.createElement("input");
        input.type = type;
      }
      input.name = name;
      if (required) input.required = true;
      if (placeholder) input.placeholder = placeholder;
      l.appendChild(input);
      return l;
    }

    let pcSection = null;

    function buildForm(host) {
      const form = el("form", "council-form");
      form.id = "councilSpeechForm";

      const refFieldset = el("fieldset", "council-fieldset council-pc-ref-fieldset");
      refFieldset.appendChild(el("legend", null, "참고 글"));
      pcSection = createPcReferenceSection();
      refFieldset.appendChild(pcSection.box);
      form.appendChild(refFieldset);

      const primary = el("fieldset", "council-fieldset");
      primary.appendChild(el("legend", null, "행사 정보"));
      primary.append(
        field("event", "행사명", "text", true, "예: 제78주년 광복절 기념식"),
        field("audience", "참석 대상", "text", false, "예: 지역 주민 200명"),
        field("author", "직책과 이름", "text", false, "예: 지역구 국회의원 김의민"),
      );
      const lengthLabel = el("label", null, "분량 ");
      const lengthSel = document.createElement("select");
      lengthSel.name = "length";
      [["short", "1분"], ["medium", "3분"], ["long", "5분"]].forEach(([v, t]) => {
        const o = document.createElement("option");
        o.value = v; o.textContent = t;
        if (v === "medium") o.selected = true;
        lengthSel.appendChild(o);
      });
      lengthLabel.appendChild(lengthSel);
      primary.appendChild(lengthLabel);
      form.appendChild(primary);

      // The folded half keeps every field the prompt already read; folding is
      // presentation, not a new form contract.
      const more = document.createElement("details");
      more.className = "council-more";
      more.id = "councilSpeechMore";
      more.appendChild(el("summary", null, "더 자세히 (날짜·장소·메시지·말투)"));
      const moreBody = el("div", "council-more-body");
      moreBody.append(
        field("date", "행사 날짜", "date", false, ""),
        field("place", "장소", "text", false, "예: 시청 대강당"),
        field("nature", "행사 성격", "text", false, "예: 지역 행사"),
        field("message", "주요 메시지", "textarea", false, "예: 함께 성장하는 지역사회"),
        field("emphasis", "강조 내용", "textarea", false, "예: 상생과 배려", 2),
      );
      const toneLabel = el("label", null, "말투 ");
      const toneSel = document.createElement("select");
      toneSel.name = "tone";
      [["formal", "공식"], ["warm", "따뜻한"], ["concise", "간결"]].forEach(([v, t]) => {
        const o = document.createElement("option");
        o.value = v; o.textContent = t;
        if (v === "formal") o.selected = true;
        toneSel.appendChild(o);
      });
      toneLabel.appendChild(toneSel);
      moreBody.appendChild(toneLabel);
      const styleLabel = el("label", null, "기존 축사 샘플 (말투 반영) ");
      const styleTa = document.createElement("textarea");
      styleTa.name = "style";
      styleTa.rows = 4;
      styleTa.placeholder = "기존 축사/인사말 원문 붙여넣기";
      styleLabel.appendChild(styleTa);
      moreBody.appendChild(styleLabel);
      more.appendChild(moreBody);
      form.appendChild(more);

      const authorField = form.querySelector("[name=author]");
      try {
        const saved = store() && store().getItem(AUTHOR_KEY);
        if (saved && authorField) authorField.value = String(saved);
      } catch (_) { /* storage refusal leaves the field empty */ }
      if (authorField && authorField.addEventListener) {
        authorField.addEventListener("change", () => {
          try { if (store()) store().setItem(AUTHOR_KEY, String(authorField.value || "")); } catch (_) {}
        });
      }

      const formActions = el("div", "council-form-actions");
      const submitBtn = el("button", "council-generate", "초안 생성");
      submitBtn.type = "submit";
      submitBtn.id = "councilSpeechGenerate";
      formActions.append(submitBtn);
      form.appendChild(formActions);
      positionReference(form, refFieldset, formActions);
      host.appendChild(form);

      const notice = noticeLine("councilSpeechNotice");
      host.appendChild(notice);

      const panel = resultPanel({
        id: "councilSpeechResult", outputId: "councilSpeechOutput", rows: 12,
        title: "생성 결과", copyId: "councilSpeechCopy",
        saveId: "councilSpeechSave", downloadId: "councilSpeechDownload",
        downloadHwpxId: "councilSpeechDownloadHwpx", downloadDocxId: "councilSpeechDownloadDocx",
        pcSaveId: "councilSpeechPcSave",
      });
      const { result, output, copyBtn, saveBtn, dlHwpxBtn, dlDocxBtn, dlBtn, pcSaveBtn, offtopic } = panel;
      const topicWatch = createOfftopicWatch(offtopic, output);
      host.appendChild(result);

      // #5731 contract: the stored speech history is listed on tool re-entry
      // too (not only right after a save), and each row carries a “참고로
      // 선택” action that fills the style sample textarea with the stored
      // body — the next generation fences it as the sample, like a pasted
      // one. Reuse of the existing owner/project files, no second store.
      const savedList = el("div", "council-saved-list");
      savedList.id = "councilSpeechSaved";
      host.appendChild(savedList);

      let busy = false;
      let failed = false;
      // 261220 E: a manuscript reopened from the list keeps its own stored
      // file name as the save default until a new draft is generated.
      let reopenedName = null;
      function refreshSave() {
        saveBtn.disabled = busy || failed || !String(output.value || "").trim();
      }

      async function refreshSpeechList() {
        const pid = await councilProject.ensure();
        if (!pid) return;
        const files = await listProjectFiles(pid);
        const speechFiles = files.filter(isSpeechFile).filter(sameCountry);
        savedList.replaceChildren();
        savedList.appendChild(el("h3", null, "저장된 축사 원고"));
        if (!speechFiles.length) {
          savedList.appendChild(el("p", "council-empty", "저장된 축사가 없습니다."));
          savedList.appendChild(el("p", "council-empty-hint", "초안을 만든 뒤 저장하면 여기 모입니다."));
          return;
        }
        const ul = document.createElement("ul");
        savedList.appendChild(ul);
        addPagedSavedRows(savedList, ul, speechFiles, (f) => {
          const li = document.createElement("li");
          li.className = "council-saved-item";
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "council-saved-open";
          applySavedFileCaption(btn, f);
          btn.title = f.name;
          btn.addEventListener("click", async () => {
            const content = await fetchProjectFile(pid, f.id);
            if (typeof content === "string") {
              reopenedName = storedName(f) || f.name || null;
              setResultValue(output, content);
              result.hidden = false;
              failed = false;
              topicWatch.clear();
              setNotice(notice, f.name + "를 열었습니다. 같은 이름으로 저장하면 새 이름/덮어쓰기를 묻습니다.", "info");
              refreshSave();
            } else {
              setNotice(notice, "저장된 축사의 본문을 읽을 수 없습니다.", "error");
            }
          });
          li.appendChild(btn);
          const useAsRef = document.createElement("button");
          useAsRef.type = "button";
          useAsRef.className = "council-speech-use-ref";
          useAsRef.dataset.fileId = f.id;
          useAsRef.textContent = "참고로 선택";
          useAsRef.addEventListener("click", async () => {
            const styleField = form.querySelector("[name=style]");
            if (!styleField) { setNotice(notice, "참고 원고 필드를 찾을 수 없습니다.", "error"); return; }
            const res = await fetch("/api/projects/" + encodeURIComponent(pid) + "/files/" + encodeURIComponent(f.id), { credentials: "include" });
            if (!res.ok) { setNotice(notice, "참고 원고를 불러오지 못했습니다.", "error"); return; }
            const data = await res.json().catch(() => null);
            const content = data && data.file && (data.file.content || data.file.text);
            if (typeof content !== "string" || !content.trim()) { setNotice(notice, "참고 원고의 본문을 읽을 수 없습니다.", "error"); return; }
            styleField.value = content;
            savedList.querySelectorAll(".council-saved-item").forEach((row) => {
              row.classList.remove("council-saved-selected");
              const mark = row.querySelector(".council-saved-mark");
              if (mark) mark.remove();
            });
            li.classList.add("council-saved-selected");
            const mark = el("span", "council-saved-mark", "✓");
            mark.setAttribute("aria-hidden", "true");
            li.appendChild(mark);
            setNotice(notice, "참고 원고를 말투 샘플에 넣었습니다.", "info");
          });
          li.appendChild(useAsRef);
          return li;
        });
      }

      async function runGeneration() {
        if (busy) return;
        busy = true;
        reopenedName = null;
        const eventField = form.querySelector("[name=event]");
        topicWatch.snapshot(eventTopicWords(eventField ? eventField.value : ""));
        const originalSubmitLabel = beginGeneration(submitBtn);
        const stopClock = startGenerationClock(submitBtn, notice);
        failed = false;
        refreshSave();
        try {
          const answer = await apiChat(
            buildSpeechPrompt(form, pcSection ? pcSection.read() : ""), "speech",
            (partial) => {
              setResultValue(output, cleanCouncilDraft(partial));
              result.hidden = false;
            },
          );
          setResultValue(output, cleanCouncilDraft(answer));
          result.hidden = false;
          failed = false;
          finishGeneration(notice, result);
          topicWatch.evaluate();
        } catch (err) {
          failed = true;
          topicWatch.clear();
          setNoticeWithRetry(notice, generationFailureText(err), runGeneration);
          if (!String(output.value || "").trim()) result.hidden = true;
        } finally {
          stopClock();
          busy = false;
          endGeneration(submitBtn, originalSubmitLabel);
          refreshSave();
        }
      }
      const checkRequired = attachRequiredGuidance(form);
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        if (!checkRequired()) return;
        void runGeneration();
      });
      function speechDownloadBase() {
        return reopenedName ? stripFileExtension(reopenedName) : speechBaseName(form);
      }
      // #10262 1: 다시 연 원고는 폼의 행사명 칸이 비어 있어도 저장된 파일
      // 이름에서 문서 제목을 가져온다. 새로 만들면 지금처럼 폼 값이다.
      function speechDocTitle() {
        if (reopenedName) return fileNamePart(speechTitleFromStoredName(reopenedName)) || "행사";
        const event = form.querySelector("[name=event]");
        return fileNamePart(event ? event.value : "") || "행사";
      }
      function speechPcBaseName() {
        const event = form.querySelector("[name=event]");
        const part = reopenedName
          ? fileNamePart(speechTitleFromStoredName(reopenedName))
          : fileNamePart(event ? event.value : "");
        return "축사_" + (part || "행사");
      }
      wireCopy(copyBtn, output);
      dlBtn.addEventListener("click", () => {
        const text = String(output.value || "").trim();
        if (text) downloadText(text, speechDownloadBase() + ".txt");
      });
      wireResultDownloads({
        hwpxBtn: dlHwpxBtn, docxBtn: dlDocxBtn, kind: "speech",
        baseName: () => speechDownloadBase(),
        title: speechDocTitle,
        text: () => String(output.value || "").trim(),
      });
      wirePcSave(pcSaveBtn, output, notice, speechPcBaseName, {
        kind: "speech",
        baseName: speechPcBaseName,
        title: speechDocTitle,
      });
      saveBtn.addEventListener("click", async () => {
        const text = output.value;
        if (!text.trim() || saveBtn.disabled) return;
        const pid = await councilProject.ensure();
        if (!pid) {
          setNotice(notice, "저장할 프로젝트를 찾지 못했습니다. 잠시 후 다시 시도해 주세요.", "error");
          return;
        }
        clearSaveFailure(panel.actions);
        saveBtn.disabled = true;
        saveBtn.textContent = "저장 중…";
        const outcome = await saveCouncilText({
          pid, name: reopenedName || speechFileName(form), text, kind: "speech", anchor: saveBtn,
        });
        saveBtn.textContent = "내 기록에 저장";
        refreshSave();
        if (outcome.file) {
          saveBtn.textContent = "저장됨";
          setTimeout(() => { saveBtn.textContent = "내 기록에 저장"; }, 1500);
          showSavedName(notice, outcome.file);
          await refreshSpeechList();
        } else if (outcome.failure) {
          showSaveFailure(notice, panel.actions, outcome.failure, () => saveBtn.click());
        }
      });
      refreshSave();
      // Re-entry lists the stored history too (#5731).
      refreshSpeechList();
      onCountryChange(refreshSpeechList);
    }

    return {
      build(host) { buildForm(host); },
      buildPrompt: buildSpeechPrompt,
      // The PC check runs when the tool is actually opened, never at page load.
      onOpen() { if (pcSection) pcSection.check(); },
    };
  })();

  // ── sns module (prompt template ported verbatim from util-menu.js) ───────
  // Photo composition connected through the merged #5728/#5924 contract:
  // binary originals upload via the SAME project-file channel as text
  // drafts, one version-2 roster JSON carries the order/positions/saved
  // draft/platform, and re-entry restores the composition ONCE at build
  // time. No LOCAL 1 code is copied — the storage contract is the shipped
  // PADIEM one, re-stated against this app's own DOM.

  // #10201 2: SNS saved names carry the platform ("SNS_인스타그램_…").
  // Reopening a stored draft restores that tab from the file name.
  function snsPlatformFromSavedName(name) {
    const match = /^SNS_(인스타그램|블로그|페이스북)_/.exec(String(name || ""));
    if (!match) return "";
    if (match[1] === "인스타그램") return "instagram";
    if (match[1] === "페이스북") return "facebook";
    return "blog";
  }

  function buildSnsPrompt(form, platform, photos, references) {
    const d = new FormData(form);
    const event = (d.get("event") || "").trim();
    const whenwhere = (d.get("whenwhere") || "").trim();
    const content = (d.get("content") || "").trim();
    const memo = (d.get("memo") || "").trim();
    const audience = (d.get("audience") || "").trim();
    const tone = d.get("tone") || "professional";
    const toneMap = { casual: "캐주얼하고 친근한", professional: "전문적이고 신뢰감 있는", emotional: "감성적이고 따뜻한" };
    const platformGuide = {
      blog: "블로그 게시글: 800-1200자, 제목 포함, 소제목 구분, 상세한 설명",
      facebook: "페이스북 게시글: 300-500자, 친근한 톤, 이모지 적절히, 해시태그 3-5개",
      instagram: "인스타그램 게시글: 150-300자, 짧고 임팩트 있는, 해시태그 10-15개, 이모지 풍부",
    };
    let prompt = `다음 행사 정보를 바탕으로 ${platformGuide[platform]}을 작성해 주세요.\n\n`;
    prompt += `행사명: ${event}\n`;
    if (whenwhere) prompt += `날짜·장소: ${whenwhere}\n`;
    prompt += `주요 내용: ${content}\n`;
    if (photos && photos.length) {
      // #10344: 파일 이름을 보내면 글에 그대로 찍혀 나온다. 장수만 알린다.
      prompt += `첨부 사진: ${photos.length}장\n`;
      prompt += platform === "blog"
        ? "사진은 본문 문단 사이에 삽입됩니다. 사진이 들어갈 수 있게 문단을 나누되, 본문에 '사진 삽입 위치' 같은 표시나 파일 이름은 쓰지 마세요.\n"
        : "사진은 본문과 구분된 게시물 미디어로 첨부됩니다. 본문에 이미지 위치 설명은 넣지 마세요.\n";
    }
    if (memo) prompt += `메모: ${memo}\n`;
    if (audience) prompt += `대상 독자: ${audience}\n`;
    prompt += `문체: ${toneMap[tone]}\n`;
    // #10344 3: 입력한 날짜·장소는 세 플랫폼 모두 본문에 꼭 넣는다. 비어 있으면 이 줄도 없다.
    if (whenwhere) prompt += "입력한 날짜와 장소를 본문에 꼭 넣으세요.\n";
    else prompt += "행사 날짜가 없으므로 이미 열렸거나 앞으로 열릴 행사라고 단정하지 마세요. ‘열렸습니다’, ‘열릴 예정입니다’ 대신 시점을 정하지 않고 행사 내용만 소개하세요.\n";
    // #5895: texts brought from the owner's PC are references, never copies.
    if (references) prompt += `\n아래는 사용자의 PC에서 가져온 예전 글입니다. 문체와 어휘, 글의 구성을 참고하되 그대로 옮기지 마세요:\n---\n${references}\n---\n`;
    // #10578 2: '구분하여'를 표시하라는 뜻으로 읽던 모델이 '제목'·'본문'·'해시태그'
    // 라벨을 글에 그대로 남겼다. 순서만 말하고 라벨은 적지 말라고 분명히 한다.
    prompt += "\n제목, 본문, 해시태그 순서로 쓰고 사이를 한 줄씩 띄우세요. ‘제목’, ‘본문’, ‘해시태그’라는 말은 따로 적지 마세요.";
    prompt += "\n" + DRAFT_FACTS_INSTRUCTION;
    prompt += "\n" + SNS_POST_ONLY_INSTRUCTION;
    prompt += "\n" + DRAFT_PLAIN_INSTRUCTION;
    return prompt;
  }

  const snsModule = (() => {
    let pcSection = null;
    let snsPhotoSources = null;
    let snsPhotoSourcesChecked = false;

    function buildForm(host) {
      const form = el("form", "council-form");
      form.id = "councilSnsForm";
      const refFieldset = el("fieldset", "council-fieldset council-pc-ref-fieldset");
      refFieldset.appendChild(el("legend", null, "참고 글"));
      pcSection = createPcReferenceSection();
      refFieldset.appendChild(pcSection.box);
      form.appendChild(refFieldset);
      const eventInfo = el("fieldset", "council-fieldset council-sns-info");
      eventInfo.appendChild(el("legend", null, "행사 정보"));
      const fields = [
        ["event", "행사명", "text", true, "예: 주민 정원 사업 설명회"],
        ["whenwhere", "날짜·장소", "text", false, "예: 10월 30일 오후 2시, 구청 소회의실"],
        ["content", "주요 내용", "textarea", true, "예: 정원 사업 신청 방법과 지원 금액 안내"],
        ["memo", "메모", "textarea", false, "예: 참석자에게 강조할 한 가지"],
        ["audience", "대상 독자", "text", false, "예: 구내 상인"],
      ];
      fields.forEach(([name, label, type, req, placeholder]) => {
        const l = el("label", null, label + " ");
        let field;
        if (type === "textarea") {
          field = document.createElement("textarea");
          field.name = name;
          field.rows = name === "content" ? 3 : 2;
        } else {
          field = document.createElement("input");
          field.name = name;
          field.type = "text";
        }
        if (req) field.required = true;
        if (placeholder) field.placeholder = placeholder;
        l.appendChild(field);
        if (name === "whenwhere") {
          const hint = el("small", "council-date-hint", "날짜를 넣으면 글이 더 정확해집니다.");
          hint.id = "councilSnsDateHint";
          field.setAttribute("aria-describedby", hint.id);
          field.addEventListener("input", () => { hint.hidden = !!field.value.trim(); });
          l.appendChild(hint);
        }
        eventInfo.appendChild(l);
      });
      const toneLabel = el("label", null, "문체 ");
      const toneSel = document.createElement("select");
      toneSel.name = "tone";
      [["casual", "캐주얼"], ["professional", "전문적"], ["emotional", "감성적"]].forEach(([v, t]) => {
        const o = document.createElement("option");
        o.value = v; o.textContent = t;
        if (v === "professional") o.selected = true;
        toneSel.appendChild(o);
      });
      toneLabel.appendChild(toneSel);
      eventInfo.appendChild(toneLabel);
      form.appendChild(eventInfo);

      // 플랫폼 이름은 결과 제목과 다운로드 파일 이름이 함께 읽는다.
      const title = el("h3", null, "블로그 게시글");
      // #10262 4: 홈 카드 제목(#councilSnsTitle)과 같은 id 를 쓰면 한 문서에
      // 같은 id 가 둘이 된다. 결과 제목은 자기 id 를 따로 가진다.
      title.id = "councilSnsResultTitle";

      const tabDiv = el("div", "council-sns-tabs");
      const tabNames = { blog: "블로그", facebook: "페이스북", instagram: "인스타그램" };
      // #10579 1: 매체마다 제 글을 따로 기억한다 — 글, 저장 여부와 저장한 이름·파일,
      // '입력한 내용과 다른 글' 안내까지. 탭을 옮겨도 서로 섞이지 않는다.
      const SNS_PLATFORMS = ["blog", "facebook", "instagram"];
      const snsPost = () => ({
        text: "", savedText: "", savedName: "", savedId: null, offtopic: false, failed: false, topicWords: [],
      });
      const snsPosts = {};
      SNS_PLATFORMS.forEach((key) => { snsPosts[key] = snsPost(); });
      const snsTabs = {};
      let platform = "blog";
      Object.keys(tabNames).forEach((key) => {
        const b = el("button", "council-sns-tab" + (key === "blog" ? " active" : ""), tabNames[key]);
        b.type = "button";
        b.dataset.platform = key;
        b.setAttribute("aria-pressed", key === "blog" ? "true" : "false");
        snsTabs[key] = b;
        b.addEventListener("click", () => {
          // 문체는 탭마다 두지 않는다. 폼은 그대로이므로 선택값은 자연스럽게 유지된다.
          setPlatform(key);
        });
        tabDiv.appendChild(b);
      });
      const emptyLine = el("p", "council-empty council-sns-empty-line");
      emptyLine.id = "councilSnsEmptyLine";
      emptyLine.hidden = true;
      form.appendChild(tabDiv);

      // #5728: photo composition replaces the old direct photo-URL field.
      // Photos are picked locally (multiple, image/*), previewed as
      // thumbnails, removable and re-orderable. Blog places each photo
      // between chosen paragraphs; facebook/instagram treat them as
      // separate post media. Photos survive platform switches.
      const photos = [];
      const photoBox = el("div", "council-photos");
      photoBox.id = "councilSnsPhotoBox";
      const photoHead = el("div", "council-photos-head");
      const photoTitle = el("span", "council-photos-title", "사진");
      const photoAdd = el("button", "council-photo-add", "사진 추가");
      photoAdd.type = "button";
      photoAdd.id = "councilSnsPhotoAdd";
      // 2026-11-05: with a linked PC the first button opens the PC window, so a
      // phone (or any device) also keeps its own picker beside it — before this,
      // a linked PC meant the gallery of the device in hand was unreachable.
      const photoAddLocal = el("button", "council-photo-add council-photo-add-local", "이 기기에서 추가");
      photoAddLocal.type = "button";
      photoAddLocal.id = "councilSnsPhotoAddLocal";
      photoAddLocal.hidden = true;
      const photoInput = document.createElement("input");
      photoInput.type = "file";
      photoInput.accept = "image/png,image/jpeg,image/webp";
      photoInput.multiple = true;
      photoInput.hidden = true;
      photoInput.id = "councilSnsPhotoInput";
      const photoCount = el("span", "council-photos-count", "0장");
      photoCount.id = "councilSnsPhotoCount";
      photoHead.append(photoTitle, photoAdd, photoAddLocal, photoInput, photoCount);
      const photoList = el("ul", "council-photo-list");
      photoList.id = "councilSnsPhotoList";
      const photoNote = el("p", "council-photo-note");
      photoNote.id = "councilSnsPhotoNote";
      // 261220: photo removal asks on a line under the row and the 30-day
      // trash notice sits under the photo bundle with a one-step 되돌리기.
      const photoTrashNotice = el("p", "council-tool-notice council-photo-trash-notice");
      photoTrashNotice.id = "councilSnsPhotoTrashNotice";
      photoTrashNotice.hidden = true;
      photoTrashNotice.setAttribute("role", "status");
      photoTrashNotice.setAttribute("aria-live", "polite");
      photoBox.append(photoHead, photoList, photoNote);
      form.appendChild(photoBox);
      form.appendChild(photoTrashNotice);
      const photoFailure = noticeLine("councilSnsPhotoFailure");
      form.appendChild(photoFailure);
      let pendingRemove = null;

      function photoNoteText() {
        if (platform === "blog") return "블로그는 각 사진을 본문 문단 사이에 삽입합니다. 미리보기에서 위치를 확인하세요.";
        if (platform === "instagram") return "인스타그램은 사진을 글과 따로 올립니다. 미리보기에서 사진 순서를 확인하세요.";
        return "페이스북은 사진을 본문과 구분된 게시물 미디어로 첨부합니다.";
      }

      function readImageDataUrl(file) {
        return new Promise((resolve) => {
          const reader = new FileReader();
          reader.onload = () => resolve(String(reader.result || ""));
          reader.onerror = () => resolve("");
          reader.readAsDataURL(file);
        });
      }

      // #5728: shrink big photos BEFORE the upload. A resize that fails leaves
      // the original bytes alone — the upload still happens, so a resize
      // failure never costs the user their photo.
      async function preparePhoto(file) {
        const original = await readImageDataUrl(file);
        if (!original) return null;
        let type = file.type || "image/jpeg";
        // Only a real browser can decode and re-encode an image; a DOM without
        // Image (the Node harness) keeps the picked bytes and never waits.
        const canDecode = typeof window === "object" && typeof window.Image === "function";
        if (canDecode) {
          try {
            const shrink = await loadPhotoResize();
            const out = await shrink.resizeDataUrl(original, shrink.MAX_EDGE, type);
            if (out && out.resized && typeof out.dataUrl === "string") {
              const mime = (out.dataUrl.match(/^data:([^;,]+)/) || [])[1];
              if (mime) type = mime;
              return { blob: dataUrlToBlob(out.dataUrl) || file, type: type, dataUrl: out.dataUrl };
            }
          } catch (_error) { /* the original bytes are still uploaded */ }
        }
        return { blob: file, type: type, dataUrl: original };
      }

      // #5728: the roster is one small JSON file that carries the whole
      // persisted composition — the photo order, the blog insertion
      // positions, the saved draft text and the platform it was written
      // for (version 2). The photo originals themselves are already stored
      // (each add uploaded them). Rewrites replace the previous roster in
      // place, so a stale roster can never resurrect a photo the owner
      // deleted.
      const PHOTO_ROSTER_NAME = "SNS 사진 구성.json";
      // The last explicitly saved draft rides every roster rewrite, so a
      // later photo change never silently drops the saved text.
      let lastSavedDraft = null;
      // #10578 1: saved post id -> the photos that belonged to it. Written into
      // the roster as `posts`, so opening a saved post brings its own photos back.
      let savedPostPhotos = {};
      // Photos named by the roster whose bytes could not be read right now.
      // A failed read never drops a photo from the composition.
      let unreadablePhotos = [];
      // The first restore runs once at build time. A write waits for it so an
      // empty composition never overwrites the stored one.
      let rosterLoadPromise = null;
      let postPickRun = 0;
      // #10578: the stored composition could not be read (file list or roster
      // file). Until a read works again nothing is written and no roster is
      // removed — an unread composition is never replaced by an empty one.
      let rosterUnread = false;
      // The post whose photos are on screen; a photo it shares with another
      // saved post stays in the project when it leaves this one.
      let openedPostId = null;
      // Which line the photo failure notice is showing, so a roster write that
      // works never clears an upload failure notice.
      let photoNoticeKind = "";
      function photoEntry(p) {
        return { fileId: String(p.id), name: p.name, position: p.position || "auto" };
      }
      function rosterIsReplaceable(file) {
        // Only the roster itself, by exact name and type. Never a photo or a post.
        return storedName(file) === PHOTO_ROSTER_NAME && String((file && file.media_type) || "") === "application/json";
      }
      function showRosterSaveFailure() {
        if (!photoFailure) return;
        photoNoticeKind = "roster";
        setNotice(photoFailure, "사진 구성을 저장하지 못했습니다. 다시 시도해 주세요.", "error");
        photoFailure.hidden = false;
        const retry = el("button", "council-notice-retry", "다시 시도");
        retry.type = "button";
        retry.addEventListener("click", () => { void writePhotoRoster(councilProject.get()); });
        photoFailure.appendChild(retry);
      }
      // Roster writes serialize: two changes landing together must never
      // leave two roster files behind (an older one would win a name lookup
      // and silently revert the newer order or position).
      let rosterWriteChain = Promise.resolve();
      function writePhotoRoster(pid, savedDraft) {
        if (!pid) return Promise.resolve();
        const carriedDraft = savedDraft === undefined ? lastSavedDraft : savedDraft;
        rosterWriteChain = rosterWriteChain.then(async () => {
          // An early change must wait until the stored composition is loaded.
          if (rosterLoadPromise) { try { await rosterLoadPromise; } catch (_) { /* keep going */ } }
          // A read that failed before is tried once more: without a readable
          // file list and roster there is nothing safe to replace.
          if (rosterUnread) {
            const recovered = await reloadPhotoRoster(pid);
            if (!recovered) { showRosterSaveFailure(); return; }
          }
          const existing = await listProjectFilesOrNull(pid);
          if (!existing) { showRosterSaveFailure(); return; }
          const existingIds = new Set(existing.map((f) => String(f.id)));
          const rosterPhotos = photos.map(photoEntry);
          unreadablePhotos.forEach((entry) => {
            if (!rosterPhotos.some((p) => p.fileId === String(entry.fileId))) rosterPhotos.push(entry);
          });
          const roster = { version: 3, photos: rosterPhotos };
          // The saved draft rides with the roster so re-entry restores the
          // text too; the last explicit 저장 wins.
          if (carriedDraft && carriedDraft.text) {
            roster.draft = { text: carriedDraft.text, platform: carriedDraft.platform || platform, tone: carriedDraft.tone || toneSel.value };
            // The post this composition was last saved as, so re-entry still knows
            // which post is on screen when a shared photo leaves it.
            if (carriedDraft.postId) roster.draft.postId = String(carriedDraft.postId);
          }
          const posts = {};
          Object.keys(savedPostPhotos).forEach((key) => {
            // A post that no longer exists is not written back.
            if (!existingIds.has(String(key)) || !Array.isArray(savedPostPhotos[key])) return;
            posts[key] = savedPostPhotos[key];
          });
          if (Object.keys(posts).length) roster.posts = posts;
          // The server refuses a PUT on a non-text file (422), so a new roster is
          // created first and the older one is removed only once that worked.
          const created = await saveProjectFile(pid, PHOTO_ROSTER_NAME, JSON.stringify(roster), "application/json");
          if (!created || !created.file) { showRosterSaveFailure(); return; }
          if (photoNoticeKind === "roster") { photoNoticeKind = ""; setNotice(photoFailure, ""); }
          const freshId = String(created.file.id);
          const stale = existing.filter((f) => rosterIsReplaceable(f) && String(f.id) !== freshId);
          for (const old of stale) { await deleteProjectFilePermanent(pid, old.id); }
        }).catch(() => { showRosterSaveFailure(); });
        return rosterWriteChain;
      }

      // The roster file the newest stamps name, read as data. ok:false means it
      // exists but could not be read — the composition must not be rewritten.
      async function readPhotoRoster(pid, files) {
        const stamp = (f) => Date.parse((f && (f.updated_at || f.created_at)) || "") || 0;
        const rosterFile = files.filter((f) => storedName(f) === PHOTO_ROSTER_NAME)
          .slice().sort((a, b) => stamp(b) - stamp(a))[0];
        if (!rosterFile) return { ok: true, order: null, posts: null, draft: null };
        const res = await fetch("/api/projects/" + pid + "/files/" + encodeURIComponent(rosterFile.id), { credentials: "include" })
          .catch(() => null);
        if (!res || !res.ok) return { ok: false };
        const detail = await res.json().catch(() => null);
        if (!detail || !detail.file) return { ok: false };
        let roster;
        try { roster = JSON.parse(String(detail.file.content || "")); } catch (_) { return { ok: false }; }
        if (!roster || typeof roster !== "object") return { ok: false };
        return {
          ok: true,
          order: Array.isArray(roster.photos) ? roster.photos : null,
          posts: (roster.posts && typeof roster.posts === "object" && !Array.isArray(roster.posts)) ? roster.posts : null,
          draft: (roster.draft && typeof roster.draft.text === "string" && roster.draft.text.trim()) ? roster.draft : null,
        };
      }

      // A photo named by the roster comes back only while its file still
      // exists: one missing from the file list was deleted and drops out. One
      // that exists but cannot be read right now stays (unreadablePhotos) so a
      // later write never loses it. Each photo is taken at most once.
      async function applyRosterPhotos(pid, files, order, mine) {
        if (!order || !order.length) return;
        const imageFiles = files.filter((f) => f.media_type === "image/png"
          || f.media_type === "image/jpeg" || f.media_type === "image/webp");
        const wanted = [];
        order.forEach((entry) => {
          const fileId = entry && entry.fileId ? String(entry.fileId) : "";
          if (!fileId) return;
          if (wanted.some((w) => w.fileId === fileId)
            || photos.some((p) => String(p.id) === fileId)
            || unreadablePhotos.some((u) => String(u.fileId) === fileId)) return;
          const meta = imageFiles.find((f) => String(f.id) === fileId);
          if (!meta) return;
          wanted.push({
            fileId: fileId, meta: meta,
            name: (entry && entry.name) || meta.name || "",
            position: (entry && typeof entry.position === "string" && entry.position) ? entry.position : "auto",
          });
        });
        const placed = [];
        for (const item of wanted) {
          const dataUrl = await fetchOriginalDataUrl(pid, item.meta.id).catch(() => null);
          if (mine !== postPickRun) return;
          if (!dataUrl) {
            unreadablePhotos.push({ fileId: item.fileId, name: item.name || item.meta.name, position: item.position });
            continue;
          }
          placed.push({ id: item.meta.id, name: item.meta.name, dataUrl: dataUrl, position: item.position });
        }
        photos.unshift(...placed);
      }

      // One retry of the stored composition before a write gives up on it.
      async function reloadPhotoRoster(pid) {
        try {
          const files = await listProjectFilesOrNull(pid);
          if (!files) return false;
          const read = await readPhotoRoster(pid, files);
          if (!read.ok) return false;
          rosterUnread = false;
          if (read.posts) savedPostPhotos = Object.assign({}, read.posts, savedPostPhotos);
          if (!lastSavedDraft && read.draft) lastSavedDraft = read.draft;
          await applyRosterPhotos(pid, files, read.order, postPickRun);
          renderPhotoList();
          renderPreview();
          return true;
        } catch (_) { return false; }
      }

      // #10578 1: opening a saved post swaps the photo box to that post's photos.
      async function showPhotosForPost(fileId) {
        postPickRun += 1;
        const mine = postPickRun;
        openedPostId = String(fileId);
        const pid = councilProject.get();
        photos.length = 0;
        unreadablePhotos = [];
        pendingRemove = null;
        // The roster may still be on its way; the post's own list rides in it.
        if (rosterLoadPromise) { try { await rosterLoadPromise; } catch (_) { /* keep going */ } }
        if (mine !== postPickRun) return;
        const entries = savedPostPhotos && savedPostPhotos[String(fileId)];
        if (Array.isArray(entries) && entries.length && pid) {
          const files = await listProjectFilesOrNull(pid);
          if (mine !== postPickRun) return;
          for (const entry of entries) {
            if (!entry || !entry.fileId) continue;
            const fid = String(entry.fileId);
            if (photos.some((p) => String(p.id) === fid)
              || unreadablePhotos.some((u) => String(u.fileId) === fid)) continue;
            const meta = files ? files.find((f) => String(f.id) === fid) : null;
            // A listed file that is gone was deleted and leaves the post; a
            // photo that exists but cannot be read right now stays.
            if (files && !meta) continue;
            const dataUrl = await fetchOriginalDataUrl(pid, fid).catch(() => null);
            if (mine !== postPickRun) return;
            if (!dataUrl) {
              unreadablePhotos.push({
                fileId: fid, name: (meta && meta.name) || entry.name || "",
                position: entry.position || "auto",
              });
              continue;
            }
            photos.push({
              id: fid, name: (meta && meta.name) || entry.name || "", dataUrl: dataUrl,
              position: entry.position || "auto",
            });
          }
        }
        renderPhotoList();
        renderPreview();
      }

      // #10579 뒤처리 가: a photo any saved post still names — this post included —
      // stays in the project. It only leaves the screen, and that post keeps its
      // own record until it is saved again.
      function photoUsedBySavedPost(photoId) {
        const fid = String(photoId);
        return Object.keys(savedPostPhotos).some((key) => {
          const list = savedPostPhotos[key];
          return Array.isArray(list) && list.some((e) => e && String(e.fileId) === fid);
        });
      }

      function showPhotoSharedNotice() {
        photoTrashNotice.className = "council-tool-notice council-photo-trash-notice";
        if (photoTrashNotice.dataset) delete photoTrashNotice.dataset.tone;
        photoTrashNotice.textContent = "이 글에서 사진을 뺐습니다. 저장한 글에는 그대로 있습니다.";
        photoTrashNotice.hidden = false;
      }

      function renderPhotoList() {
        photoCount.textContent = photos.length + "장";
        photoNote.textContent = photoNoteText();
        photoList.replaceChildren();
        photos.forEach((item, index) => {
          const li = el("li", "council-photo-item");
          const img = document.createElement("img");
          img.className = "council-photo-thumb";
          img.src = item.dataUrl;
          img.alt = item.name;
          const nameSpan = el("span", "council-photo-name", item.name);
          const controls = el("div", "council-photo-controls");
          if (platform === "blog") {
            const posLabel = el("label", "council-photo-pos");
            const sel = document.createElement("select");
            sel.setAttribute("aria-label", "삽입 위치");
            sel.className = "council-photo-pos-select";
            sel.dataset.photoId = String(item.id);
            const opts = [["auto", "자동"], ["0", "맨 앞"], ["end", "문단 끝"]];
            opts.forEach(([v, t]) => { const o = document.createElement("option"); o.value = v; o.textContent = t; sel.appendChild(o); });
             sel.value = item.position;
             sel.addEventListener("change", async () => { item.position = sel.value; renderPreview(); await writePhotoRoster(councilProject.get()); });
            posLabel.appendChild(sel);
            controls.appendChild(posLabel);
          }
          const up = el("button", "council-photo-move", "↑"); up.type = "button"; up.dataset.move = "-1"; up.dataset.photoId = String(item.id);
          const down = el("button", "council-photo-move", "↓"); down.type = "button"; down.dataset.move = "1"; down.dataset.photoId = String(item.id);
          up.disabled = index === 0;
          down.disabled = index === photos.length - 1;
          const del = el("button", "council-photo-remove", "삭제"); del.type = "button"; del.dataset.photoId = String(item.id); del.dataset.action = "remove";
          controls.append(up, down, del);
          li.append(img, nameSpan, controls);
          photoList.appendChild(li);
          if (pendingRemove && String(pendingRemove.id) === String(item.id)) {
            const confirm = el("li", "council-photo-confirm");
            confirm.dataset.photoId = String(item.id);
            confirm.appendChild(el("span", "council-photo-confirm-text", "'" + item.name + "' 사진을 지울까요?"));
            const yes = el("button", "council-photo-confirm-yes", "지우기");
            yes.type = "button"; yes.dataset.action = "confirm-remove"; yes.dataset.photoId = String(item.id);
            const no = el("button", "council-photo-confirm-no", "취소");
            no.type = "button"; no.dataset.action = "cancel-remove"; no.dataset.photoId = String(item.id);
            confirm.append(yes, no);
            photoList.appendChild(confirm);
          }
        });
      }

      function showPhotoTrashNotice(removed) {
        photoTrashNotice.className = "council-tool-notice council-photo-trash-notice";
        if (photoTrashNotice.dataset) delete photoTrashNotice.dataset.tone;
        photoTrashNotice.textContent = "사진을 지웠습니다. 30일 동안 되돌릴 수 있습니다.";
        const undo = el("button", "council-photo-trash-undo", "되돌리기");
        undo.type = "button";
        undo.addEventListener("click", () => { void restoreRemovedPhoto(removed); });
        photoTrashNotice.appendChild(undo);
        photoTrashNotice.hidden = false;
      }

      function hidePhotoTrashNotice() {
        photoTrashNotice.className = "council-tool-notice council-photo-trash-notice";
        if (photoTrashNotice.dataset) delete photoTrashNotice.dataset.tone;
        photoTrashNotice.textContent = "";
        photoTrashNotice.hidden = true;
      }

      function showPhotoRestoreFailure(removed) {
        // Same failure band shape as the save failure: ! + 다시 시도.
        photoTrashNotice.className = "council-tool-notice council-notice-error council-photo-trash-notice";
        photoTrashNotice.dataset.tone = "error";
        photoTrashNotice.textContent = "사진을 되돌리지 못했습니다. 잠시 후 다시 시도해 주세요.";
        const retry = el("button", "council-notice-retry", "다시 시도");
        retry.type = "button";
        retry.addEventListener("click", () => { void restoreRemovedPhoto(removed); });
        photoTrashNotice.appendChild(retry);
        photoTrashNotice.hidden = false;
      }

      async function restoreRemovedPhoto(removed) {
        const pid = councilProject.get();
        if (!pid || !removed || !removed.id) return;
        const restored = await restoreProjectFile(pid, removed.id);
        if (!restored) { showPhotoRestoreFailure(removed); return; }
        if (!photos.some((p) => String(p.id) === String(removed.id))) {
          const at = Math.max(0, Math.min(Number(removed.index) || 0, photos.length));
          photos.splice(at, 0, {
            id: removed.id, name: removed.name, dataUrl: removed.dataUrl,
            position: removed.position || "auto",
          });
        }
        hidePhotoTrashNotice();
        renderPhotoList();
        renderPreview();
        await writePhotoRoster(pid);
      }

      photoList.addEventListener("click", async (ev) => {
        const target = ev.target;
        if (!target || !target.dataset) return;
        const action = target.dataset.action;
        if (action === "cancel-remove") {
          pendingRemove = null;
          renderPhotoList();
          return;
        }
        if (action === "confirm-remove") {
          const id = String(target.dataset.photoId);
          const index = photos.findIndex((p) => String(p.id) === id);
          if (index < 0) { pendingRemove = null; renderPhotoList(); return; }
          const item = photos[index];
          const removed = {
            id: item.id, name: item.name, dataUrl: item.dataUrl,
            position: item.position, index: index,
          };
          const pid = councilProject.get();
          // A photo a saved post still names stays in the project.
          const shared = photoUsedBySavedPost(id);
          if (item.id && pid && !shared) {
            const gone = await deleteProjectFile(pid, item.id).catch(() => false);
            if (!gone) {
              showInlineNotice(photoFailure, "사진 삭제 실패: " + item.name, "error");
              return;
            }
            if (photoNoticeKind !== "upload") setNotice(photoFailure, "");
          }
          photos.splice(index, 1);
          unreadablePhotos = unreadablePhotos.filter((u) => String(u.fileId) !== String(id));
          pendingRemove = null;
          renderPhotoList();
          renderPreview();
          if (shared) showPhotoSharedNotice();
          else if (item.id && pid) showPhotoTrashNotice(removed);
          // Every durable composition change (reorder and removal here,
          // insertion positions on the selects) rewrites the roster file, so
          // the order and the blog insertion positions outlive the session.
          await writePhotoRoster(pid);
          return;
        }
        // Stored photos carry server ids like "file_<hex>"; local-only rows
        // carry numeric ids. Compare as strings so both resolve.
        const id = String(target.dataset.photoId);
        const index = photos.findIndex((p) => String(p.id) === id);
        if (index < 0) return;
        if (target.dataset.move) {
          const to = index + Number(target.dataset.move);
          if (to < 0 || to >= photos.length) return;
          const [moved] = photos.splice(index, 1);
          photos.splice(to, 0, moved);
        } else if (action === "remove") {
          // Ask on a line right under this row; nothing is deleted until 지우기.
          pendingRemove = { id: id };
          renderPhotoList();
          return;
        } else {
          return;
        }
        renderPhotoList();
        renderPreview();
        await writePhotoRoster(councilProject.get());
      });

      // #5728/#5895: with a linked PC, 사진 추가 reuses the shared 가져오기
      // dialog and the picked PC file is read through /api/pc/file into this
      // very upload pipeline. Without a linked PC the local picker stays — it
      // works on a phone too.
      const PC_PHOTO_FORMATS = "사진은 PNG·JPG·WEBP만 추가할 수 있어요: ";
      function photoBytesType(bytes) {
        const head = bytes && bytes.length >= 12 ? bytes : null;
        if (!head) return null;
        if (head[0] === 0x89 && head[1] === 0x50 && head[2] === 0x4e && head[3] === 0x47) return "image/png";
        if (head[0] === 0xff && head[1] === 0xd8 && head[2] === 0xff) return "image/jpeg";
        const riff = String.fromCharCode(head[0], head[1], head[2], head[3]);
        const form = String.fromCharCode(head[8], head[9], head[10], head[11]);
        if (riff === "RIFF" && form === "WEBP") return "image/webp";
        return null;
      }
      async function importPickedPhoto(picked) {
        if (!picked || !picked.fileId) return;
        const name = picked.name || "사진";
        let bytes;
        try {
          const res = await fetch(
            "/api/pc/file?dispatch_id=" + encodeURIComponent(picked.fileId),
            { credentials: "include", cache: "no-store" },
          );
          if (!res.ok) throw new Error("http_" + res.status);
          bytes = new Uint8Array(await (await res.blob()).arrayBuffer());
        } catch (error) {
          const matched = /^http_(\d+)$/.exec(String((error && error.message) || ""));
          const status = matched ? Number(matched[1]) : 0;
          const why = status === 0 ? GEN_OFFLINE_COPY : (GEN_ERROR_COPY[status] || "잠시 후 다시 시도해 주세요.");
          setNotice(notice, "PC에서 사진을 가져오지 못했습니다: " + name + " — " + why, "error");
          return;
        }
        const type = photoBytesType(bytes);
        if (!type) { setNotice(notice, PC_PHOTO_FORMATS + name, "error"); return; }
        if (typeof File !== "function") return;
        await addPhotoFiles([new File([bytes], name, { type: type })]);
      }
      // #10579 1: a medium with no post of its own hides the result box and says
      // so in one line — the other medium's text never shows under its title.
      function anotherMediumHasPost() {
        return SNS_PLATFORMS.some((key) => key !== platform && !!String(snsPosts[key].text || "").trim());
      }
      // #10579 6: the '아직 없습니다' line sits where the result would appear,
      // and only when another medium already holds a post and nothing is being built.
      function refreshEmptyLine() {
        const has = !!String(snsPosts[platform].text || "").trim();
        const show = !has && anotherMediumHasPost() && !busy;
        emptyLine.hidden = !show;
        emptyLine.textContent = show ? (tabNames[platform] + " 글은 아직 없습니다.") : "";
      }
      function paintPost() {
        const rec = snsPosts[platform];
        const text = String(rec.text || "");
        output.value = text;
        if (typeof output.__growResult === "function") output.__growResult();
        result.hidden = !text.trim();
        offtopic.hidden = !rec.offtopic;
        // The screen always matches the button name — preview or edit — on
        // every tab switch, never an edit box under '고치기'.
        showSnsView(snsEditing);
        refreshEmptyLine();
      }

      // #10579 4: each medium judges its own post against the event words it
      // was built with, and keeps that verdict when the owner moves tabs.
      function evaluateOfftopic(key) {
        const rec = snsPosts[key];
        if (!rec) return;
        rec.offtopic = resultMissesTopic(rec.text, rec.topicWords || []);
        if (key === platform) offtopic.hidden = !rec.offtopic;
      }

      // #10579 8: a check mark (never colour alone) plus a spoken "글 있음".
      function refreshTabMarks() {
        SNS_PLATFORMS.forEach((key) => {
          const b = snsTabs[key];
          if (!b) return;
          const has = !!String(snsPosts[key].text || "").trim();
          if (has) b.classList.add("has-post"); else b.classList.remove("has-post");
          const old = b.querySelector(".council-sns-tab-check");
          if (has && !old) {
            const check = el("span", "council-sns-tab-check", "✓");
            check.setAttribute("aria-hidden", "true");
            const say = el("span", "council-visually-hidden", " 글 있음");
            b.append(check, say);
          } else if (!has && old) {
            old.remove();
            const say = b.querySelector(".council-visually-hidden");
            if (say) say.remove();
          }
        });
      }

      function setPlatform(key) {
        if (!snsPosts[key]) return;
        platform = key;
        Object.keys(snsTabs).forEach((k) => {
          const on = k === key;
          if (on) snsTabs[k].classList.add("active"); else snsTabs[k].classList.remove("active");
          snsTabs[k].setAttribute("aria-pressed", on ? "true" : "false");
        });
        title.textContent = tabNames[key] + " 게시글";
        paintPost();
        renderPhotoList();
        renderPreview();
        refreshSave();
      }

      // The two entry points are named by where the photo is: 사진 추가 opens the
      // device picker, or the PC window once a PC is linked (then it reads
      // "내 PC에서 추가" and the device picker moves to the second button).
      function reflectPhotoSources(linked) {
        photoAdd.textContent = linked ? "내 PC에서 추가" : "사진 추가";
        photoAddLocal.hidden = !linked;
      }
      photoAdd.addEventListener("click", async () => {
        const linked = await pcLinked();
        reflectPhotoSources(linked === true);
        if (linked !== true) { photoInput.click(); return; }
        let component;
        try { component = await loadPcExchange(); } catch (_) { component = null; }
        if (!component || typeof component.open !== "function") { photoInput.click(); return; }
        component.open({ mode: "import", onSelect: (picked) => { void importPickedPhoto(picked); } });
      });
      photoAddLocal.addEventListener("click", () => { photoInput.click(); });
      // The PC check runs when the SNS tool is opened (onOpen), never at page load.
      snsPhotoSources = reflectPhotoSources;
      async function addPhotoFiles(pickedFiles) {
        const files = Array.from(pickedFiles || []);
        const failed = [];
        let added = 0;
        for (const file of files) {
          if (!file || String(file.type || "").indexOf("image/") !== 0) continue;
          // A photo joins the composition only once the project-file upload
          // succeeded — the thumbnail and the stored original are the same
          // bytes, and a failed upload never looks "saved".
          const pid = await councilProject.ensure();
          if (!pid) { failed.push(file.name); continue; }
          const prepared = await preparePhoto(file);
          if (!prepared) { failed.push(file.name); continue; }
          const stored = await uploadProjectImage(pid, prepared.blob, file.name, prepared.type).catch(() => null);
          if (!stored) { failed.push(file.name); continue; }
          photos.push({ id: stored.id, name: file.name, dataUrl: prepared.dataUrl, position: "auto" });
          added += 1;
        }
        photoInput.value = "";
        renderPhotoList();
        renderPreview();
        if (failed.length) {
          photoNoticeKind = "upload";
          showInlineNotice(photoFailure, "사진 저장 실패: " + failed.join(", "), "error");
        } else if (photoNoticeKind === "upload") {
          photoNoticeKind = "";
          setNotice(photoFailure, "");
        }
        // A photo that landed is part of the durable composition as soon as
        // its upload finished — even when another photo in the same pick did
        // not upload. The upload failure notice stays on screen.
        if (added || !failed.length) await writePhotoRoster(councilProject.get());
      }
      photoInput.addEventListener("change", () => { void addPhotoFiles(photoInput.files); });

      function postIsUnsaved(key) {
        const rec = snsPosts[key];
        // A medium that failed holds no post: it is neither counted nor saved.
        if (rec.failed) return false;
        const text = String(rec.text || "").trim();
        return !!text && text !== String(rec.savedText || "").trim();
      }

      function blogParagraphs(text) {
        return String(text || "").split(new RegExp("\\n\\s*\\n")).filter((p) => p.trim());
      }

      function interleaveBlog(text) {
        const parts = blogParagraphs(text);
        if (!photos.length) return parts.map((p) => ({ type: "text", value: p }));
        const out = [];
        if (photos.some((p) => p.position === "0")) {
          photos.filter((p) => p.position === "0").forEach((p) => out.push({ type: "photo", value: p }));
        }
        parts.forEach((para, i) => {
          out.push({ type: "text", value: para });
          photos.forEach((p) => {
            if (p.position === "auto") { if (i === Math.min(photos.indexOf(p), Math.max(parts.length - 1, 0))) out.push({ type: "photo", value: p }); }
            else if (p.position === "end") { if (i === parts.length - 1) out.push({ type: "photo", value: p }); }
            else if (String(i + 1) === String(p.position)) { out.push({ type: "photo", value: p }); }
          });
        });
        return out;
      }

      // #10640 3: '#낱말' 하나가 줄 끝에서 갈라지지 않게 미리보기에서만
      // 덩어리로 묶는다. 글자는 한 글자도 바꾸지 않는다(복사·저장은 원문 그대로).
      function previewTextPara(text) {
        const p = el("p", "council-preview-para");
        String(text).split(/(#[^\s#]+)/g).forEach((part) => {
          if (!part) return;
          // '#' 한 글자짜리 조각은 해시태그가 아니다.
          const isTag = part.charAt(0) === "#" && part.length > 1 && !/\s/.test(part); // tier-limit-keep: 3 받는 쪽 한계 — '#' 한 글자 조각은 해시태그가 아니다
          // 한 줄보다 긴 해시태그만 제 안에서 나뉘게 한다(long 은 break-all).
          const longTag = isTag && part.length > 14; // tier-limit-keep: 3 받는 쪽 한계 — 한 줄(약 20자)보다 긴 해시태그만 나뉜다
          const cls = isTag ? (longTag ? "council-preview-tag council-preview-tag-long" : "council-preview-tag") : null;
          p.appendChild(el("span", cls, part));
        });
        return p;
      }

      function renderPreview() {
        const box = previewBox;
        if (!box || box.hidden) return;
        box.replaceChildren();
        const text = output.value || "";
        if (platform === "blog") {
          interleaveBlog(text).forEach((seg) => {
            // #10640 3: 블로그 미리보기 글에도 같은 해시태그 묶기를 쓴다.
            // 사진 넣는 자리와 문단 모양은 그대로다.
            if (seg.type === "text") { box.appendChild(previewTextPara(seg.value)); }
            else { const im = document.createElement("img"); im.className = "council-preview-photo"; im.src = seg.value.dataUrl; im.alt = seg.value.name; box.appendChild(im); }
          });
        } else {
          if (text.trim()) { box.appendChild(previewTextPara(text)); }
          const grid = el("div", "council-sns-media-grid" + (platform === "instagram" ? " insta" : ""));
          photos.forEach((ph) => { const im = document.createElement("img"); im.src = ph.dataUrl; im.alt = ph.name; grid.appendChild(im); });
          box.appendChild(grid);
        }
        const note = el("p", "council-photo-note", "미리보기는 초안 구성 확인용입니다. 실제 SNS 자동 게시 기능이 아닙니다.");
        box.appendChild(note);
      }

      renderPhotoList();

      const formActions = el("div", "council-form-actions");
      const submitBtn = el("button", "council-generate", "초안 생성");
      submitBtn.type = "submit";
      submitBtn.id = "councilSnsGenerate";
      // #10579 2: the main button stays '초안 생성' (one medium); the outlined
      // second button asks for all three in one press.
      const batchBtn = el("button", "council-generate-secondary", "세 매체 한 번에");
      batchBtn.type = "button";
      batchBtn.id = "councilSnsGenerateAll";
      formActions.append(submitBtn, batchBtn);
      form.appendChild(formActions);
      // #10579: '세 매체 한 번에' over unsaved posts asks right here, in the
      // same shape as '새 글 시작', and leaves the form fields and photos alone.
      const batchConfirm = el("div", "council-sns-newpost-confirm");
      batchConfirm.id = "councilSnsBatchConfirm";
      batchConfirm.hidden = true;
      batchConfirm.setAttribute("role", "group");
      batchConfirm.appendChild(el("p", "council-sns-newpost-text", "저장하지 않은 글이 있습니다. 새로 만들까요?"));
      const batchYes = el("button", "council-sns-newpost-yes", "새로 만들기");
      batchYes.type = "button";
      batchYes.id = "councilSnsBatchYes";
      const batchNo = el("button", "council-sns-newpost-no", "취소");
      batchNo.type = "button";
      batchNo.id = "councilSnsBatchNo";
      batchConfirm.append(batchYes, batchNo);
      form.appendChild(batchConfirm);
      positionReference(form, refFieldset, formActions);

      const notice = noticeLine("councilSnsNotice");
      const previewBox = el("div", "council-sns-preview");
      previewBox.id = "councilSnsPreview";
      previewBox.hidden = true;
      const editBtn = el("button", "council-sns-edit council-result-action", "고치기");
      editBtn.type = "button";
      editBtn.id = "councilSnsEdit";
      // #10578 1: a next post starts from a blank form — the previous post's
      // photos and text never leak into it. Saved posts and photos stay.
      // #10579 뒤처리 나: 옆의 '고치기'와 같은 테두리·바탕을 쓴다(다섯 모양 모두).
      const newPostBtn = el("button", "council-sns-edit", "새 글 시작");
      newPostBtn.type = "button";
      newPostBtn.id = "councilSnsNewPost";
      const newPostConfirm = el("div", "council-sns-newpost-confirm");
      newPostConfirm.id = "councilSnsNewPostConfirm";
      newPostConfirm.hidden = true;
      newPostConfirm.setAttribute("role", "group");
      newPostConfirm.appendChild(el("p", "council-sns-newpost-text", "저장하지 않은 글이 있습니다. 새로 시작할까요?"));
      const newPostYes = el("button", "council-sns-newpost-yes", "새로 시작");
      newPostYes.type = "button";
      const newPostNo = el("button", "council-sns-newpost-no", "취소");
      newPostNo.type = "button";
      newPostConfirm.append(newPostYes, newPostNo);
      const snsView = el("div", "council-sns-view");
      const snsViewActions = el("div", "council-sns-view-actions");
      snsViewActions.append(newPostBtn, editBtn);
      snsView.append(snsViewActions, newPostConfirm, previewBox);
      let snsEditing = false;
      const showSnsView = (editing) => {
        snsEditing = !!editing;
        output.hidden = !snsEditing;
        previewBox.hidden = snsEditing;
        editBtn.textContent = snsEditing ? "미리보기로" : "고치기";
        editBtn.setAttribute("aria-pressed", snsEditing ? "true" : "false");
        // The textarea is hidden while the preview shows, so its scrollHeight
        // was 0 when the answer arrived. Resize once it becomes visible.
        if (snsEditing && typeof output.__growResult === "function") output.__growResult();
        if (!snsEditing) renderPreview();
      };
      editBtn.addEventListener("click", () => showSnsView(!snsEditing));
      const panel = resultPanel({
        id: "councilSnsResult", outputId: "councilSnsOutput", rows: 12,
        titleNode: title, afterOutput: snsView, copyId: "councilSnsCopy",
        saveId: "councilSnsSave", downloadId: "councilSnsDownload",
        downloadHwpxId: "councilSnsDownloadHwpx", downloadDocxId: "councilSnsDownloadDocx",
        pcSaveId: "councilSnsPcSave",
      });
      const { result, output, copyBtn: copyB, saveBtn, dlHwpxBtn: dlHwpxB, dlDocxBtn: dlDocxB, dlBtn: dlB, pcSaveBtn, offtopic } = panel;
      // #10579 1: hand edits stay with the medium they were typed in, and so
      // does the 'other topic' notice that belongs to that post.
      output.addEventListener("input", () => {
        const rec = snsPosts[platform];
        rec.text = output.value;
        rec.offtopic = resultMissesTopic(rec.text, rec.topicWords || []);
        offtopic.hidden = !rec.offtopic;
        result.hidden = !String(rec.text || "").trim();
        refreshEmptyLine();
        refreshTabMarks();
        refreshSave();
      });
      // #10579 5: any medium with unsaved text asks before 새 글 시작 clears all three.
      function hasUnsavedResult() {
        return SNS_PLATFORMS.some((key) => postIsUnsaved(key));
      }
      function startNewPost() {
        newPostConfirm.hidden = true;
        ["event", "whenwhere", "content", "memo", "audience"].forEach((name) => {
          const field = form.querySelector("[name=" + name + "]");
          if (!field) return;
          field.value = "";
          if (field.getAttribute && field.getAttribute("aria-invalid") === "true") clearRequiredHint(field);
        });
        SNS_PLATFORMS.forEach((key) => { snsPosts[key] = snsPost(); });
        output.value = "";
        result.hidden = true;
        showSnsView(true);
        paintPost();
        refreshTabMarks();
        photos.length = 0;
        unreadablePhotos = [];
        pendingRemove = null;
        openedPostId = null;
        // A read still on its way must not land in this blank post.
        postPickRun += 1;
        renderPhotoList();
        renderPreview();
        lastSavedDraft = null;
        offtopic.hidden = true;
        refreshSave();
        const eventField = form.querySelector("[name=event]");
        if (eventField && typeof eventField.focus === "function") eventField.focus();
        // The blank composition is written down, so a re-entry stays empty.
        void writePhotoRoster(councilProject.get());
      }
      newPostBtn.addEventListener("click", () => {
        if (hasUnsavedResult()) { newPostConfirm.hidden = false; return; }
        startNewPost();
      });
      newPostYes.addEventListener("click", () => startNewPost());
      newPostNo.addEventListener("click", () => { newPostConfirm.hidden = true; });

      // 저장한 SNS 글도 다시 열 수 있다 — 축사 목록과 같은 프로젝트 파일 규칙.
      const savedList = el("div", "council-saved-list");
      savedList.id = "councilSnsSaved";
      // #10579 1: the '아직 없습니다' line sits with the result area, not in the
      // form, so the form keeps the height it had.
      host.replaceChildren(form, emptyLine, notice, result, savedList);

      async function refreshSnsList() {
        const pid = await councilProject.ensure();
        if (!pid) return;
        const files = await listProjectFiles(pid);
        const drafts = files
          .filter(isTextDocument)
          .filter((f) => hasDocKind(f, "sns") || (!(f && f.doc_kind) && isSnsPostFile(f)))
          .filter(sameCountry);
        savedList.replaceChildren();
        savedList.appendChild(el("h3", null, "저장된 SNS 글"));
        if (!drafts.length) {
          savedList.appendChild(el("p", "council-empty", "저장된 SNS 글이 없습니다."));
          savedList.appendChild(el("p", "council-empty-hint", "초안을 만든 뒤 저장하면 여기 모입니다."));
          return;
        }
        const ul = document.createElement("ul");
        savedList.appendChild(ul);
        addPagedSavedRows(savedList, ul, drafts, (f) => {
          const li = el("li", "council-saved-item");
          const btn = el("button", "council-saved-open");
          applySavedFileCaption(btn, f);
          btn.title = f.name;
          btn.type = "button";
          btn.addEventListener("click", async () => {
            const content = await fetchProjectFile(pid, f.id);
            if (typeof content !== "string") {
              setNotice(notice, "저장된 SNS 글의 본문을 읽을 수 없습니다.", "error");
              return;
            }
            const savedName = storedName(f) || f.name || "";
            // An older read still in flight must not overwrite what was opened.
            postPickRun += 1;
            newPostConfirm.hidden = true;
            offtopic.hidden = true;
            // #10579 6: a saved post opens in its own medium's place only; the
            // other two keep whatever they were holding.
            const savedPlatform = snsPlatformFromSavedName(savedName) || platform;
            const rec = snsPosts[savedPlatform];
            rec.text = content;
            rec.savedText = content;
            rec.savedName = savedName || null;
            rec.savedId = String(f.id);
            rec.offtopic = false;
            rec.failed = false;
            rec.topicWords = [];
            result.hidden = false;
            setPlatform(savedPlatform);
            showSnsView(false);
            refreshTabMarks();
            // #10578 1: the post brings its own photos (an older post without a
            // record leaves the photo box empty). No photo file is deleted.
            void showPhotosForPost(f.id);
            // The reopened post's own text, platform and tone become the saved
            // draft that rides the next roster write.
            lastSavedDraft = { text: content, platform: savedPlatform, tone: toneSel.value, postId: String(f.id) };
            refreshSave();
            setNotice(notice, f.name + "를 열었습니다. 같은 이름으로 저장하면 새 이름/덮어쓰기를 묻습니다.", "info");
          });
          li.appendChild(btn);
          return li;
        });
      }

      // #5728: re-entry restores the persisted composition ONCE, at build
      // time — before any interaction with the photo list. The stored image
      // files are the originals; when the roster file exists it fixes the
      // order and the blog insertion positions, and photos it does not
      // mention still surface after it so nothing the owner stored
      // vanishes. A roster that carries a saved draft (version 2) also
      // restores the draft text and switches to the platform it was saved
      // under.
      rosterLoadPromise = (async () => {
        try {
          const pid = await councilProject.ensure();
          if (!pid) { rosterUnread = true; return; }
          const pickAtStart = postPickRun;
          const files = await listProjectFilesOrNull(pid);
          // A failed list is not an empty project: keep the composition unread
          // so no write replaces the stored roster with an empty one.
          if (!files) { rosterUnread = true; return; }
          const read = await readPhotoRoster(pid, files);
          if (!read.ok) { rosterUnread = true; return; }
          rosterUnread = false;
          // #10578 1: the saved posts' photos ride in the roster (v3); v1/v2 stay readable.
          if (read.posts) savedPostPhotos = read.posts;
          const savedDraft = read.draft;
          // '새 글 시작' or an opened post while this read was on its way wins:
          // the late answer never lands in that screen.
          if (pickAtStart !== postPickRun) return;
          if (savedDraft) {
            // The draft comes back with the platform it was written for;
            // photos restore after this so the preview is coherent. It also
            // rides future roster rewrites, so a later photo change never
            // silently drops the saved text.
            lastSavedDraft = savedDraft;
            if (savedDraft.postId) openedPostId = String(savedDraft.postId);
            if (savedDraft.tone) {
              const toneOptions = Array.from(toneSel.querySelectorAll("option")).map((o) => o.value);
              if (toneOptions.indexOf(savedDraft.tone) >= 0) toneSel.value = savedDraft.tone;
            }
            // #10579 7: re-entry brings back the one post that was saved last,
            // in the medium it belonged to.
            const draftKey = snsPosts[savedDraft.platform] ? savedDraft.platform : platform;
            const draftRec = snsPosts[draftKey];
            draftRec.text = savedDraft.text;
            // A restored draft counts as unsaved, as it always has: 새 글 시작
            // asks before clearing it.
            draftRec.failed = false;
            result.hidden = false;
            setPlatform(draftKey);
            showSnsView(false);
            refreshTabMarks();
            refreshSave();
          }
          // Only the photos the roster names come back. A stale image file the
          // owner removed from the composition never resurrects itself just
          // because it is still stored in the project.
          await applyRosterPhotos(pid, files, read.order, pickAtStart);
          if (pickAtStart !== postPickRun) return;
          renderPhotoList();
          renderPreview();
        } catch (_) { rosterUnread = true; }
      })();

      let busy = false;
      // #10579 4: '세 글 모두 저장' exists only while two or more posts are unsaved.
      let saveAllBtn = null;
      function refreshSaveAll() {
        const unsaved = SNS_PLATFORMS.filter((key) => postIsUnsaved(key)).length;
        if (unsaved < SNS_SAVE_ALL_MIN) {
          if (saveAllBtn && saveAllBtn.parentNode) saveAllBtn.parentNode.removeChild(saveAllBtn);
          saveAllBtn = null;
          return;
        }
        if (!saveAllBtn) {
          saveAllBtn = el("button", "council-save council-result-action", "");
          saveAllBtn.type = "button";
          saveAllBtn.id = "councilSnsSaveAll";
          saveAllBtn.addEventListener("click", () => { void saveAllPosts(); });
          if (saveBtn.parentNode) {
            saveBtn.parentNode.insertBefore(saveAllBtn, saveBtn.nextElementSibling || null);
          }
        }
        saveAllBtn.textContent = unsaved === SNS_PLATFORMS.length ? "세 글 모두 저장" : "두 글 모두 저장";
        saveAllBtn.disabled = busy;
      }
      function refreshSave() {
        const rec = snsPosts[platform];
        saveBtn.disabled = busy || rec.failed || !String(rec.text || "").trim();
        refreshSaveAll();
      }
      // #10579 5: failed mediums still waiting for their own retry. Pressing one
      // row drops only that row; the other rows come back after the retry's
      // notice (building, finished) and stay clickable.
      let pendingFailureRows = [];
      function paintFailureRows() {
        if (!pendingFailureRows.length) return;
        const shown = pendingFailureRows.slice();
        showSnsFailureRows(notice, shown, (row) => {
          pendingFailureRows = pendingFailureRows.filter((item) => item !== row);
        });
      }
      function setFailureRows(rows) {
        pendingFailureRows = rows.slice();
        paintFailureRows();
      }
      function generationFailureRow(key) {
        return {
          text: tabNames[key] + " 글을 만들지 못했습니다.",
          action: { label: tabNames[key] + " 다시 만들기", run: () => runGeneration(key, true) },
        };
      }
      function saveFailureRow(key) {
        return {
          text: tabNames[key] + " 글을 저장하지 못했습니다.",
          action: { label: "다시 시도", run: () => saveAllPosts([key], true) },
        };
      }
      // One medium's own draft: the answer lands in the medium that asked for it,
      // even when the owner has moved to another tab in the meantime.
      function setPostText(key, text) {
        const rec = snsPosts[key];
        rec.text = String(text || "");
        if (key === platform) {
          setResultValue(output, rec.text);
          result.hidden = !rec.text.trim();
          refreshEmptyLine();
        }
      }

      async function runGeneration(targetKey, keepFailureRows) {
        if (busy) return;
        const target = snsPosts[targetKey] ? targetKey : platform;
        const rec = snsPosts[target];
        if (!keepFailureRows) pendingFailureRows = [];
        busy = true;
        rec.savedName = "";
        rec.savedId = null;
        const eventField = form.querySelector("[name=event]");
        // #10579 4: this medium keeps the event words it was built with, so a
        // later hand edit still judges its own post in its own tab.
        rec.topicWords = eventTopicWords(eventField ? eventField.value : "");
        const originalSubmitLabel = beginGeneration(submitBtn);
        // #10579 7: only this button says '생성 중…'; the other is blocked as is.
        batchBtn.disabled = true;
        const stopClock = startGenerationClock(submitBtn, notice);
        rec.failed = false;
        rec.offtopic = false;
        rec.savedText = "";
        newPostConfirm.hidden = true;
        batchConfirm.hidden = true;
        refreshSave();
        refreshEmptyLine();
        try {
          const answer = await apiChat(
            buildSnsPrompt(form, target, photos, pcSection ? pcSection.read() : ""), "sns",
            (partial) => {
              rec.offtopic = false;
              setPostText(target, cleanSnsDraft(partial));
              if (target === platform) showSnsView(false);
              refreshTabMarks();
            },
          );
          setPostText(target, cleanSnsDraft(answer));
          rec.failed = false;
          evaluateOfftopic(target);
          refreshTabMarks();
          if (target === platform) {
            showSnsView(false);
            finishGeneration(notice, result);
          } else {
            markUnsaved();
            setNotice(notice, tabNames[target] + " 글을 만들었습니다.", "success");
          }
        } catch (err) {
          rec.failed = true;
          rec.offtopic = false;
          if (target === platform) offtopic.hidden = true;
          setNoticeWithRetry(notice, generationFailureText(err), () => runGeneration(target, true));
          // A retry that failed again keeps its own row, so it can be tried once more.
          if (keepFailureRows && !pendingFailureRows.some((row) => row.text === generationFailureRow(target).text)) {
            pendingFailureRows = pendingFailureRows.concat([generationFailureRow(target)]);
          }
          if (target === platform && !String(rec.text || "").trim()) {
            result.hidden = true;
            showSnsView(true);
          }
        } finally {
          stopClock();
          busy = false;
          endGeneration(submitBtn, originalSubmitLabel);
          batchBtn.disabled = false;
          refreshSave();
          refreshTabMarks();
          refreshEmptyLine();
          paintFailureRows();
        }
      }

      // #10579 3: the three prompts come from the form and the photos as they
      // were when the button was pressed, so typing on never mixes in. The
      // media are asked for one at a time — never together.
      async function runBatchGeneration() {
        if (busy) return;
        busy = true;
        newPostConfirm.hidden = true;
        batchConfirm.hidden = true;
        pendingFailureRows = [];
        const refs = pcSection ? pcSection.read() : "";
        const prompts = SNS_PLATFORMS.map((key) => ([key, buildSnsPrompt(form, key, photos.slice(), refs)]));
        // #10579 4: the event words are read once, at the start, and kept per medium.
        const eventField = form.querySelector("[name=event]");
        const startWords = eventTopicWords(eventField ? eventField.value : "");
        // #10579 2: all three start empty, so a medium that fails stays blank
        // instead of holding the previous event's post.
        SNS_PLATFORMS.forEach((key) => {
          const rec = snsPosts[key];
          rec.text = "";
          rec.savedText = "";
          rec.savedName = "";
          rec.savedId = null;
          rec.offtopic = false;
          rec.failed = false;
          rec.topicWords = startWords.slice();
        });
        setResultValue(output, "");
        result.hidden = true;
        offtopic.hidden = true;
        refreshTabMarks();
        // #10579 7: only this button says '생성 중…'; '초안 생성' is blocked as is.
        const originalBatchLabel = beginGeneration(batchBtn);
        submitBtn.disabled = true;
        refreshSave();
        refreshEmptyLine();
        const failures = [];
        let stopped = "";
        try {
          for (let i = 0; i < prompts.length; i += 1) {
            const [key, prompt] = prompts[i];
            const rec = snsPosts[key];
            setNotice(notice, SNS_PLATFORMS.length + "개 중 " + (i + 1) + "개 만드는 중 — " + tabNames[key], "busy");
            try {
              const answer = await apiChat(prompt, "sns", null);
              rec.failed = false;
              setPostText(key, cleanSnsDraft(answer));
              evaluateOfftopic(key);
              refreshTabMarks();
              // #10579 1: the first post that lands shows as a preview at once.
              if (key === platform) showSnsView(false);
            } catch (err) {
              // A lost login stops the run at once and leaves what was built;
              // the other failures only skip that medium and leave it empty.
              if (err && err.status === 401) { rec.failed = true; rec.offtopic = false; stopped = "login"; break; }
              rec.failed = true;
              rec.offtopic = false;
              setPostText(key, "");
              failures.push(key);
              refreshTabMarks();
            }
          }
        } finally {
          busy = false;
          endGeneration(batchBtn, originalBatchLabel);
          submitBtn.disabled = false;
          refreshSave();
          refreshTabMarks();
          paintPost();
        }
        if (stopped === "login") {
          setNoticeWithRetry(notice, generationFailureText({ status: 401 }), () => runBatchGeneration());
          return;
        }
        if (!failures.length) {
          markUnsaved();
          setNotice(notice, "세 매체 글이 준비됐습니다. 탭을 눌러 확인하세요.", "success");
          return;
        }
        setFailureRows(failures.map(generationFailureRow));
      }

      const checkRequired = attachRequiredGuidance(form);
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        if (!checkRequired()) return;
        void runGeneration();
      });
      batchBtn.addEventListener("click", () => {
        if (busy) return;
        if (!checkRequired()) return;
        // #10579 2: starting over asks on the spot when a post is still unsaved;
        // the form fields and photos stay exactly as they are.
        if (hasUnsavedResult()) { batchConfirm.hidden = false; return; }
        void runBatchGeneration();
      });
      batchNo.addEventListener("click", () => { batchConfirm.hidden = true; });
      batchYes.addEventListener("click", () => {
        batchConfirm.hidden = true;
        void runBatchGeneration();
      });
      wireCopy(copyB, output);
      /** SNS_행사명_날짜 (행사명이 비면 '게시글') — 저장·내려받기 이름이 같은 줄기를 쓴다. */
      function snsStoredName(key) {
        const event = form.querySelector("[name=event]");
        const eventPart = fileNamePart(event ? event.value : "") || "게시글";
        // #10579 4: the medium the post belongs to names the file.
        const medium = key || platform;
        return "SNS_" + tabNames[medium] + "_" + eventPart + "_" + todayStamp();
      }
      // 261220 E: an SNS draft reopened from the list saves under its own name.
      function snsSaveName(key) {
        const k = key || platform;
        return snsPosts[k].savedName || (snsStoredName(k) + ".txt");
      }
      function snsDownloadBase() {
        return stripFileExtension(snsSaveName());
      }
      dlB.addEventListener("click", () => {
        const text = String(output.value || "").trim();
        if (text) downloadText(text, snsSaveName());
      });
      wireResultDownloads({
        hwpxBtn: dlHwpxB, docxBtn: dlDocxB, kind: "sns",
        baseName: () => snsDownloadBase(),
        title: () => title.textContent || "게시글",
        text: () => String(output.value || "").trim(),
      });
      wirePcSave(pcSaveBtn, output, notice, () => {
        const event = form.querySelector("[name=event]");
        return "SNS_" + (fileNamePart(event ? event.value : "") || title.textContent || "게시글");
      }, {
        kind: "sns",
        baseName: () => {
          const event = form.querySelector("[name=event]");
          return "SNS_" + (fileNamePart(event ? event.value : "") || title.textContent || "게시글");
        },
        title: () => title.textContent || "게시글",
      });
      // #10578 1: the photos this post keeps, including one whose original could
      // not be read right now.
      function ownPhotos() {
        const own = photos.map(photoEntry);
        unreadablePhotos.forEach((entry) => {
          if (!own.some((p) => String(p.fileId) === String(entry.fileId))) {
            own.push({ fileId: String(entry.fileId), name: entry.name || "", position: entry.position || "auto" });
          }
        });
        return own;
      }
      function recordSavedPost(key, file, text) {
        const rec = snsPosts[key];
        rec.savedText = text;
        rec.failed = false;
        if (file && file.id != null) {
          rec.savedId = String(file.id);
          rec.savedName = storedName(file) || rec.savedName || null;
        }
      }
      saveBtn.addEventListener("click", async () => {
        // #10579 3: the medium and the post are the ones on screen at the press.
        // Waiting for a name answer after a tab switch never moves the save.
        const key = platform;
        const rec = snsPosts[key];
        const text = String(rec.text || "").trim();
        const tone = toneSel.value;
        if (!text || saveBtn.disabled) return;
        const pid = await councilProject.ensure();
        if (!pid) {
          setNotice(notice, "저장할 프로젝트를 찾지 못했습니다. 잠시 후 다시 시도해 주세요.", "error");
          return;
        }
        clearSaveFailure(panel.actions);
        saveBtn.disabled = true;
        saveBtn.textContent = "저장 중…";
        // 2026-11-05: the stored name follows the speech rule — SNS_행사명_날짜 —
        // instead of the bare platform name, which made every second save ask
        // 새 이름/덮어쓰기. The platform name stays the fallback when no event
        // was typed. Stored drafts are listed by their doc_kind, not by name.
        const outcome = await saveCouncilText({
          pid, name: snsSaveName(key), text, kind: "sns", anchor: saveBtn,
        });
        saveBtn.textContent = "내 기록에 저장";
        refreshSave();
        if (outcome.file) {
          saveBtn.textContent = "저장됨";
          setTimeout(() => { saveBtn.textContent = "내 기록에 저장"; }, 1500);
          showSavedName(notice, outcome.file);
          // The saved draft rides in the roster so re-entry restores the
          // text and its platform, not only the photos.
          lastSavedDraft = { text: text, platform: key, tone: tone };
          recordSavedPost(key, outcome.file, text);
          if (outcome.file.id != null) {
            const own = ownPhotos();
            if (own.length) savedPostPhotos[String(outcome.file.id)] = own;
            else delete savedPostPhotos[String(outcome.file.id)];
            openedPostId = String(outcome.file.id);
            lastSavedDraft.postId = String(outcome.file.id);
          }
          await writePhotoRoster(pid, lastSavedDraft);
          await refreshSnsList();
        } else if (outcome.failure) {
          showSaveFailure(notice, panel.actions, outcome.failure, () => saveBtn.click());
        }
        refreshTabMarks();
        refreshSave();
      });
      // #10579 4: every unsaved medium is stored under the existing name rule. A
      // name already in use takes the next free '(2)' name — never an overwrite,
      // never a question. The photo composition is written once at the end.
      async function saveOnePostWithoutAsking(pid, key) {
        const rec = snsPosts[key];
        const text = String(rec.text || "").trim();
        const name = snsSaveName(key);
        const first = await saveProjectFile(pid, name, text, "text/plain", "sns");
        if (first.failure) return { failure: first.failure };
        if (!first.conflict) return { file: first.file };
        const files = await listProjectFiles(pid);
        const free = nextFreeName(name, files.map((f) => f.name));
        const second = await saveProjectFile(pid, free, text, "text/plain", "sns");
        if (second.failure) return { failure: second.failure };
        if (second.conflict) return { failure: { status: 409 } };
        return { file: second.file };
      }
      async function saveAllPosts(keys, keepFailureRows) {
        if (busy) return;
        const pid = await councilProject.ensure();
        if (!pid) {
          setNotice(notice, "저장할 프로젝트를 찾지 못했습니다. 잠시 후 다시 시도해 주세요.", "error");
          return;
        }
        const wanted = (Array.isArray(keys) ? keys : SNS_PLATFORMS.filter((key) => postIsUnsaved(key)))
          .filter((key) => !snsPosts[key].failed && String(snsPosts[key].text || "").trim());
        if (!wanted.length) return;
        if (!keepFailureRows) pendingFailureRows = [];
        busy = true;
        refreshSave();
        clearSaveFailure(panel.actions);
        const saved = [];
        const failedKeys = [];
        try {
          for (const key of wanted) {
            const rec = snsPosts[key];
            const text = String(rec.text || "").trim();
            const outcome = await saveOnePostWithoutAsking(pid, key);
            if (!outcome.file) { failedKeys.push(key); continue; }
            recordSavedPost(key, outcome.file, text);
            if (outcome.file.id != null) {
              const own = ownPhotos();
              if (own.length) savedPostPhotos[String(outcome.file.id)] = own;
              else delete savedPostPhotos[String(outcome.file.id)];
              lastSavedDraft = { text: text, platform: key, tone: toneSel.value, postId: String(outcome.file.id) };
            }
            saved.push(key);
          }
          if (saved.length) {
            markSaved();
            await writePhotoRoster(pid, lastSavedDraft);
            await refreshSnsList();
          }
        } finally {
          busy = false;
          refreshTabMarks();
          refreshSave();
          if (pendingFailureRows.length) paintFailureRows();
        }
        if (!failedKeys.length) {
          if (!pendingFailureRows.length) setNotice(notice, saved.length + "개 글을 내 기록에 저장했습니다.", "success");
          return;
        }
        // The ones that worked stay saved; the others name themselves with a
        // retry that saves only that one medium again. Rows already waiting
        // for another medium stay beside the new one.
        const next = pendingFailureRows.slice();
        failedKeys.forEach((key) => {
          const row = saveFailureRow(key);
          if (!next.some((item) => item.text === row.text)) next.push(row);
        });
        setFailureRows(next);
      }
      paintPost();
      refreshTabMarks();
      refreshSave();
      refreshSnsList();
      onCountryChange(refreshSnsList);
    }

    return {
      build(host) { buildForm(host); },
      buildPrompt: buildSnsPrompt,
      onOpen() {
        if (pcSection) pcSection.check();
        // One pairing read, like the reference section's own check: the photo
        // buttons follow its answer so the second source shows up on open.
        if (snsPhotoSources && !snsPhotoSourcesChecked) {
          snsPhotoSourcesChecked = true;
          void pcLinked().then((linked) => snsPhotoSources(linked === true));
        }
      },
    };
  })();

  // ── meeting module (prompts ported verbatim from util-menu.js) ───────────

  function buildMeetingPrompt(form) {
    const d = new FormData(form);
    const title = (d.get("title") || "").trim();
    const when = (d.get("when") || "").trim();
    const attendees = (d.get("attendees") || "").trim();
    const content = (d.get("content") || "").trim();
    let prompt = "다음 회의 내용을 정리해 주세요.\n\n";
    prompt += `회의명: ${title}\n`;
    if (when) prompt += `회의 일시: ${when}\n`;
    if (attendees) prompt += `참석자: ${attendees}\n`;
    prompt += `회의 내용:\n${content}\n\n`;
    prompt += "다음 항목으로 정리해 주세요:\n1. 회의 요약 (3-5문장)\n2. 주요 논의사항 (bullet)\n3. 결정사항 (bullet)\n4. 후속 업무 (담당자/일정이 원문에 있으면 포함)\n5. 미해결 사항";
    // #10578 4: 후속 업무마다 '담당자는 원문에 명시되지 않음'을 되풀이하지 않는다.
    prompt += "\n후속 업무에서 담당자나 기한이 원문에 없으면 ‘담당 미정’, ‘기한 미정’이라고만 쓰세요. 원문에 없는 때를 만들지 마세요.";
    prompt += "\n소제목은 위 번호와 이름만 쓰고 #을 붙이지 마세요. 목록은 줄 앞에 ‘- ’ 대신 ‘· ’를 쓰세요.";
    prompt += "\n" + DRAFT_PLAIN_INSTRUCTION;
    return prompt;
  }

  function buildBookPrompt(contents) {
    let prompt = "다음은 사용자가 선택한 활동 기록 본문입니다.\n\n";
    prompt += contents.join("\n\n") + "\n\n";
    prompt += "위 기록을 바탕으로 다음을 생성해 주세요:\n";
    // #10262 2: 제목은 하나만 첫 줄에. 제목 후보 목록과 작성 설명이 본문에 남지 않게 한다.
    prompt += "1. 책/활동집 제목 하나 (첫 줄에 제목만 한 줄로)\n";
    // #10344 2: 분량은 기록에 있는 만큼. 기록이 적으면 장을 줄이고 짧게 쓴다.
    prompt += "2. 목차 (기록에 있는 만큼의 장. 기록이 적으면 2-4장)\n";
    prompt += "3. 각 장별 원고 (기록에 있는 내용만큼 짧게. 분량을 채우려고 문장을 만들지 마세요)\n";
    prompt += "4. 마무리 인사\n\n";
    prompt += "목차, 월별 활동, 주요 발언, 성과 요약을 각각 포함하세요. 발언과 성과는 기록에 근거가 있을 때만 작성하세요. 기록에 직접 인용된 발언이 없으면 '주요 발언' 부분을 통째로 빼고, 없다는 설명도 쓰지 마세요.\n";
    prompt += "작성 과정·근거 구분을 설명하는 문장은 본문에 쓰지 마세요.\n";
    // #10344 1: 기록 이름·근거 표시·검토 문장은 본문에 쓰지 않는다. 확인할 곳은 본문 뒤에 따로 쓴다.
    prompt += "본문에는 기록 파일 이름, 근거 표시('근거 기록', '(근거: …)'), '확인이 필요합니다' 같은 검토 문장을 쓰지 마세요.\n";
    prompt += "한 기록의 날짜·장소·사람을 다른 기록의 행사에 붙이지 마세요. 원문에 없는 분위기, 의미, 참석자의 행동을 쓰지 마세요.\n\n";
    prompt += "주의: 원본 기록에 없는 사건, 날짜, 발언을 사실처럼 추가하지 마세요. 근거가 있는 내용과 제안/해석을 구분하세요.\n";
    prompt += "선택한 기록에 있는 사실만 쓸 것. '검토·예정'은 '검토·예정'으로 그대로 쓸 것. 기간·횟수·성과를 부풀리지 말 것.\n\n";
    prompt += "본문을 다 쓴 뒤 한 줄에 [확인할 곳] 이라고 쓰고, 그 아래에 장마다 한 줄씩 '장 제목: 근거가 된 기록 파일 이름 — 사람이 확인할 점' 을 쓰세요.";
    return prompt;
  }

  function buildBookFactCheckPrompt(contents, draft) {
    let prompt = "아래는 사용자가 선택한 회의 기록 원문과, 그 기록으로 만든 활동집 초안입니다.\n\n";
    prompt += "[원문]\n" + contents.join("\n\n") + "\n\n";
    prompt += "[초안]\n" + draft + "\n\n";
    prompt += "초안의 각 문장이 원문에 근거가 있는지 확인하라.\n";
    prompt += "근거가 없거나 원문보다 강한 표현(계획→완료, 검토→결정, 날짜·기간·횟수 추가)은 원문 수준으로 고쳐라.\n";
    // #10344 2: 원문에 없는 분위기·의미·참석자의 행동은 지우고, 다른 행사에 붙은 날짜·장소는 원문대로 고친다.
    prompt += "원문에 없는 분위기, 의미, 참석자의 행동을 쓴 문장은 지워라. 한 기록의 날짜·장소·사람을 다른 행사에 붙인 문장은 그 기록의 내용으로 고쳐라.\n";
    prompt += "원문이 '확인한다'면 '수리한다·완료'로 바꾸지 마라. 원문이 '다시 정하기로 했다'면 '예고·확정'으로 바꾸지 마라.\n";
    prompt += "원문에 없는 끝 날짜·기간(예: ~11월 말까지)을 만들지 마라. '계획·검토·예정·확인 예정'은 그 낱말 그대로 둘 것.\n";
    prompt += "본문에는 기록 파일 이름, 근거 표시, '확인이 필요합니다' 같은 검토 문장을 쓰지 마라.\n";
    prompt += "고친 초안 전체를 먼저 쓰고, 마지막 줄에 '고친 곳: N' 을 쓴다. 본문 뒤, '고친 곳' 줄 앞에 [확인할 곳] 줄을 쓰고 장마다 '장 제목: 근거가 된 기록 파일 이름 — 사람이 확인할 점' 한 줄씩을 쓴다.\n";
    prompt += "그 밖의 말은 쓰지 마라.";
    return prompt;
  }

  const meetingModule = (() => {
    let pcSection = null;
    let meetingTabsApi = null;

    function buildForm(host) {
      const form = el("form", "council-form");
      form.id = "councilMeetingForm";
      // 2026-11-05 (대표 결정): the meeting tool gets "내 PC에서 가져오기" too. A
      // file brought here is the meeting text itself, not a style reference,
      // so it goes into 회의 내용 where the writer can trim it before the
      // summary. Same PC window, same reads (#5895/#6584) — no new path.
      const refFieldset = el("fieldset", "council-fieldset council-pc-ref-fieldset");
      refFieldset.appendChild(el("legend", null, "회의 원문 가져오기"));
      pcSection = createPcReferenceSection({
        pickLabel: "내 PC에서 회의 원문 가져오기",
        againLabel: "내 PC에서 더 가져오기",
        preview: false,
        helpText: "PADIEM PC 연결 프로그램으로 이 컴퓨터에 있는 회의 메모를 가져옵니다.",
        onAdded(entry) {
          const content = form.querySelector("[name=content]");
          if (!content) return;
          const current = String(content.value || "").replace(/\s+$/, "");
          content.value = (current ? current + "\n\n" : "") + "[" + entry.name + "]\n" + entry.text;
          // #10262 후속: 코드로 값을 넣으면 input 이벤트가 없어 필수 안내가 남는다.
          if (content.getAttribute("aria-invalid") === "true") clearRequiredHint(content);
        },
      });
      refFieldset.appendChild(pcSection.box);
      form.appendChild(refFieldset);
      const meetingInfo = el("fieldset", "council-fieldset");
      meetingInfo.appendChild(el("legend", null, "회의 정보"));
      const fields = [
        ["title", "회의명", "text", true, "예: 10월 주민 민원 회의"],
        ["when", "회의 일시", "datetime-local", false, ""],
        ["attendees", "참석자", "text", false, "예: 비서실장, 지역 담당"],
        ["content", "회의 내용", "textarea", true, "회의에서 오간 내용을 그대로 적어 주세요"],
      ];
      fields.forEach(([name, label, type, req, placeholder]) => {
        const l = el("label", null, label + " ");
        let field;
        if (type === "textarea") {
          field = document.createElement("textarea");
          field.name = name;
          field.rows = name === "content" ? 6 : 2;
        } else {
          field = document.createElement("input");
          field.name = name;
          field.type = type;
        }
        if (req) field.required = true;
        if (placeholder) field.placeholder = placeholder;
        l.appendChild(field);
        meetingInfo.appendChild(l);
      });
      form.appendChild(meetingInfo);

      const formActions = el("div", "council-form-actions");
      const submitBtn = el("button", "council-generate", "요약 생성");
      submitBtn.type = "submit";
      submitBtn.id = "councilMeetingGenerate";
      formActions.append(submitBtn);
      form.appendChild(formActions);
      positionReference(form, refFieldset, formActions);

      const notice = noticeLine("councilMeetingNotice");
      const panel = resultPanel({
        id: "councilMeetingResult", outputId: "councilMeetingOutput", rows: 12,
        title: "회의 요약", copyId: "councilMeetingCopy",
        saveId: "councilMeetingSave", downloadId: "councilMeetingDownload",
        downloadHwpxId: "councilMeetingDownloadHwpx", downloadDocxId: "councilMeetingDownloadDocx",
        pcSaveId: "councilMeetingPcSave",
      });
      const { result, output, copyBtn: copyB, saveBtn: formSaveB, dlHwpxBtn: dlHwpxB, dlDocxBtn: dlDocxB, dlBtn: dlB, pcSaveBtn, offtopic } = panel;
      const topicWatch = createOfftopicWatch(offtopic, output);

      const headings = new Set();
      const archive = el("div", "council-archive");
      archive.id = "councilMeetingArchive";
      archive.setAttribute("role", "tabpanel");
      archive.setAttribute("aria-labelledby", "councilMeetingTabBook");
      archive.hidden = true;

      // #10580: 회의정리 화면은 '회의 정리'와 '활동집' 두 탭이다. 주소(#/meeting),
      // 위쪽 메뉴와 첫 화면 카드는 그대로이고, 여기서는 보여 줄 쪽만 고른다.
      // 처음에는 '회의 정리' 탭이고, 탭을 옮겨도 두 칸의 내용은 그대로 남는다.
      const MEETING_TABS = ["notes", "book"];
      const MEETING_TAB_NAMES = { notes: "회의 정리", book: "활동집" };
      const MEETING_TAB_IDS = { notes: "councilMeetingTabNotes", book: "councilMeetingTabBook" };
      let meetingTab = "notes";
      const tabList = el("div", "council-meeting-tabs");
      tabList.id = "councilMeetingTabs";
      tabList.setAttribute("role", "tablist");
      tabList.setAttribute("aria-label", "회의 정리와 활동집");
      const tabs = {};
      MEETING_TABS.forEach((key) => {
        const tab = el("button", "council-meeting-tab", MEETING_TAB_NAMES[key]);
        tab.type = "button";
        tab.id = MEETING_TAB_IDS[key];
        tab.dataset.meetingTab = key;
        tab.setAttribute("role", "tab");
        tab.setAttribute("aria-controls", key === "notes" ? "councilMeetingPanelNotes" : "councilMeetingArchive");
        tab.setAttribute("aria-selected", key === "notes" ? "true" : "false");
        tab.tabIndex = key === "notes" ? 0 : -1;
        const busyTag = el("span", "council-meeting-tab-busy", "만드는 중");
        busyTag.hidden = true;
        tab.appendChild(busyTag);
        tab.addEventListener("click", () => {
          // #10640 5: 사람이 탭을 직접 누를 때는 골라 둔 것을 바꾸지 않는다.
          pendingBookPick = null;
          showMeetingTab(key, { scroll: true });
        });
        tab.addEventListener("keydown", (event) => {
          const index = MEETING_TABS.indexOf(key);
          let next = -1;
          if (event.key === "ArrowRight") next = (index + 1) % MEETING_TABS.length;
          else if (event.key === "ArrowLeft") next = (index - 1 + MEETING_TABS.length) % MEETING_TABS.length;
          else if (event.key === "Home") next = 0;
          else if (event.key === "End") next = MEETING_TABS.length - 1;
          if (next < 0) return;
          if (typeof event.preventDefault === "function") event.preventDefault();
          pendingBookPick = null;
          showMeetingTab(MEETING_TABS[next], { focus: true, scroll: true });
        });
        tabs[key] = { tab: tab, busy: busyTag };
        tabList.appendChild(tab);
      });
      const notesPanel = el("div", "council-meeting-panel");
      notesPanel.id = "councilMeetingPanelNotes";
      notesPanel.setAttribute("role", "tabpanel");
      notesPanel.setAttribute("aria-labelledby", "councilMeetingTabNotes");
      notesPanel.append(form, notice, result);
      host.replaceChildren(tabList, notesPanel, archive);

      function showMeetingTab(key, options) {
        const opts = options || {};
        if (!tabs[key]) return;
        meetingTab = key;
        MEETING_TABS.forEach((name) => {
          const on = name === key;
          tabs[name].tab.setAttribute("aria-selected", on ? "true" : "false");
          tabs[name].tab.tabIndex = on ? 0 : -1;
        });
        notesPanel.hidden = key !== "notes";
        archive.hidden = key !== "book";
        // A textarea in a hidden tab measured 0 high: measure the shown one again.
        const shown = key === "notes" ? notesPanel : archive;
        Array.from(shown.querySelectorAll("textarea")).forEach((field) => {
          if (typeof field.__growResult === "function") field.__growResult();
        });
        if (opts.focus && tabs[key].tab && typeof tabs[key].tab.focus === "function") tabs[key].tab.focus();
        if (opts.scroll) bringMeetingTabsIntoView();
      }
      // #10580 8: pressed while the page is scrolled away from the tab row —
      // bring the row back into view.
      function bringMeetingTabsIntoView() {
        if (typeof tabList.getBoundingClientRect !== "function") return;
        const rect = tabList.getBoundingClientRect();
        const height = window.innerHeight || (document.documentElement && document.documentElement.clientHeight) || 0;
        if (rect.top >= 0 && rect.bottom <= height) return;
        if (typeof tabList.scrollIntoView === "function") {
          try { tabList.scrollIntoView({ block: "start" }); } catch (_) { /* older browsers */ }
        }
      }
      // #10580 6: a small "만드는 중" label beside the tab that is building.
      function setMeetingTabBusy(key, on) {
        if (tabs[key] && tabs[key].busy) tabs[key].busy.hidden = !on;
      }
      meetingTabsApi = {
        open(key) { if (tabs[key]) showMeetingTab(key, { scroll: true }); },
        current() { return meetingTab; },
      };

      let busy = false;
      let failed = false;
      function refreshSave() {
        formSaveB.disabled = busy || failed || !String(output.value || "").trim();
      }
      // #10640 7: '회의 정리' 탭에 저장하지 않은 글이 있는지 본다.
      // 저장을 마쳤거나 기록을 열기만 한 순간을 '깨끗한 상태'로 적어 둔다.
      function meetingNotesDraft() {
        return JSON.stringify(["title", "when", "attendees", "content"].map((name) => {
          const field = form.querySelector("[name=" + name + "]");
          return field ? String(field.value || "") : "";
        }).concat([String(output.value || "")]));
      }
      let meetingNotesClean = meetingNotesDraft();
      function meetingNotesHasUnsaved() { return meetingNotesDraft() !== meetingNotesClean; }
      // #10640 7: 여러 번 빨리 눌러도 마지막에 누른 기록만 연다.
      let archiveOpenRun = 0;

      async function runGeneration() {
        if (busy) return;
        busy = true;
        // #10580 6: the tab that is building says so, and the work goes on
        // even when the owner moves to the other tab.
        setMeetingTabBusy("notes", true);
        const titleField = form.querySelector("[name=title]");
        const contentField = form.querySelector("[name=content]");
        topicWatch.snapshot(meetingTopicWords(
          titleField ? titleField.value : "", contentField ? contentField.value : "",
        ));
        const originalSubmitLabel = beginGeneration(submitBtn);
        const stopClock = startGenerationClock(submitBtn, notice);
        failed = false;
        refreshSave();
        try {
          const answer = await apiChat(buildMeetingPrompt(form), "meeting", (partial) => {
            setResultValue(output, cleanMeetingDraft(partial, headings));
            result.hidden = false;
          });
          setResultValue(output, cleanMeetingDraft(answer, headings));
          result.hidden = false;
          failed = false;
          finishGeneration(notice, result);
          topicWatch.evaluate();
        } catch (err) {
          failed = true;
          topicWatch.clear();
          setNoticeWithRetry(notice, generationFailureText(err), runGeneration);
          if (!String(output.value || "").trim()) result.hidden = true;
        } finally {
          stopClock();
          busy = false;
          endGeneration(submitBtn, originalSubmitLabel);
          setMeetingTabBusy("notes", false);
          refreshSave();
        }
      }
      const checkRequired = attachRequiredGuidance(form);
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        if (!checkRequired()) return;
        void runGeneration();
      });
      function meetingDownloadBase() {
        const titlePart = fileNamePart(form.querySelector("[name=title]")?.value) || "회의";
        return titlePart;
      }
      wireCopy(copyB, output);
      dlB.addEventListener("click", () => {
        const text = String(output.value || "").trim();
        if (text) downloadText(text, meetingDownloadBase() + ".txt");
      });
      wireResultDownloads({
        hwpxBtn: dlHwpxB, docxBtn: dlDocxB, kind: "meeting", headings,
        baseName: () => meetingDownloadBase(),
        title: () => fileNamePart(form.querySelector("[name=title]")?.value) || "회의",
        text: () => String(output.value || "").trim(),
      });
      wirePcSave(pcSaveBtn, output, notice, () => {
        const title = form.querySelector("[name=title]");
        return "회의_" + (fileNamePart(title ? title.value : "") || "회의");
      }, {
        kind: "meeting", headings,
        baseName: () => {
          const title = form.querySelector("[name=title]");
          return "회의_" + (fileNamePart(title ? title.value : "") || "회의");
        },
        title: () => {
          const title = form.querySelector("[name=title]");
          return fileNamePart(title ? title.value : "") || "회의";
        },
      });
      formSaveB.addEventListener("click", async () => {
        const text = output.value.trim();
        if (!text || formSaveB.disabled) return;
        const pid = await councilProject.ensure();
        if (!pid) {
          setNotice(notice, "저장할 프로젝트를 찾지 못했습니다. 잠시 후 다시 시도해 주세요.", "error");
          return;
        }
        const name = fileNamePart(form.querySelector("[name=title]")?.value) || "회의";
        const when = (form.querySelector("[name=when]")?.value || "").trim();
        const storedText = when ? "회의 일시: " + when + "\n\n" + text : text;
        clearSaveFailure(panel.actions);
        formSaveB.disabled = true;
        formSaveB.textContent = "저장 중…";
        const outcome = await saveCouncilText({
          pid, name: name + ".txt", text: storedText, kind: "meeting", anchor: formSaveB,
        });
        formSaveB.textContent = "내 기록에 저장";
        refreshSave();
        if (outcome.file) {
          formSaveB.textContent = "저장됨";
          setTimeout(() => { formSaveB.textContent = "내 기록에 저장"; }, 1500);
          markSaved();
          // #10640 7: 방금 저장한 상태는 '저장하지 않은 글'이 아니다.
          meetingNotesClean = meetingNotesDraft();
          showSavedName(notice, outcome.file);
          // #10580 4: the saved notice carries a shortcut to the 활동집 tab.
          // Nothing is ticked for the owner — they still choose the records.
          const bookGo = el("button", "council-notice-go", "활동집 만들기");
          bookGo.type = "button";
          bookGo.id = "councilMeetingBookGo";
          // #10640 5: 이 단추로 온 순간에만 방금 저장한 기록을 고른다. 목록을
          // 아직 불러오는 중이면 다 불러온 뒤(refreshArchive 끝)에 고른다.
          bookGo.addEventListener("click", () => {
            pendingBookPick = String(outcome.file.id);
            showMeetingTab("book", { scroll: true });
            if (!applyPendingBookPick()) void refreshArchive(archive);
          });
          notice.appendChild(bookGo);
          // #10578 3: the just-saved record is drawn at once; its date comes
          // from the form so no other record has to be read first.
          pendingArchiveSeed = { file: outcome.file, date: when ? when.slice(0, ARCHIVE_DATE_CHARS) : "" };
          await refreshArchive(archive);
        } else if (outcome.failure) {
          showSaveFailure(notice, panel.actions, outcome.failure, () => formSaveB.click());
        }
      });
      refreshSave();

      let updateRecords;
      let archiveRun = 0;
      // #10578 3: a file whose date is already read is never read again, and the
      // record that was just saved carries its date from the form.
      const meetingMetaCache = new Map();
      const meetingFileStamp = (file) => String((file && (file.updated_at || file.created_at)) || "");
      const ARCHIVE_DATE_CHARS = 10; // tier-limit-keep: 3 받는 쪽 한계 — YYYY-MM-DD 날짜 앞자리
      const ARCHIVE_READ_LANES = 4; // tier-limit-keep: 3 받는 쪽 한계 — 기록 본문을 함께 읽는 줄기 수
      let pendingArchiveSeed = null;
      // #10640 5: '활동집 만들기' 로 온 직후 한 번만 방금 저장한 기록을 고른다.
      // 이미 골라 둔 기록은 그대로 둔다(하나만 더한다). 탭을 직접 누를 때는
      // 이 값이 비어 있어 아무것도 바꾸지 않는다.
      let pendingBookPick = null;
      let recountBookSelection = null;
      // giveUp: 목록을 다 불러온 뒤에도 그 기록이 없으면 적어 둔 값을 비운다.
      // 남겨 두면 나중에 엉뚱한 때에 골라진다(#10640 5).
      function applyPendingBookPick(giveUp) {
        if (!pendingBookPick) return true;
        const value = String(pendingBookPick).replace(/["\\]/g, "");
        const box = archive.querySelector('.council-book-check[value="' + value + '"]');
        if (!box) {
          if (giveUp) pendingBookPick = null;
          return false;
        }
        pendingBookPick = null;
        if (!box.checked) {
          box.checked = true;
          if (typeof recountBookSelection === "function") recountBookSelection();
        }
        return true;
      }
      // #10580 5: the 기간으로 고르기 fold keeps its open state across redraws and tabs.
      let bookPeriodOpen = false;
      async function refreshArchive(arc, reset = false, seed = null) {
        const seeded = seed || pendingArchiveSeed;
        pendingArchiveSeed = null;
        const run = ++archiveRun;
        if (reset) { updateRecords = null; meetingMetaCache.clear(); }
        const pid = await councilProject.ensure();
        if (!pid) return;
        const files = await listProjectFiles(pid);
        // A book is not one of its own source records, and an SNS draft or the
        // photo roster never belongs here either. The stored kind decides the
        // family; documents from before kinds existed keep the name rule.
        const meetingFiles = files.filter(isMeetingFile).filter(sameCountry);
        const meetingMeta = {};
        if (seeded && seeded.file && seeded.file.id != null) {
          const saved = files.find((f) => String(f.id) === String(seeded.file.id)) || seeded.file;
          meetingMetaCache.set(String(seeded.file.id), {
            stamp: meetingFileStamp(saved),
            meta: { name: savedFileCaptionParts(saved).title, date: seeded.date || "" },
          });
        }
        const pending = [];
        meetingFiles.forEach((file) => {
          const key = String(file.id);
          const cached = meetingMetaCache.get(key);
          if (cached && cached.stamp === meetingFileStamp(file)) meetingMeta[key] = cached.meta;
          else pending.push(file);
        });
        const draw = () => {
          if (run !== archiveRun) return;
          if (!updateRecords) updateRecords = buildBookEditor(arc, pid, files);
          updateRecords(meetingFiles, meetingMeta);
        };
        // The just-saved record (and anything already read) shows at once.
        if (Object.keys(meetingMeta).length || !pending.length) draw();
        const queue = pending.slice();
        const readOne = async (file) => {
          const content = await fetchProjectFile(pid, file.id);
          const text = typeof content === "string" ? content : "";
          const date = (text.match(/(?:^|\n)\s*회의\s*일시\s*[:：]\s*(\d{4}-\d{2}-\d{2})/m) || [])[1] || "";
          const meta = { name: savedFileCaptionParts(file).title, date: date };
          meetingMetaCache.set(String(file.id), { stamp: meetingFileStamp(file), meta: meta });
          meetingMeta[String(file.id)] = meta;
        };
        const workers = [];
        for (let i = 0; i < Math.min(ARCHIVE_READ_LANES, queue.length); i += 1) {
          workers.push((async () => {
            while (queue.length) {
              const next = queue.shift();
              try { await readOne(next); } catch (_) { /* one failed read leaves the rest standing */ }
            }
          })());
        }
        await Promise.all(workers);
        if (run !== archiveRun) return;
        draw();
        applyPendingBookPick(true);
      }

      // 화면에서 바꾼 장 순서를 먼저 적용하고 새 기록만 뒤에 붙인다.
      function renderMeetingRecords(arc, pid, meetingFiles, meetingMeta, bookBtn, isBusy) {
        const checks = Array.from(arc.querySelectorAll(".council-book-check"));
        const chosen = new Set(checks.filter((cb) => cb.checked).map((cb) => cb.value));
        const order = new Map(checks.map((cb, index) => [cb.value, index]));
        const position = (file) => order.get(file.id) ?? order.size;
        meetingFiles.sort((a, b) => position(a) - position(b));
        const from = arc.querySelector("#councilBookStart")?.value || "";
        const to = arc.querySelector("#councilBookEnd")?.value || "";
        arc.replaceChildren();
        arc.appendChild(el("h3", null, "저장된 회의 기록"));
        // #10640 7: 기록을 열지 못했을 때 이 탭 안에서 보이는 안내 자리.
        arc.appendChild(noticeLine("councilMeetingArchiveNotice"));
        if (!meetingFiles.length) {
          arc.appendChild(el("p", "council-empty", "저장된 회의 기록이 없습니다."));
          arc.appendChild(el("p", "council-empty-hint", "초안을 만든 뒤 저장하면 여기 모입니다."));
          // #10580 3: with no record yet, one press takes the owner to the first tab.
          const goNotes = el("button", "council-meeting-tab-go", "회의 정리하기");
          goNotes.type = "button";
          goNotes.id = "councilBookGoNotes";
          goNotes.addEventListener("click", () => showMeetingTab("notes", { scroll: true }));
          arc.appendChild(goNotes);
        } else {
          // #10580 3: the date range and its quick picks fold under '기간으로 고르기',
          // the same shape as the speech tool's '더 자세히' (▼ closed, ▲ open).
          // The result sentence stays outside the fold so it is always seen.
          const periodMore = document.createElement("details");
          periodMore.className = "council-book-period-more";
          periodMore.id = "councilBookPeriodMore";
          periodMore.open = bookPeriodOpen;
          periodMore.appendChild(el("summary", null, "기간으로 고르기"));
          periodMore.addEventListener("toggle", () => { bookPeriodOpen = !!periodMore.open; });
          // #10640 6: 설명은 접어 두었을 때는 안 보이고 펼쳤을 때만 보인다.
          // 기간을 골라 나온 결과 안내(#councilBookPeriodStatus)는 접어도 보인다.
          const periodHelp = el("p", "council-book-period-help",
            "기간을 선택하면 회의 일시가 있는 기록을 찾습니다. 날짜가 없는 기록은 직접 확인해 선택해 주세요.");
          periodMore.appendChild(periodHelp);
          const range = el("div", "council-book-period");
          const startLabel = el("label", null, "시작일 ");
          const start = document.createElement("input");
          start.type = "date";
          start.id = "councilBookStart";
          start.value = from;
          startLabel.appendChild(start);
          const endLabel = el("label", null, "종료일 ");
          const end = document.createElement("input");
          end.type = "date";
          end.id = "councilBookEnd";
          end.value = to;
          endLabel.appendChild(end);
          const selectPeriod = el("button", null, "기간에 맞는 기록 선택");
          selectPeriod.type = "button";
          selectPeriod.id = "councilBookSelectPeriod";
          // #10640 6: 이 칸에는 기간을 고른 결과만 적는다(처음에는 빈 칸).
          const periodStatus = el("p", "council-book-period-status", "");
          periodStatus.id = "councilBookPeriodStatus";
          periodStatus.setAttribute("role", "status");
          range.append(startLabel, endLabel, selectPeriod);
          // One awaited selection path for the button and the quick pills.
          // The dates were already read into meetingMeta while the archive was
          // built, so a quick pill must not race a fresh file read.
          let periodRun = Promise.resolve();
          async function applyPeriod() {
            if (!start.value || !end.value || start.value > end.value) {
              periodStatus.textContent = "시작일과 종료일을 올바르게 선택해 주세요.";
              return;
            }
            selectPeriod.disabled = true;
            periodStatus.textContent = "회의 날짜를 확인하는 중입니다.";
            try {
              const selected = [];
              let undated = 0;
              for (const file of meetingFiles) {
                const date = (meetingMeta[file.id] && meetingMeta[file.id].date) || "";
                if (!date) { undated += 1; continue; }
                if (date >= start.value && date <= end.value) selected.push(file.id);
              }
              ul.querySelectorAll(".council-book-check").forEach((cb) => { cb.checked = selected.includes(cb.value); });
              countSelected();
              // #10344 4: 날짜를 모르는 기록이 없으면 건수만 보인다.
              periodStatus.textContent = undated > 0
                ? selected.length + "건을 선택했습니다. 날짜를 확인할 수 없는 " + undated + "건은 직접 확인해 선택해 주세요."
                : selected.length + "건을 선택했습니다.";
            } catch (_) {
              periodStatus.textContent = "회의 기록을 읽지 못해 기간을 적용하지 못했습니다. 다시 시도해 주세요.";
            } finally {
              selectPeriod.disabled = false;
            }
          }
          const runPeriod = () => { periodRun = periodRun.then(applyPeriod); return periodRun; };
          // 기간 빠른 선택 — 시작/종료를 채우고 같은 선택 동작을 누른다.
          const iso = (d) => {
            const pad = (n) => String(n).padStart(2, "0");
            return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
          };
          [["이번 달", (d) => [new Date(d.getFullYear(), d.getMonth(), 1), new Date(d.getFullYear(), d.getMonth() + 1, 0)]],
           ["지난달", (d) => [new Date(d.getFullYear(), d.getMonth() - 1, 1), new Date(d.getFullYear(), d.getMonth(), 0)]],
           ["이번 분기", (d) => { const m = Math.floor(d.getMonth() / 3) * 3; return [new Date(d.getFullYear(), m, 1), new Date(d.getFullYear(), m + 3, 0)]; }],
           ["올해", (d) => [new Date(d.getFullYear(), 0, 1), new Date(d.getFullYear(), 11, 31)]]].forEach(([label, pick]) => {
            const quick = el("button", "council-book-quick", label);
            quick.type = "button";
            quick.addEventListener("click", () => {
              const [from, to] = pick(new Date());
              start.value = iso(from);
              end.value = iso(to);
              void runPeriod();
            });
            range.appendChild(quick);
          });
          periodMore.appendChild(range);
          arc.appendChild(periodMore);
          // the period result sentence lives outside the fold
          arc.appendChild(periodStatus);
          const actionRow = el("div", "council-book-generate-row");
          const selectedCount = el("span", "council-book-selected-count", "0건 선택됨");
          selectedCount.id = "councilBookSelectedCount";
          selectedCount.setAttribute("role", "status");
          const selectHint = el("p", "council-book-select-hint", "기록을 1건 이상 골라 주세요.");
          const estimate = el("p", "council-book-estimate", "기록이 많으면 1~3분 걸릴 수 있습니다.");
          actionRow.append(bookBtn, selectedCount, selectHint, estimate);
          arc.appendChild(actionRow);
          const ul = document.createElement("ul");
          const countSelected = () => {
            const count = ul.querySelectorAll(".council-book-check:checked").length;
            selectedCount.textContent = count + "건 선택됨";
            bookBtn.disabled = isBusy() || count === 0;
            selectHint.hidden = count > 0;
          };
          recountBookSelection = countSelected;
          const moveStatus = el("p", "council-visually-hidden");
          moveStatus.id = "councilBookMoveStatus";
          moveStatus.setAttribute("aria-live", "polite");
          moveStatus.setAttribute("role", "status");
          const announceMove = (li) => {
            li.classList.remove("council-record-just-moved");
            li.classList.add("council-record-just-moved");
            const pos = Array.from(ul.children).indexOf(li) + 1;
            moveStatus.textContent = pos + "번째로 옮겼습니다";
            setTimeout(() => { if (li.classList) li.classList.remove("council-record-just-moved"); }, 1000);
          };
          // #10640 7: 기록을 읽어 '회의 정리' 탭으로 옮겨 가는 길.
          const archiveNoticeEl = () => arc.querySelector("#councilMeetingArchiveNotice");
          let openAsk = null;
          function closeOpenAsk() {
            if (openAsk && openAsk.parentNode && typeof openAsk.parentNode.removeChild === "function") {
              openAsk.parentNode.removeChild(openAsk);
            }
            openAsk = null;
          }
          async function openArchiveRecord(file) {
            const run = ++archiveOpenRun;
            let content = null;
            try { content = await fetchProjectFile(pid, file.id); } catch (_) { content = null; }
            if (run !== archiveOpenRun) return;
            if (typeof content !== "string") {
              setNotice(archiveNoticeEl(), "저장된 회의 기록의 본문을 읽을 수 없습니다.", "error");
              return;
            }
            headings.clear();
            const savedDate = content.match(/^회의 일시: (\d{4}-\d{2}-\d{2}T\d{2}:\d{2})\n\n/);
            if (savedDate) {
              form.querySelector("[name=when]").value = savedDate[1];
              setResultValue(output, content.slice(savedDate[0].length));
            } else {
              form.querySelector("[name=when]").value = "";
              setResultValue(output, content);
            }
            // 다시 열기는 본문만이 아니라 회의명까지 되돌린다. 제목 칸을 비워 두면
            // 내보내기 기본 이름이 "회의_회의_날짜"가 되고, 이어서 저장하면 이미 있는
            // 기록과 겹쳐 엉뚱한 이름을 묻는다. 저장 이름은 <회의명>.txt 이므로
            // 확장자만 떼어 그대로 제목 칸에 되돌린다.
            const titleField = form.querySelector("[name=title]");
            if (titleField) titleField.value = storedName(file).replace(/\.txt$/i, "");
            result.hidden = false;
            failed = false;
            topicWatch.clear();
            setNotice(notice, file.name + "를 열었습니다. 같은 이름으로 저장하면 새 이름/덮어쓰기를 묻습니다.", "info");
            refreshSave();
            closeOpenAsk();
            setNotice(archiveNoticeEl(), "", "");
            // 기록을 열기만 한 상태는 '저장하지 않은 글'이 아니다.
            meetingNotesClean = meetingNotesDraft();
            showMeetingTab("notes", { scroll: true });
          }
          function askOpenRecord(file, li) {
            closeOpenAsk();
            // #10641: 물음 상자는 기록 목록(ul) 안에 들어가므로 자식은 li 여야 한다.
            const box = el("li", "council-archive-open-confirm");
            box.id = "councilArchiveOpenConfirm";
            box.setAttribute("role", "group");
            box.appendChild(el("p", "council-archive-open-text",
              "저장하지 않은 내용이 있습니다. 이 기록을 열까요?"));
            const yes = el("button", "council-archive-open-yes", "열기");
            yes.type = "button";
            yes.id = "councilArchiveOpenYes";
            yes.addEventListener("click", () => { closeOpenAsk(); void openArchiveRecord(file); });
            const no = el("button", "council-archive-open-no", "취소");
            no.type = "button";
            no.id = "councilArchiveOpenNo";
            no.addEventListener("click", () => { closeOpenAsk(); });
            box.append(yes, no);
            openAsk = box;
            if (li && li.parentNode && typeof li.parentNode.insertBefore === "function") {
              li.parentNode.insertBefore(box, li.nextSibling);
            } else if (arc && typeof arc.appendChild === "function") {
              arc.appendChild(box);
            }
          }
          meetingFiles.forEach((f) => {
            const li = document.createElement("li");
            li.className = "council-archive-item";
            const cb = document.createElement("input");
            cb.type = "checkbox";
            cb.value = f.id;
            cb.checked = chosen.has(f.id);
            cb.className = "council-book-check";
            cb.setAttribute("aria-label", f.name + " 활동집에 포함");
            /* 상자는 24px(#6075)로 두고, 그 주먹을 44×44 라벨로 감싼다. 라벨이 입력을
               감싸면 상자 밖을 눌러도 선택되므로 이름·본문 단추와 경쟁하지 않는다. */
            const check = document.createElement("label");
            check.className = "council-archive-check";
            check.appendChild(cb);
            li.appendChild(check);
            const btn = document.createElement("button");
            btn.type = "button";
            // 목록 제목은 짧게 보이고 전체 파일 이름은 title에 남긴다.
            btn.title = storedName(f);
            const meta = meetingMeta[f.id] || { name: savedFileCaptionParts(f).title, date: "" };
            const nameSpan = el("span", "council-archive-name", meta.name + " ");
            const dateSpan = el("span", "council-archive-count",
                                meta.date ? "(" + meta.date + ")" : "(일시 없음)");
            btn.append(nameSpan, dateSpan);
            btn.setAttribute("aria-label", meta.name + " " + (meta.date || "일시 없음"));
            btn.addEventListener("click", () => {
              // #10640 7: 제목을 누르면 고르기(네모 칸)는 그대로 두고, 기록을 읽어
              // '회의 정리' 탭으로 옮겨 간다. 쓰던 글이 있으면 먼저 묻는다.
              if (busy) {
                setNotice(archiveNoticeEl(), "요약을 만드는 중입니다. 끝난 뒤 열어 주세요.", "info");
                return;
              }
              if (meetingNotesHasUnsaved()) { askOpenRecord(f, li); return; }
              void openArchiveRecord(f);
            });
            li.appendChild(btn);
            const moveUp = el("button", "council-record-move", "↑");
            moveUp.type = "button";
            moveUp.setAttribute("aria-label", f.name + " 위로");
            const moveDown = el("button", "council-record-move", "↓");
            moveDown.type = "button";
            moveDown.setAttribute("aria-label", f.name + " 아래로");
            // #10641: 물음 상자가 떠 있으면 ↑↓ 를 누를 때 상자를 닫고 바로 옆 기록과
            // 자리를 바꿉니다. 상자는 기록이 아니므로 건너뜁니다.
            const neighbour = (node, step) => {
              let walk = node;
              while (walk && !walk.classList.contains("council-archive-item")) {
                walk = step < 0 ? walk.previousElementSibling : walk.nextElementSibling;
              }
              return walk || null;
            };
            moveUp.addEventListener("click", () => {
              closeOpenAsk();
              const previous = neighbour(li.previousElementSibling, -1);
              if (previous) { ul.insertBefore(li, previous); announceMove(li); }
            });
            moveDown.addEventListener("click", () => {
              closeOpenAsk();
              const next = neighbour(li.nextElementSibling, 1);
              if (next) { ul.insertBefore(next, li); announceMove(li); }
            });
            const moves = el("span", "council-record-moves");
            moves.append(moveUp, moveDown);
            li.appendChild(moves);
            ul.appendChild(li);
          });
          arc.appendChild(ul);
          ul.addEventListener("change", (event) => {
            if (event.target && event.target.classList.contains("council-book-check")) countSelected();
          });
          arc.appendChild(moveStatus);
          countSelected();
          selectPeriod.addEventListener("click", () => { void runPeriod(); });
        }
      }

      function buildBookEditor(arc, pid, files) {
        let meetingFiles = [];
        const records = document.createElement("div");
        arc.replaceChildren(records);
        // The book editor is built before the lists are drawn: a stored book has
        // to reopen into it even when no record exists in this project yet.
        const bookResult = el("div", "council-result");
        bookResult.id = "councilBookResult";
        bookResult.hidden = true;
        const factCheck = el("p", "council-fact-check", "선택한 기록에 없는 내용이 없는지 사실관계를 확인해 주세요.");
        factCheck.id = "councilBookFactCheck";
        factCheck.setAttribute("role", "note");
        const factResult = el("p", "council-book-fact-result");
        factResult.id = "councilBookFactResult";
        factResult.setAttribute("role", "status");
        factResult.hidden = true;
        bookResult.appendChild(el("h3", null, "활동집 초안"));
        const bookOutput = document.createElement("textarea");
        bookOutput.id = "councilBookOutput";
        bookOutput.rows = 3;
        bookResult.appendChild(bookOutput);
        autoGrowResult(bookOutput);
        const bookNotice = noticeLine("councilBookNotice");
        const bookActions = el("div", "council-actions");
        const bookCopy = el("button", "council-primary", "복사");
        bookCopy.type = "button";
        bookCopy.id = "councilBookCopy";
        const bookSave = el("button", "council-save", "내 기록에 저장");
        bookSave.type = "button";
        bookSave.id = "councilBookSave";
        const bookHwpx = el("button", null, "한글(HWPX)");
        bookHwpx.type = "button";
        bookHwpx.id = "councilBookDownloadHwpx";
        bookHwpx.setAttribute("aria-label", "한글(HWPX) 파일로 내려받기");
        const bookDocx = el("button", null, "워드(DOCX)");
        bookDocx.type = "button";
        bookDocx.id = "councilBookDownloadDocx";
        bookDocx.setAttribute("aria-label", "워드(DOCX) 파일로 내려받기");
        const bookDl = el("button", null, "텍스트");
        bookDl.type = "button";
        bookDl.id = "councilBookDownload";
        const bookPcSave = el("button", null, PC_REF_COPY.save);
        bookPcSave.type = "button";
        bookPcSave.id = "councilBookPcSave";
        bookActions.append(bookCopy, bookSave, bookHwpx, bookDocx, bookDl, bookPcSave);
        bookActions.querySelectorAll("button").forEach((button) => button.classList.add("council-result-action"));
        bookResult.appendChild(bookActions);
        // #10192 2: the fact-check guidance comes after the result body/actions,
        // so it never reads before the draft itself.
        bookResult.append(factCheck, factResult);
        // #10641: 안내 아래 '고친 곳 보기' 접기. 처음에는 접혀 있고, '기간으로 고르기'
        // 접기와 같은 모양을 쓴다. 이 목록은 본문 칸·복사·내려받기·저장에 들어가지 않는다.
        const bookChanges = document.createElement("details");
        bookChanges.className = "council-book-changes-more";
        bookChanges.id = "councilBookChangesMore";
        bookChanges.hidden = true;
        bookChanges.appendChild(el("summary", null, "고친 곳 보기"));
        const bookChangesList = document.createElement("ol");
        bookChangesList.className = "council-book-changes-list";
        bookChangesList.id = "councilBookChangesList";
        bookChanges.appendChild(bookChangesList);
        bookResult.appendChild(bookChanges);

        const bookBtn = el("button", "council-generate", "선택 기록으로 활동집 초안 생성");
        bookBtn.type = "button";
        bookBtn.id = "councilBookGenerate";

        let bookBusy = false;
        let bookFailed = false;
        arc.appendChild(bookNotice);
        arc.appendChild(bookResult);
        // #10344 1: 확인할 곳은 결과칸 아래 따로 된 자리. 문서·복사·저장·내려받기에는 들어가지 않는다.
        const bookNotes = el("div", "council-book-notes");
        bookNotes.id = "councilBookNotes";
        bookNotes.hidden = true;
        bookNotes.appendChild(el("h3", null, "확인할 곳 (문서에는 들어가지 않습니다)"));
        const bookNotesList = el("div", "council-book-notes-list");
        bookNotes.appendChild(bookNotesList);
        arc.appendChild(bookNotes);
        function renderBookChecks(lines, message = "") {
          bookNotesList.replaceChildren();
          // 사라진 기록도 옛 활동집에 인용될 수 있다. 확인 글에서만 이름을 줄인다.
          const sources = new Map(meetingFiles.map((file) => [storedName(file), file]));
          (lines || []).forEach((line) => {
            const text = line.replace(/(^|[:：,]\s*|[“「\[])([^:：,\n“「\[]+?\.txt)\b/gi,
              (_, lead, name) => lead + savedFileCaptionParts(sources.get(name) || { name }).title);
            bookNotesList.appendChild(el("p", null, text));
          });
          bookNotes.hidden = !(lines && lines.length);
          factResult.textContent = message;
          factResult.hidden = !message;
        }

        // #10641: '고친 곳 보기'. 바뀐 문장은 고치기 전·고친 뒤를 짝으로, 빠진 문장과
        // 새로 들어간 문장은 한쪽만 보인다. 글은 textContent 로만 넣는다.
        function renderBookChanges(items) {
          bookChangesList.replaceChildren();
          const list = Array.isArray(items) ? items : [];
          list.forEach((item) => {
            const row = document.createElement("li");
            row.className = "council-book-change";
            row.setAttribute("data-kind", item.kind);
            const kind = item.kind === "removed" ? "뺀 문장"
              : item.kind === "added" ? "더한 문장" : "바뀐 문장";
            row.appendChild(el("p", "council-book-change-kind", kind));
            const add = (cls, tag, text) => {
              const line = el("p", "council-book-change-line " + cls);
              line.appendChild(el("span", "council-book-change-tag", tag));
              line.appendChild(el("span", "council-book-change-text", String(text == null ? "" : text)));
              row.appendChild(line);
            };
            if (item.kind !== "added") add("council-book-change-before", "고치기 전", item.before);
            if (item.kind !== "removed") add("council-book-change-after", "고친 뒤", item.after);
            bookChangesList.appendChild(row);
          });
          bookChanges.open = false;
          bookChanges.hidden = !list.length;
        }


        function refreshBookSave() {
          bookSave.disabled = bookBusy || bookFailed || !String(bookOutput.value || "").trim();
        }
        refreshBookSave();

        bookBtn.addEventListener("click", async () => {
          const checked = Array.from(document.querySelectorAll(".council-book-check:checked"));
          if (!checked.length) {
            setNotice(bookNotice, "기록을 하나 이상 골라 주세요.", "error");
            if (typeof bookNotice.scrollIntoView === "function") {
              try { bookNotice.scrollIntoView({ block: "nearest" }); } catch (_) {}
            }
            return;
          }
          if (bookBusy) return;
          bookBusy = true;
          // #10580 6: the 활동집 tab says it is building, also when the owner
          // has moved back to the 회의 정리 tab.
          setMeetingTabBusy("book", true);
          const originalLabel = beginGeneration(bookBtn);
          const stopClock = startGenerationClock(bookBtn, null);
          refreshBookSave();
          let stage = "read";
          setNotice(bookNotice, "선택한 회의 기록을 불러오는 중…", "busy");
          try {
            const contents = [];
            for (const checkbox of checked) {
              const file = meetingFiles.find((item) => item.id === checkbox.value);
              if (!file) continue;
              const res = await fetch("/api/projects/" + encodeURIComponent(pid) + "/files/" + encodeURIComponent(file.id), { credentials: "include" });
              if (!res.ok) throw new Error("선택한 회의 기록을 불러오지 못했습니다: " + file.name);
              const data = await res.json();
              if (!data || !data.file || typeof data.file.content !== "string" || !data.file.content.trim()) {
                throw new Error("선택한 회의 기록의 본문이 비어 있거나 올바르지 않습니다: " + file.name);
              }
              contents.push("[기록: " + data.file.name + "]\n" + data.file.content);
            }
            setNotice(bookNotice, "활동집 초안을 만드는 중…", "busy");
            renderBookChecks([]);
            // #10641: 새로 만들기를 시작하면 앞의 '고친 곳 보기'는 사라진다.
            renderBookChanges([]);
            stage = "generate";
            const answer = await apiChat(buildBookPrompt(contents), "meeting", (partial) => {
              setResultValue(bookOutput, splitBookDraft(partial).body);
              bookResult.hidden = false;
            });
            const first = splitBookDraft(answer);
            setResultValue(bookOutput, first.body);
            // Same stream route and util scope as the generation call: a second
            // pass brings overstated sentences back to the source level. The check
            // block is split off first; a failed second pass keeps the first draft
            // and its checks.
            let final = first;
            let factMessage = "";
            let changeItems = null;
            try {
              const checked = await apiChat(buildBookFactCheckPrompt(contents, first.body), "meeting");
              final = mergeBookCheck(first, checked);
              // #10641: 화면에 보이는 숫자와 목록은 AI 가 말한 수가 아니라
              // 실제로 달라진 문장 수다. 견주지 못하면 지금 안내를 그대로 두고 단추가 없다.
              try {
                changeItems = bookChangeList(first.body, final.body);
              } catch (_) {
                changeItems = null;
              }
              const places = changeItems ? changeItems.length : final.count;
              factMessage = places > 0 ? "원문과 대조해 " + places + "곳을 고쳤습니다" : "원문과 대조했습니다";
            } catch (_) {
              // Keep the first draft; only the notice tells the writer to check.
              factMessage = "원문 대조를 하지 못했습니다. 사실관계를 직접 확인해 주세요";
            }
            setResultValue(bookOutput, final.body);
            renderBookChecks(final.notes, factMessage);
            renderBookChanges(changeItems);
            bookResult.hidden = false;
            bookFailed = false;
            finishGeneration(bookNotice, bookResult);
          } catch (e) {
            // A record that could not be read is a concrete sentence; a
            // generation failure uses the shared Korean copy.
            bookFailed = true;
            const sentence = stage === "generate"
              ? generationFailureText(e)
              : String(e && e.message ? e.message : e);
            if (stage === "generate") setNoticeWithRetry(bookNotice, sentence, () => bookBtn.click());
            else setNotice(bookNotice, sentence, "error");
            if (!String(bookOutput.value || "").trim()) bookResult.hidden = true;
          } finally {
            stopClock();
            endGeneration(bookBtn, originalLabel);
            bookBusy = false;
            setMeetingTabBusy("book", false);
            bookBtn.disabled = document.querySelectorAll(".council-book-check:checked").length === 0;
            refreshBookSave();
          }
        });
        wireCopy(bookCopy, bookOutput);
        wirePcSave(bookPcSave, bookOutput, bookNotice, () => {
          const firstLine = String(bookOutput.value || "").split("\n", 1)[0].trim();
          return "활동집_" + (fileNamePart(firstLine.replace(/^[0-9]+\.\s*/, "")) || "초안");
        }, {
          kind: "book",
          baseName: () => {
            const firstLine = String(bookOutput.value || "").split("\n", 1)[0].trim();
            return "활동집_" + (fileNamePart(firstLine.replace(/^[0-9]+\.\s*/, "")) || "초안");
          },
          title: () => fileNamePart(bookTitleFromDraft(bookOutput.value)) || "활동집",
        });
        bookDl.addEventListener("click", () => {
          const text = String(bookOutput.value || "").trim();
          if (text) downloadText(text, bookFileName(text));
        });
        wireResultDownloads({
          hwpxBtn: bookHwpx, docxBtn: bookDocx, kind: "book",
          baseName: () => bookBaseName(bookOutput.value),
          title: () => fileNamePart(String(bookOutput.value || "").split("\n", 1)[0].replace(/^[0-9]+\.\s*/, "")) || "활동집",
          text: () => String(bookOutput.value || "").trim(),
        });

        // The draft is a product, not scratch: it persists through the same
        // project-file channel under the book name rule. One press must never
        // create two copies, so the button is armed only while nothing is in
        // flight and the list is refreshed from the server afterwards.
        let bookSaving = false;
        bookSave.addEventListener("click", async () => {
          const text = bookOutput.value;
          if (!text.trim() || bookSaving || bookSave.disabled) return;
          clearSaveFailure(bookActions);
          bookSaving = true;
          bookSave.disabled = true;
          bookSave.textContent = "저장 중…";
          const outcome = await saveCouncilText({
            pid, name: bookFileName(text), text, kind: "book", anchor: bookSave,
          });
          bookSaving = false;
          bookSave.textContent = "내 기록에 저장";
          refreshBookSave();
          if (!outcome.file) {
            if (outcome.failure) showSaveFailure(bookNotice, bookActions, outcome.failure, () => bookSave.click());
            return;
          }
          const saved = outcome.file;
          showSavedName(bookNotice, saved);
          // 저장된 활동집 목록만 갱신해 초안과 확인 글, 원문 대조 결과를 함께 유지한다.
          bookSave.textContent = "저장됨";
          setTimeout(() => { bookSave.textContent = "내 기록에 저장"; }, 1500);
          renderBookList(await listProjectFiles(pid));
          // querySelectorAll returns a NodeList, which has no .find.
          const opened = Array.from(arc.querySelectorAll(".council-book-open"))
            .find((b) => saved.id != null && b.getAttribute("data-file-id") === String(saved.id));
          if (opened) opened.setAttribute("aria-current", "true");
        });

        const bookSec = el("div", "council-book-list council-saved-list");
        arc.appendChild(bookSec);
        function renderBookList(records) {
          const bookFiles = newestSavedFiles(records.filter(isBookFile));
          bookSec.replaceChildren();
          bookSec.hidden = !bookFiles.length;
          if (!bookFiles.length) return;
          bookSec.appendChild(el("h3", null, "저장된 활동집"));
          const bookUl = document.createElement("ul");
          bookFiles.forEach((f) => {
            const li = document.createElement("li");
            li.className = "council-saved-item";
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "council-book-open council-saved-open";
            btn.title = storedName(f);
            btn.setAttribute("data-file-id", String(f.id));
            applySavedFileCaption(btn, f);
            btn.addEventListener("click", async () => {
              const content = await fetchProjectFile(pid, f.id).catch(() => null);
              if (typeof content !== "string") {
                showInlineNotice(bookNotice, "저장된 활동집의 본문을 읽을 수 없습니다.", "error");
                return;
              }
              bookResult.hidden = false;
              // #10246 1: 옛 원고를 열 때도 화면에는 정리된 글을 보여 준다.
              // 저장된 파일 자체는 건드리지 않는다(다시 저장할 때만 새 파일).
              const stored = splitBookDraft(content);
              setResultValue(bookOutput, stored.body);
              renderBookChecks(stored.notes);
              // #10641: 저장된 활동집을 다시 열면 앞의 '고친 곳 보기'는 사라진다.
              renderBookChanges([]);
              bookFailed = false;
              setNotice(bookNotice, "");
              refreshBookSave();
              if (typeof bookOutput.focus === "function") bookOutput.focus();
            });
            li.appendChild(btn);
            bookUl.appendChild(li);
          });
          bookSec.appendChild(bookUl);
        }
        renderBookList(files);
        return (nextFiles, meta) => {
          meetingFiles = nextFiles;
          renderMeetingRecords(records, pid, meetingFiles, meta, bookBtn, () => bookBusy);
        };
      }

      // The archive and the stored-book list load when the tool opens, the same
      // way the speech list does and the way util-menu.js does it: a re-entry
      // must show what is already stored before anything is saved again.
      refreshArchive(archive);
      onCountryChange(() => refreshArchive(archive, true));

      return { refreshArchive };
    }

    return {
      build(host) { buildForm(host); },
      buildPrompt: buildMeetingPrompt,
      buildBookPrompt,
      buildBookFactCheckPrompt,
      splitBookDraft,
      mergeBookCheck,
      bookChanges: bookChangeList,
      // The PC check runs when the tool is actually opened, never at page load.
      onOpen() { if (pcSection) pcSection.check(); },
      // #10580 7: the home search opens the 회의정리 screen on the matching tab.
      openTab(key) { if (meetingTabsApi) meetingTabsApi.open(key); },
      currentTab() { return meetingTabsApi ? meetingTabsApi.current() : "notes"; },
    };
  })();

  // #6065: the stored lists are country-scoped by sameCountry(), but they were only
  // ever re-filtered when a tool rebuilt them. Switching the content country left the
  // previous country's documents on screen until a save or a reload. Each list scope
  // registers its own refresher here, so the control that changes the generation
  // language also refreshes what it claims is stored for that language.
  function onCountryChange(refresh) {
    const select = host("councilCountry");
    if (select) select.addEventListener("change", refresh);
  }

  function syncCountrySelect() {
    const select = host("councilCountry");
    if (!select) return;
    // B10: the page offers Korean only. A host that still carries an older
    // stored choice (uk/fr) must not save new documents under a language the
    // screen cannot show: the selector's own options decide what is reachable.
    const options = Array.from(select.options || select.children || []).map((o) => String(o.value));
    const stored = currentCountry();
    const country = options.length && options.indexOf(stored) < 0 ? "kr" : stored;
    if (country !== stored) {
      try { if (store()) store().setItem(COUNTRY_KEY, country); } catch (_) {}
    }
    select.value = country;
    // init()(평소 로드)과 enterSignedIn()(로그인 후) 이 모두 부른다. 리스너는 한 번만 건다.
    if (session.countryBound) return;
    session.countryBound = true;
    select.addEventListener("change", () => {
      const next = COUNTRY_INSTRUCTIONS[select.value] === undefined ? "kr" : select.value;
      try { if (window.localStorage) window.localStorage.setItem(COUNTRY_KEY, next); } catch (_) {}
      setStatus(next === "kr" ? "" : "생성 결과의 언어가 바뀝니다(저장 문서는 그대로).");
    });
  }

  // ── AI 등급 (2026-11-05) ──────────────────────────────────────────────────
  // This page ships no Chat tier picker, so every request used to carry
  // tier:"free" — a Plus/Pro/Max or administrator account generated on the
  // Free tier here. The signed-in account's stored selection (#5222 contract:
  // GET/PUT /api/account/model-selection, the same row Chat reads and writes)
  // now decides the tier, and the header offers exactly the tiers the server
  // says this account may use, labelled as Chat labels them. The server
  // re-verifies every choice (PUT) and every request (/api/chat/stream); the
  // list here is presentation, never authority. No model or provider name is
  // ever shown — only PADIEM tiers.
  const TIER_ORDER = Object.freeze(["free", "plus", "pro", "max"]);
  const TIER_LABELS = Object.freeze({
    free: "Padiem Free", plus: "Padiem Plus", pro: "Padiem Pro", max: "Padiem Max", admin: "Padiem 관리자",
  });
  const MODEL_SELECTION_PATH = "/api/account/model-selection";
  const tierState = { current: "free", allowed: ["free"], admin: false, loaded: false, bound: false };

  function currentTier() {
    if (tierState.loaded) return tierState.current;
    // Before the account's selection is known (or on a host that embeds the
    // Chat picker) the Chat selection, if any, still answers; otherwise Free.
    const selected = window.PadiemTierSelection?.get?.();
    return ["free", "plus", "pro", "max", "admin"].includes(selected) ? selected : "free";
  }

  function tierChoices() {
    const choices = tierState.allowed.slice();
    if (tierState.admin) choices.push("admin");
    return choices;
  }

  function renderTierSelect() {
    const wrap = host("councilTierWrap");
    const select = host("councilTier");
    if (!wrap || !select) return;
    const choices = tierChoices();
    if (typeof select.replaceChildren === "function") select.replaceChildren();
    choices.forEach((tier) => {
      const option = document.createElement("option");
      option.value = tier;
      option.textContent = TIER_LABELS[tier] || tier;
      if (tier === tierState.current) option.selected = true;
      select.appendChild(option);
    });
    select.value = tierState.current;
    // #8778 G: a single available tier is a static badge, not a disabled select.
    const single = choices.length <= 1;
    const badge = host("councilTierBadge");
    select.disabled = single;
    select.hidden = single;
    if (badge) {
      badge.hidden = !single;
      badge.textContent = single ? (TIER_LABELS[choices[0]] || choices[0] || "") : "";
    }
    wrap.hidden = !session.signedIn;
  }

  function hideTierSelect() {
    const wrap = host("councilTierWrap");
    if (wrap) wrap.hidden = true;
  }

  function setTierStatus(text) {
    const node = host("councilTierStatus");
    if (!node) return;
    node.textContent = text || "";
    node.hidden = !text;
  }

  // The auth status grade is the baseline (default = the account's own tier,
  // the same highest-available rule the server applies); the stored selection
  // refines it. A failed read keeps the baseline — never a lower tier than the
  // account has, never a higher one than the server listed.
  async function loadTierSelection(memberGrade) {
    const grade = TIER_ORDER.indexOf(memberGrade) >= 0 ? memberGrade : "free";
    tierState.allowed = TIER_ORDER.slice(0, TIER_ORDER.indexOf(grade) + 1);
    tierState.current = grade;
    tierState.admin = false;
    tierState.loaded = true;
    try {
      const res = await fetch(MODEL_SELECTION_PATH, {
        credentials: "include",
        cache: "no-store",
        headers: { Accept: "application/json" },
      });
      if (res.ok) {
        const data = await res.json().catch(() => null);
        if (data && Array.isArray(data.allowed_tiers)) {
          const allowed = data.allowed_tiers.filter((tier) => TIER_ORDER.indexOf(tier) >= 0);
          if (allowed.length) tierState.allowed = allowed;
          tierState.admin = data.admin_available === true;
          const restorable = typeof data.restorable_tier === "string" ? data.restorable_tier : "";
          if (tierChoices().indexOf(restorable) >= 0) tierState.current = restorable;
          else tierState.current = tierChoices()[tierChoices().length - 1];
        }
      }
    } catch (_) { /* the auth-status grade stays */ }
    renderTierSelect();
    return tierState.current;
  }

  function bindTierSelect() {
    const select = host("councilTier");
    if (!select || tierState.bound) return;
    tierState.bound = true;
    select.addEventListener("change", async () => {
      const wanted = String(select.value || "");
      const previous = tierState.current;
      if (wanted === previous || tierChoices().indexOf(wanted) < 0) { select.value = previous; return; }
      setTierStatus("");
      let res;
      try {
        res = await fetch(MODEL_SELECTION_PATH, {
          method: "PUT",
          credentials: "include",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ tier: wanted }),
        });
      } catch (_) {
        res = null;
      }
      if (res && res.status >= 400 && res.status < 500) {
        // The server's own gate said no (401/403/422): the account may not
        // use this tier, so the choice is not applied here either.
        tierState.current = previous;
        select.value = previous;
        if (res.status === 401) markSessionLost();
        else setTierStatus("이 계정에서는 고를 수 없는 AI 등급입니다.");
        return;
      }
      // Saved, or the preference store was unreachable: the choice applies to
      // this page now, and every request is still verified by the server.
      tierState.current = wanted;
      if (!res || !res.ok) setTierStatus("AI 등급 선택을 계정에 저장하지 못했습니다. 이 화면에서는 적용됩니다.");
    });
  }

  // ── independent entry wiring: auth gate, then build all three tools ──────

  // 계정 구분: /api/auth/status 의 user.email(없으면 name). 세션이 끝난 뒤 돌아온 사람이 같은
  // 계정인지 다른 계정인지 가리는 데만 쓴다 — 화면에 띄우거나 저장·권한의 근거로 쓰지 않는다.
  function accountKeyOf(user) {
    const email = user && typeof user.email === "string" ? user.email.trim().toLowerCase() : "";
    if (email) return email;
    const name = user && typeof user.name === "string" ? user.name.trim() : "";
    return name || "";
  }

  async function readAuthStatusOnce() {
    const res = await fetch("/api/auth/status", {
      credentials: "include",
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
    if (!res.ok) {
      // #6127: a 5xx is the server failing to answer, not a verdict about this
      // visitor. Chat draws the same line for the runtime's NoGilError race
      // (#5479), where every dynamic route can 500 while the account itself is
      // untouched. 401/403 IS such a verdict about the visitor, so it is returned
      // quietly and never re-asked.
      if (res.status >= 500) throw new Error("auth status unavailable");
      return { signedIn: false, methods: null, memberGrade: null, account: null, unavailable: false };
    }
    const data = await res.json().catch(() => null);
    if (!data) throw new Error("auth status unavailable");
    return {
      signedIn: !!(data && data.authenticated === true),
      methods: (data && data.methods) || null,
      // The server-verified grade (auth_routes member_grade); a presentation
      // hint only — every request is re-checked by the model gates.
      memberGrade: data && typeof data.member_grade === "string" ? data.member_grade : null,
      account: accountKeyOf(data && data.user),
      unavailable: false,
    };
  }

  // #6114 as solved for Chat: a Python Worker restart can eat one status read, so
  // a request that produced NO answer is re-asked ONCE before the page says the
  // state cannot be determined. Measured on production, one re-ask takes the
  // "cannot tell" rate from 30% of loads to 10%; a definitive answer is never
  // re-asked, so a signed-out visitor pays one round trip, not two.
  async function checkSignedIn() {
    let outcome = null;
    for (let attempt = 0; attempt < 2 && !outcome; attempt += 1) {
      try {
        outcome = await readAuthStatusOnce();
      } catch (_) {
        outcome = null;
      }
    }
    // fail-closed gate, unchanged from the retired councillor screen: nothing is attached unless
    // the server itself says this cookie is authenticated, and an unanswered read
    // is not permission.
    return outcome || { signedIn: false, methods: null, memberGrade: null, account: null, unavailable: true };
  }

  // ── session and selection state (this page's UI state, never an authority) ──
  // The three cards are the entry: one chosen tool, one panel. A signed-out visit
  // logs in here (the existing same-origin session contract), then continues into
  // the tool it had picked. No new endpoint, store, token or account system.
  const TOOLS = Object.freeze(["speech", "sns", "meeting"]);
  const LABELS = Object.freeze({ speech: "축사·인사말", sns: "SNS 홍보", meeting: "회의정리·활동집" });
  // #10280: 로그인은 공통 로그인 화면 하나다. 서버의 return_to 허용 목록은 이 앱 주소 하나만
  // 정확히 받으므로 #/sns 같은 조각을 붙이지 않는다(고른 도구는 저장소에 적어 둔다).
  const SHARED_LOGIN_URL = "/auth/shared/start?return_to=%2Fapps%2Fcouncil%2F";
  const AUTH_CHECK_FAILED_MESSAGE = "로그인 상태 확인에 실패했습니다. 다시 시도해 주세요.";
  const SESSION_EXPIRED_MESSAGE = "로그인이 풀렸습니다. 다시 로그인하면 이 화면에서 이어 갑니다.";
  const NEW_TAB_LOGIN_HINT = "로그인은 새 탭에서 열립니다. 마친 뒤 이 탭으로 돌아오면 쓰던 글이 그대로 있습니다.";
  const OTHER_ACCOUNT_MESSAGE = "다른 계정으로 로그인했습니다. 쓰던 글을 복사해 둔 뒤 새로고침해 주세요.";
  const session = { signedIn: false, built: false, bound: false, selected: null, pending: null,
                     unavailable: false, themeBound: false, lost: false, otherAccount: false,
                     accountKey: null, leaving: false, returnBound: false, authCheckBusy: false };
  let bodies = {};

  function host(id) { return document.getElementById(id); }

  // ── 정적 자산 버전(2026-11-01 캐시 무효화) ──────────────────────────────
  // app_factory가 서빙 때 index.html에 싣는 내용 해시 지도(?v=<sha1 앞 8자)를
  // 읽어 동적 로더의 URL에도 같은 버전을 붙인다. 지도가 없으면(파일 직접 열기,
  // 시험 하네스) 버전 없는 원래 주소를 그대로 쓴다 — 서빙 계약의 변화가 없다.
  const ASSET_VERSIONS = (function () {
    try {
      const el = document.getElementById("padiem-asset-versions");
      const parsed = el ? JSON.parse(el.textContent || "{}") : {};
      return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
    } catch (_) { return {}; }
  })();
  function versionedAsset(url) {
    const raw = String(url || "");
    // A script/link .src setter resolves the string to an absolute URL in a real
    // browser (…/apps/council/static/x.js). Accept both that form and the local
    // ./static/x.js form the loaders pass in.
    const match = /(?:^|\/)static\/([^?#]+)/.exec(raw);
    const digest = match && ASSET_VERSIONS[match[1]];
    return digest ? raw.split("?")[0] + "?v=" + digest : raw;
  }
  function setBadge(text) { const node = host("councilAuthBadge"); if (node) node.textContent = text; }
  function setStatus(text) {
    const node = host("councilAuthStatus");
    if (!node) return;
    node.textContent = text || "";
    node.hidden = !text;
  }
  function hideAccountMenu() {
    const menu = host("councilAccountMenu");
    if (menu) menu.hidden = true;
  }
  function syncAuthAction() {
    const action = host("councilAuthAction");
    if (!action) return;
    const menu = host("councilAccountMenu");
    action.hidden = false;
    action.setAttribute("aria-controls", "councilAccountMenu");
    action.textContent = session.signedIn ? "내 계정" : "로그인";
    action.setAttribute("aria-expanded", menu && !menu.hidden ? "true" : "false");
  }
  function setAuthLink(visible) {
    const link = host("councilAuthLoginLink");
    if (link) link.hidden = !visible;
  }
  function setNewTabHint(visible) {
    const hint = host("councilAuthNewTabHint");
    if (hint) hint.hidden = !visible;
  }
  function showAuthPanel(message, badge) {
    hideAccountMenu();
    const panel = host("councilAuthPanel");
    if (panel) panel.hidden = false;
    syncAuthAction();
    setBadge(badge || "로그인 필요");
    setStatus(message || "");
    // 초점은 창 안으로: 보이는 로그인 단추, 없으면 닫기 단추.
    const link = host("councilAuthLoginLink");
    const target = link && !link.hidden ? link : host("councilAuthClose");
    if (target && typeof target.focus === "function") target.focus();
  }
  function hideAuthPanel() {
    const panel = host("councilAuthPanel");
    if (panel) panel.hidden = true;
    syncAuthAction();
    setStatus("");
  }
  function closeAuthPanel() {
    session.pending = null;
    hideAuthPanel();
  }

  function store() {
    // A host may refuse storage (private mode, and the module harness runs this
    // file with no storage at all). Selection then lives in the URL only.
    try { return window.localStorage || null; } catch (_) { return null; }
  }
  function rememberedTool() {
    try {
      const value = store() && store().getItem("padiem-council-tool");
      return TOOLS.indexOf(value) >= 0 ? value : null;
    } catch (_) { return null; }
  }
  function rememberTool(tool) {
    try { if (store()) store().setItem("padiem-council-tool", tool); } catch (_) {}
  }
  function toolFromUrl() {
    const hash = (window.location && window.location.hash) || "";
    const value = hash.replace(/^#\/?/, "");
    return TOOLS.indexOf(value) >= 0 ? value : null;
  }
  function writeToolToUrl(tool) {
    const history = window.history;
    if (!tool || !history || typeof history.replaceState !== "function") return;
    try { history.replaceState(null, "", "#/" + tool); } catch (_) {}
  }

  function cardButtons() {
    return Array.from(document.querySelectorAll(".council-card-select"));
  }

  function focusToolPanel(tool) {
    const body = bodies[tool];
    const field = body ? body.querySelector("input") : null;
    if (field && typeof field.focus === "function") field.focus();
    // 좁은 화면에서는 상단 nav가 숨고(901px부터 열린다) 카드가 곧 메뉴다. 그때 카드
    // 틀을 화면 맨 위로 올리면 방금 연 도구의 첫 입력이 접힌 아래로 밀려, 카드를
    // 눌러도 "아무 일도 없었다"로 보인다. 스크롤 기준은 카드가 아니라 연 도구 본문이다.
    const panel = body && typeof body.scrollIntoView === "function" ? body : host("council-" + tool);
    if (panel && typeof panel.scrollIntoView === "function") {
      try { panel.scrollIntoView({ block: "start" }); } catch (_) {}
    }
  }

  function paintNavCurrent(tool) {
    document.querySelectorAll("[data-nav]").forEach((item) => {
      const active = item.getAttribute("data-nav") === tool;
      if (typeof item.setAttribute !== "function") return;
      if (active) item.setAttribute("aria-current", "page");
      else if (typeof item.removeAttribute === "function") item.removeAttribute("aria-current");
    });
  }

  function applySelection(tool, moveFocus) {
    session.selected = tool;
    if (tool) hideSearchStatus();
    paintNavCurrent(tool);
    TOOLS.forEach((key) => {
      const body = bodies[key];
      if (body) body.hidden = key !== tool;
      const section = host("council-" + key);
      if (section && section.classList) section.classList[ key === tool ? "add" : "remove"]("active");
    });
    cardButtons().forEach((button) => {
      const active = button.dataset.tool === tool;
      button.setAttribute("aria-expanded", active ? "true" : "false");
      if (button.classList) button.classList[active ? "add" : "remove"]("active");
      const label = LABELS[button.dataset.tool] || "";
      // 시안 04의 카드 동작 문구. 열린 카드는 "닫기"로 되돌아온다.
      button.textContent = active ? "닫기" : "바로 시작하기 →";
      button.setAttribute("aria-label", label + " " + (active ? "닫기" : "바로 시작하기"));
    });
    if (tool) {
      rememberTool(tool);
      writeToolToUrl(tool);
      if (moveFocus) focusToolPanel(tool);
      // The PC check runs when this tool is actually opened, never on load.
      const opened = MODULES[tool];
      if (opened && typeof opened.onOpen === "function") opened.onOpen();
    }
    paintWorkspace(tool || null);
    return session.selected;
  }

  /** #10280: 로그인 전 방문자는 고른 도구를 적어 두고 같은 탭으로 공통 로그인에 간다.
   *  두 번 눌러도 한 번만 옮긴다. */
  function goToSharedLogin(tool) {
    if (session.leaving) return false;
    if (TOOLS.indexOf(tool) >= 0) { session.pending = tool; rememberTool(tool); }
    const loc = window.location;
    if (!loc || typeof loc.assign !== "function") return false;
    session.leaving = true;
    loc.assign(SHARED_LOGIN_URL);
    return true;
  }
  function showAuthUnavailablePanel() {
    setAuthLink(false);
    setNewTabHint(false);
    showAuthPanel(AUTH_CHECK_FAILED_MESSAGE, "로그인 확인 실패");
  }
  function showOtherAccountPanel() {
    setAuthLink(false);
    setNewTabHint(false);
    showAuthPanel(OTHER_ACCOUNT_MESSAGE, "로그인 필요");
  }
  function showSessionLostPanel() {
    if (session.otherAccount) { showOtherAccountPanel(); return; }
    setAuthLink(true);
    setNewTabHint(true);
    showAuthPanel(SESSION_EXPIRED_MESSAGE, "로그인 필요");
  }
  /** 로그인이 필요한 동작(카드·메뉴·검색·로그인 단추·공개 openLogin) 한 곳. */
  function openLoginHere(tool) {
    if (TOOLS.indexOf(tool) >= 0) session.pending = tool;
    // 쓰는 중 세션이 끝난 화면이면 이동하지 않는다: 쓰던 글이 날아간다.
    if (session.lost || session.otherAccount) { showSessionLostPanel(); return false; }
    // #6127: 서버가 상태를 답하지 못했을 때는 옮기지 않고 창에 알린다(게이트는 그대로 닫혀 있다).
    if (session.unavailable) { showAuthUnavailablePanel(); return false; }
    return goToSharedLogin(tool);
  }

  function bindCards() {
    if (session.bound) return;
    document.querySelectorAll(".council-card").forEach((card) => {
      card.addEventListener("click", (event) => {
        const tool = card.dataset.tool || (card.id || "").replace(/^council-/, "");
        if (TOOLS.indexOf(tool) < 0 || session.selected === tool) return;
        let node = event && event.target;
        const tags = ["BUTTON", "A", "INPUT", "TEXTAREA", "SELECT", "LABEL"];
        while (node && node !== card) {
          const cls = typeof node.className === "string" ? node.className : "";
          if (cls.indexOf("council-card-body") >= 0) return;
          if (tags.indexOf(String(node.tagName || "").toUpperCase()) >= 0) return;
          node = node.parentElement;
        }
        if (!session.signedIn) { openLoginHere(tool); return; }
        applySelection(tool, true);
      });
    });
    cardButtons().forEach((button) => {
      button.addEventListener("click", () => {
        const tool = button.dataset.tool;
        if (!session.signedIn) { openLoginHere(tool); return; }
        applySelection(session.selected === tool ? null : tool, true);
      });
    });
    const action = host("councilAuthAction");
    if (action) action.addEventListener("click", () => {
      if (session.signedIn) {
        const menu = host("councilAccountMenu");
        if (menu) menu.hidden = !menu.hidden;
        syncAuthAction();
        return;
      }
      if (session.lost || session.otherAccount) { showSessionLostPanel(); return; }
      // #10280 2: 상태를 답하지 못했을 때 '로그인'을 다시 누르면 한 번 더 확인한다.
      if (session.unavailable) { void retryAuthStatus(); return; }
      openLoginHere(session.selected);
    });
  }

  // #10280 2: 서버가 로그인 상태를 답하지 못한 뒤 다시 눌렀을 때의 한 번의 재확인.
  async function retryAuthStatus() {
    if (session.authCheckBusy) return;
    session.authCheckBusy = true;
    let auth = null;
    try { auth = await checkSignedIn(); } catch (_) { auth = null; } finally { session.authCheckBusy = false; }
    if (!auth) return;
    session.unavailable = !!auth.unavailable;
    if (auth.unavailable) { showAuthUnavailablePanel(); return; }
    if (auth.signedIn) { await enterSignedIn(auth); return; }
    // 이제 서버가 '로그인 전'이라고 답했다: 적어 둔 도구를 가지고 공통 로그인으로 간다.
    session.leaving = false;
    openLoginHere(session.pending);
  }

  async function enterSignedIn(prechecked) {
    const auth = prechecked || await checkSignedIn();
    session.signedIn = auth.signedIn;
    session.unavailable = !!auth.unavailable;
    if (!session.signedIn) { showAuthUnavailablePanel(); return false; }
    session.lost = false;
    session.otherAccount = false;
    session.accountKey = auth.account || session.accountKey;
    setBadge("로그인됨");
    hideAuthPanel();
    syncCountrySelect();
    // syncCountrySelect sets the value without dispatching, so the pills follow it here.
    applyTheme(selectedCountry(), theme.style);
    await loadTierSelection(auth.memberGrade);
    buildToolPanels();
    const wanted = session.pending || toolFromUrl() || rememberedTool();
    const focusWanted = Boolean(session.pending);
    session.pending = null;
    applySelection(TOOLS.indexOf(wanted) >= 0 ? wanted : null, focusWanted);
    return true;
  }

  const MODULES = Object.freeze({ speech: speechModule, sns: snsModule, meeting: meetingModule });

  function buildToolPanels() {
    if (session.built) return;
    TOOLS.forEach((key) => {
      const hostNode = bodies[key];
      if (hostNode && MODULES[key]) MODULES[key].build(hostNode);
    });
    session.built = true;
  }

  function bindAuthForm() {
    const close = host("councilAuthClose");
    if (close && close.dataset.councilCloseBound !== "1") {
      close.dataset.councilCloseBound = "1";
      close.addEventListener("click", closeAuthPanel);
    }
    const logout = host("councilAccountLogout");
    if (logout && logout.dataset.councilLogoutBound !== "1") {
      logout.dataset.councilLogoutBound = "1";
      logout.addEventListener("click", async (event) => {
      if (event && typeof event.preventDefault === "function") event.preventDefault();
      hideAccountMenu();
      syncAuthAction();
      try {
        const res = await fetch("/api/auth/logout", {
          method: "POST", credentials: "include", headers: { Accept: "application/json" },
        });
        if (res.ok && window.location && typeof window.location.reload === "function") {
          window.location.reload();
        }
      } catch (_) { /* Keep the current session if logout did not succeed. */ }
      });
    }
    if (session.authPanelBound) return;
    session.authPanelBound = true;
    document.addEventListener("pointerdown", (event) => {
      const panel = host("councilAuthPanel");
      if (panel && !panel.hidden && typeof panel.contains === "function"
          && !panel.contains(event.target) && event.target !== host("councilAuthAction")) {
        closeAuthPanel();
      }
      const menu = host("councilAccountMenu");
      const action = host("councilAuthAction");
      if (menu && !menu.hidden && typeof menu.contains === "function"
          && !menu.contains(event.target) && event.target !== action) {
        hideAccountMenu();
        syncAuthAction();
      }
    });
  }

  function markSessionLost() {
    if (!session.signedIn) return false;
    session.signedIn = false;
    session.lost = true;
    hideAccountMenu();
    hideTierSelect();
    showSessionLostPanel();
    return true;
  }

  // #10280 3: 원래 탭이 다시 보이거나 초점을 받으면 상태를 한 번 확인한다(겹쳐 부르지 않게).
  function watchReturnForLogin() {
    if (session.returnBound) return;
    session.returnBound = true;
    if (document && typeof document.addEventListener === "function") {
      document.addEventListener("visibilitychange", () => {
        if (typeof document.hidden === "boolean" && document.hidden) return;
        void recheckSessionAfterReturn();
      });
    }
    if (typeof window.addEventListener === "function") {
      window.addEventListener("focus", () => { void recheckSessionAfterReturn(); });
      // 공통 로그인에서 '뒤로'로 오면 브라우저가 이 화면을 떠나던 상태 그대로 되살린다.
      // 이동 중 표시를 풀지 않으면 '로그인'이 다시는 눌리지 않는다.
      window.addEventListener("pageshow", () => { session.leaving = false; });
    }
  }
  async function recheckSessionAfterReturn() {
    if (!session.lost || session.otherAccount || session.signedIn || session.authCheckBusy) return;
    session.authCheckBusy = true;
    let auth = null;
    try { auth = await checkSignedIn(); } catch (_) { auth = null; } finally { session.authCheckBusy = false; }
    if (!auth || !session.lost || session.otherAccount || session.signedIn) return;
    if (auth.unavailable || !auth.signedIn) return;  // 아직 로그인 전·서버 무응답: 창 그대로
    if (session.accountKey && auth.account && auth.account !== session.accountKey) {
      session.otherAccount = true;
      showOtherAccountPanel();
      return;
    }
    // 같은 계정: 창만 닫는다. 도구를 다시 만들거나 화면을 옮기지 않는다.
    session.signedIn = true;
    session.lost = false;
    session.unavailable = false;
    if (auth.account) session.accountKey = auth.account;
    hideAuthPanel();
    renderTierSelect();
    setBadge("로그인됨");
  }

  // ── 디자인 축: 국가 4 · 스타일 5 ───────────────────────────────────────
  // The two axes come from the #5967 정본 and stay as independent as it defines them: the
  // country picks the tone ramp and the photography, the style picks where that material is
  // used. 4 x 5 is therefore 4 + 5 CSS blocks, and the browser can reach all twenty.
  //
  // Neither axis becomes a new authority over data. The country still belongs to
  // #councilCountry, so the existing change listeners keep filtering the saved lists and the
  // archive and keep writing padiem-council-country; the pills above it are a mirror. The
  // style is the only new value and it gets its own key, beside padiem-council-country and
  // padiem-council-tool rather than replacing either.
  const DESIGN_COUNTRIES = Object.freeze(["kr", "us", "uk", "fr"]);
  const DESIGN_STYLES = Object.freeze(["classic", "modern", "dark", "light", "minimal"]);
  const COUNTRY_NAMES = Object.freeze({ kr: "한국", us: "미국", uk: "영국", fr: "프랑스" });
  const STYLE_NAMES = Object.freeze({ classic: "클래식", modern: "모던", dark: "다크", light: "라이트", minimal: "미니멀" });
  const theme = { country: "kr", style: "light", open: false };

  function rememberedStyle() {
    try {
      const value = store() && store().getItem("padiem-council-style");
      return DESIGN_STYLES.indexOf(value) >= 0 ? value : "light";
    } catch (_) { return "light"; }
  }
  function rememberStyle(style) {
    try { if (store()) store().setItem("padiem-council-style", style); } catch (_) {}
  }
  function selectedCountry() {
    const node = host("councilCountry");
    const value = node && node.value;
    return DESIGN_COUNTRIES.indexOf(value) >= 0 ? value : "kr";
  }
  function markGroup(group, attr, value) {
    if (!group || typeof group.querySelectorAll !== "function") return;
    // attribute-only: the only elements inside a group carrying the axis attribute are
    // its radios, and the harness resolves one selector token, not a compound.
    Array.from(group.querySelectorAll("[" + attr + "]")).forEach((button) => {
      const on = button.getAttribute(attr) === value;
      button.setAttribute("aria-checked", on ? "true" : "false");
      if (button.tabIndex !== undefined) button.tabIndex = on ? 0 : -1;
    });
  }
  function applyTheme(country, style) {
    const root = document.documentElement;
    theme.country = DESIGN_COUNTRIES.indexOf(country) >= 0 ? country : selectedCountry();
    theme.style = DESIGN_STYLES.indexOf(style) >= 0 ? style : rememberedStyle();
    if (root && root.dataset) {
      root.dataset.country = theme.country;
      root.dataset.style = theme.style;
    }
    markGroup(host("councilCountryGroup"), "data-country", theme.country);
    markGroup(host("councilStyleGroup"), "data-style", theme.style);
    const value = host("councilThemeValue");
    if (value) value.textContent = "국가 " + COUNTRY_NAMES[theme.country] + " · 스타일 " + STYLE_NAMES[theme.style];
    rememberStyle(theme.style);
    return { country: theme.country, style: theme.style };
  }
  function chooseCountry(country) {
    const node = host("councilCountry");
    if (node && node.value !== country) {
      node.value = country;
      if (typeof node.dispatchEvent === "function" && typeof Event === "function") {
        node.dispatchEvent(new Event("change", { bubbles: true }));
      }
    }
    applyTheme(country, theme.style);
  }
  // role=radio means the arrows move the choice, not the caret.
  function bindGroup(group, attr, choose) {
    if (!group || typeof group.querySelectorAll !== "function") return;
    const buttons = Array.from(group.querySelectorAll("[" + attr + "]"));
    buttons.forEach((button, index) => {
      button.addEventListener("click", () => choose(button.getAttribute(attr)));
      button.addEventListener("keydown", (event) => {
        const key = event && event.key;
        if (key !== "ArrowRight" && key !== "ArrowLeft" && key !== "ArrowDown" && key !== "ArrowUp") return;
        if (typeof event.preventDefault === "function") event.preventDefault();
        const step = (key === "ArrowRight" || key === "ArrowDown") ? 1 : -1;
        const next = buttons[(index + step + buttons.length) % buttons.length];
        if (!next) return;
        choose(next.getAttribute(attr));
        if (typeof next.focus === "function") next.focus();
      });
    });
  }
  function setThemePanel(open) {
    const panel = host("councilThemePanel");
    const trigger = host("councilThemeTrigger");
    theme.open = !!open;
    if (panel) panel.hidden = !open;
    if (trigger) trigger.setAttribute("aria-expanded", open ? "true" : "false");
  }
  function wireTheme() {
    if (session.themeBound) return;
    session.themeBound = true;
    applyTheme(selectedCountry(), rememberedStyle());
    bindGroup(host("councilCountryGroup"), "data-country", chooseCountry);
    bindGroup(host("councilStyleGroup"), "data-style", (style) => applyTheme(theme.country, style));
    const select = host("councilCountry");
    if (select && select.addEventListener) {
      select.addEventListener("change", () => applyTheme(selectedCountry(), theme.style));
    }
    const trigger = host("councilThemeTrigger");
    if (trigger) trigger.addEventListener("click", () => setThemePanel(!theme.open));
    const box = host("councilTheme");
    if (box && box.addEventListener) {
      box.addEventListener("click", (event) => { if (event) event.stopPropagation(); });
    }
    document.addEventListener("click", () => { if (theme.open) setThemePanel(false); });
    document.addEventListener("keydown", (event) => {
      if (!event || event.key !== "Escape") return;
      const authPanel = host("councilAuthPanel");
      if (authPanel && !authPanel.hidden) { closeAuthPanel(); return; }
      const accountMenu = host("councilAccountMenu");
      if (accountMenu && !accountMenu.hidden) { hideAccountMenu(); syncAuthAction(); return; }
      // A shared PC dialog that is open owns Escape: close the dialog, never the
      // editor behind it.
      const exchange = window.PadiemPcFileExchange;
      if (exchange && typeof exchange.isOpen === "function" && exchange.isOpen()) {
        if (typeof exchange.close === "function") exchange.close();
        return;
      }
      // Escape inside a field belongs to the field (it leaves the field or
      // closes the browser's own picker). It must never dismiss the editor and
      // throw away what the writer is typing.
      const target = event.target || document.activeElement || null;
      const tag = target && target.tagName ? String(target.tagName).toUpperCase() : "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (target && target.isContentEditable)) {
        return;
      }
      // 정본의 순서: 팝오버가 먼저 닫히고, 그 다음에 작업실이 홈으로 물러난다.
      if (theme.open) { setThemePanel(false); return; }
      if (session.selected) leaveWorkspace();
    });
  }

  // ── 작업실 전환 ────────────────────────────────────────────────────────
  // The 정본 keeps the home and the editor as two screens. Production hosts each editor
  // inside its own card, so the same result is reached by state, not by moving nodes: the
  // hero and the strip step out, the bar returns to the flow, and the open card becomes the
  // paper. Nothing here touches which panel is open — applySelection still owns that.
  function paintWorkspace(tool) {
    const root = document.documentElement;
    const bar = host("councilWorkspaceBar");
    const title = host("councilWorkspaceTitle");
    if (root && root.classList) root.classList[tool ? "add" : "remove"]("council-in-workspace");
    // 도구 화면 머리(작업실 막대)가 카드의 색·사진을 이어받는 키 — 시안 04의 시네마틱 어휘.
    if (root && root.dataset) {
      if (tool) root.dataset.activeTool = tool;
      else delete root.dataset.activeTool;
    }
    if (bar) bar.hidden = !tool;
    if (title) title.textContent = tool ? (LABELS[tool] || "") : "";
    // focusToolPanel brought the open card to the top, which carried this bar off the
    // screen with it. The bar is in the flow, so the script brings the reader to it.
    if (tool && bar && typeof bar.scrollIntoView === "function") {
      try { bar.scrollIntoView({ block: "start" }); } catch (_) {}
    }
  }
  function leaveWorkspace() {
    applySelection(null, false);
    try { if (store()) store().removeItem("padiem-council-tool"); } catch (_) {}
    try {
      const loc = window.location;
      if (loc && window.history && typeof window.history.replaceState === "function") {
        window.history.replaceState(null, "", (loc.pathname || "/") + (loc.search || ""));
      }
    } catch (_) {}
    const first = cardButtons()[0];
    if (first && typeof first.focus === "function") first.focus();
    if (typeof window.scrollTo === "function") { try { window.scrollTo(0, 0); } catch (_) {} }
  }
  function wireHome() {
    const back = host("councilBack");
    if (back) back.addEventListener("click", leaveWorkspace);
    const cta = host("councilHeroCta");
    if (!cta) return;
    cta.addEventListener("click", () => {
      // The primary CTA previews the tools; authentication is requested only on tool entry.
      const heading = host("councilWorksTitle");
      if (heading && typeof heading.scrollIntoView === "function") {
        try { heading.scrollIntoView({ block: "start" }); } catch (_) {}
      }
      const first = cardButtons()[0];
      if (first && typeof first.focus === "function") first.focus();
    });
  }

  // ── 시안(04) 상단 메뉴: 실제 있는 화면으로만 연결한다 ──────────────────
  // 시안의 활용 사례·가이드·공지사항은 이 앱에 화면이 없으므로 만들지 않았다.
  function wireMenu() {
    document.querySelectorAll("[data-nav]").forEach((item) => {
      item.addEventListener("click", () => {
        const nav = item.getAttribute("data-nav");
        if (nav === "home") { leaveWorkspace(); return; }
        if (nav === "tools") {
          if (session.selected) applySelection(null, false);
          scrollToWorks();
          const first = cardButtons()[0];
          if (first && typeof first.focus === "function") first.focus();
          return;
        }
        if (TOOLS.indexOf(nav) >= 0) {
          if (!session.signedIn) { openLoginHere(nav); return; }
          applySelection(nav, true);
        }
      });
    });
  }

  // ── 시안(04) 검색 상자: 실제 있는 도구 3종 안에서만 길을 찾아준다 ────────
  // 결과를 꾸미지 않는다: 어느 도구에도 걸리지 않으면 그 사실을 알리고
  // 실제 있는 업무 도구 목록으로 안내한다.
  const TOOL_KEYWORDS = {
    speech: ["연설"],
    sns: ["보도자료"],
    meeting: ["회의", "회의록", "활동집", "의정보고서"],
  };
  // #10580 7: on the 회의정리 screen the query also picks the tab —
  // 활동집·의정보고서 open the 활동집 tab, 회의·회의록 the 회의 정리 tab.
  function meetingTabForQuery(query) {
    const flat = String(query || "").toLowerCase();
    if (flat.indexOf("활동집") >= 0 || flat.indexOf("의정보고서") >= 0) return "book";
    if (flat.indexOf("회의") >= 0) return "notes";
    return null;
  }
  function bestToolFor(query) {
    const terms = String(query || "").toLowerCase().split(/\s+/).filter(Boolean);
    if (!terms.length) return null;
    // 카드 안의 저장 파일 이름에도 같은 낱말이 있을 수 있다.
    const exact = TOOLS.find((tool) => TOOL_KEYWORDS[tool].includes(terms.join(" ")));
    if (exact) return exact;
    let best = null;
    let bestScore = -1;
    TOOLS.forEach((tool) => {
      const card = host("council-" + tool);
      const hay = (((card && card.textContent) || "") || (LABELS[tool] || "")).toLowerCase();
      let all = true;
      let score = 0;
      terms.forEach((term) => {
        const hits = hay.split(term).length - 1;
        if (hits <= 0) all = false;
        score += hits;
      });
      if (all && score > bestScore) { best = tool; bestScore = score; }
    });
    return best;
  }
  function showSearchStatus(message) {
    const status = host("councilSearchStatus");
    if (!status) return;
    status.textContent = message;
    status.hidden = false;
  }
  function hideSearchStatus() {
    const status = host("councilSearchStatus");
    if (!status) return;
    status.hidden = true;
    status.textContent = "";
  }
  function scrollToWorks() {
    const heading = host("councilWorksTitle");
    if (heading && typeof heading.scrollIntoView === "function") {
      try { heading.scrollIntoView({ block: "start" }); } catch (_) {}
    }
  }
  function wireSearch() {
    const form = host("councilSearchForm");
    const input = host("councilSearch");
    if (!form || !input) return;
    form.addEventListener("submit", (event) => {
      if (event && typeof event.preventDefault === "function") event.preventDefault();
      const tool = bestToolFor(input.value);
      if (tool) {
        hideSearchStatus();
        if (!session.signedIn) { openLoginHere(tool); return; }
        applySelection(tool, true);
        if (tool === "meeting") meetingModule.openTab(meetingTabForQuery(input.value));
        return;
      }
      showSearchStatus("일치하는 업무 도구가 없습니다. 아래 도구 3종에서 확인해 보세요.");
      if (session.selected) applySelection(null, false);
      const status = host("councilSearchStatus");
      if (status && typeof status.scrollIntoView === "function") status.scrollIntoView({ block: "start" });
      else scrollToWorks();
    });
  }

  async function init() {
    if (!session.unloadBound && typeof window.addEventListener === "function") {
      session.unloadBound = true;
      window.addEventListener("beforeunload", (event) => {
        if (!councilUnsaved) return undefined;
        const message = "저장하지 않은 결과가 있습니다. 페이지를 떠나시겠습니까?";
        if (event && typeof event.preventDefault === "function") event.preventDefault();
        if (event) event.returnValue = message;
        return message;
      });
    }
    bodies = {
      speech: host("councilSpeechBody"),
      sns: host("councilSnsBody"),
      meeting: host("councilMeetingBody"),
    };
    bindCards();
    bindAuthForm();
    bindTierSelect();
    watchReturnForLogin();
    // The design axes belong to the page, not to the session: a signed-out visitor sees
    // the cinematic home and may change country and style before logging in.
    wireTheme();
    wireHome();
    wireMenu();
    wireSearch();
    // The page runs init() once at load; a second call must not stack a second
    // set of listeners, or one click would open and immediately close the panel.
    session.bound = true;
    const auth = await checkSignedIn();
    session.signedIn = auth.signedIn;
    session.accountKey = auth.account || null;
    if (!session.signedIn) {
      // fail-closed: the tool builders are not attached while signed out. The
      // cards stay readable as descriptions. #10280: choosing one remembers it
      // and goes straight to the shared login (same tab) instead of a panel here.
      // #6127: when the server could not answer at all, say so. The gate stays
      // closed either way; only the report to the user differs, so a runtime
      // fault is not presented as "you are not signed in".
      hideAuthPanel();
      setBadge(auth.unavailable ? "로그인 확인 실패" : "로그인 필요");
      if (auth.unavailable) setStatus(AUTH_CHECK_FAILED_MESSAGE);
      session.unavailable = !!auth.unavailable;
      return { signedIn: false, tools: null, selected: null, unavailable: !!auth.unavailable };
    }
    setBadge("로그인됨");
    hideAuthPanel();
    syncCountrySelect();
    // syncCountrySelect sets the value without dispatching, so the pills follow it here.
    applyTheme(selectedCountry(), theme.style);
    await loadTierSelection(auth.memberGrade);
    buildToolPanels();
    markRequiredFields();
    const tool = toolFromUrl() || rememberedTool();
    applySelection(TOOLS.indexOf(tool) >= 0 ? tool : null, false);
    return {
      signedIn: true,
      tools: { speech: speechModule, sns: snsModule, meeting: meetingModule },
      selected: session.selected,
    };
  }

  window.PadiemCouncilApps = {
    init,
    state: () => ({
      signedIn: session.signedIn,
      built: session.built,
      bound: session.bound,
      selected: session.selected,
      pending: session.pending,
      unavailable: session.unavailable,
      lost: session.lost,
      otherAccount: session.otherAccount,
    }),
    select: (tool, moveFocus) => applySelection(tool, moveFocus),
    theme: () => ({ country: theme.country, style: theme.style, open: theme.open,
                    countries: DESIGN_COUNTRIES.slice(), styles: DESIGN_STYLES.slice() }),
    setTheme: (country, style) => applyTheme(country, style),
    workspace: () => (session.selected ? "workspace" : "home"),
    tier: () => ({ current: currentTier(), choices: tierChoices(), loaded: tierState.loaded }),
    openLogin: (tool) => openLoginHere(tool),
    sessionLost: () => markSessionLost(),
    speech: speechModule,
    sns: snsModule,
    meeting: meetingModule,
    // Test seam: lets a harness call each dynamic loader and inspect the
    // versioned src actually attached to the injected node.
    _loaders: {
      document: loadDocumentExport,
      photo: loadPhotoResize,
      pc: loadPcExchange,
      project: loadProjectUpload,
    },
    _versionedAsset: versionedAsset,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => { init(); }, { once: true });
  } else {
    init();
  }
})();
