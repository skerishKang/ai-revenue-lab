/* #10261 관리자 모델 순서: 등급별 순서·잠시 끄기·사진용 순서·되돌리기. */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const GRADES = Object.freeze([
    { id: "free", label: "Free" }, { id: "plus", label: "Plus" },
    { id: "pro", label: "Pro" }, { id: "max", label: "Max" },
    { id: "admin", label: "관리자" },
  ]);
  const GRADE_LABEL = new Map(GRADES.map((g) => [g.id, g.label]));
  const ORDER_API = "/api/admin/model-admin/model-order";
  const REVERT_API = "/api/admin/model-admin/model-order/revert";
  const REGISTRY_API = "/api/admin/model-admin/registry";
  const LEGACY_API = "/api/admin/models/routes";
  const LEGACY_PREVIEW_API = "/api/admin/models/route-preview";
  const LEGACY_APPLY_API = "/api/admin/models/route-apply";
  const ERROR_TEXT = Object.freeze({
    model_order_version_conflict: "그사이 순서가 바뀌었습니다. 새로 불러온 뒤 다시 바꿔 주세요",
    model_order_unreadable: "저장된 순서 파일을 읽지 못했습니다. 복구 저장으로 새로 저장할 수 있습니다.",
    model_order_write_failed: "순서를 저장하지 못했습니다. 잠시 후 다시 시도해 주세요.",
    model_order_invalid_shape: "순서 형식을 확인해 주세요.",
    model_order_invalid_grade: "알 수 없는 등급이 있습니다.",
    model_order_duplicate_model: "같은 모델이 두 번 들어 있습니다.",
    model_order_unknown_model: "등록되지 않은 모델은 넣을 수 없습니다.",
    model_order_disabled_not_in_order: "순서에 있는 모델만 잠시 끌 수 있습니다.",
    model_order_empty_grade: "켜진 모델이 하나 이상 있어야 저장할 수 있습니다.",
    model_order_image_capability: "사진을 읽지 못하는 모델은 사진용 순서에 넣을 수 없습니다.",
    model_order_history_missing: "되돌릴 이전 순서를 찾지 못했습니다.",
    model_order_history_unusable: "그 이전 순서는 지금 등록된 모델로 되돌릴 수 없습니다.",
    model_order_body_invalid: "요청 내용을 확인해 주세요.",
    model_order_body_too_large: "순서 내용이 너무 큽니다.",
    b14_model_ops_unreachable: "모델 서버에 닿지 못했습니다. 잠시 후 다시 시도해 주세요.",
    b14_model_ops_unconfigured: "모델 서버 연결이 구성되지 않았습니다.",
    b14_model_ops_proof_unconfigured: "서버 간 인증이 구성되지 않았습니다.",
    b14_model_ops_refused: "모델 서버가 요청을 거부했습니다.",
    b14_model_ops_invalid_response: "모델 서버 응답을 확인할 수 없습니다.",
    b14_model_ops_unavailable: "모델 서버 작업을 완료하지 못했습니다.",
    view_only_admin_forbidden: "보기 전용 계정은 저장할 수 없습니다.",
    global_model_admin_forbidden: "총관리자만 사용할 수 있습니다.",
    authentication_required: "로그인이 필요합니다. 다시 로그인해 주세요.",
    central_admin_not_configured: "관리자 권한이 구성되지 않았습니다.",
    central_admin_authority_unavailable: "관리자 권한을 확인하지 못했습니다.",
    network_error: "서버에 닿지 못했습니다. 인터넷 연결을 확인한 뒤 다시 시도해 주세요.",
    invalid_response: "모델 서버 응답을 확인하지 못했습니다. 잠시 후 새로고침해 주세요.",
    legacy_reset_failed: "옛 설정을 해제하지 못했습니다.",
  });
  const state = {
    seq: 0, loading: false, loaded: false, loadFailed: false, busy: false,
    version: 0, status: "", reason: null, skipped: [], history: [],
    defaults: {}, stored: {}, initial: {}, working: {},
    models: [], modelMap: new Map(), legacyRows: [], legacyError: null,
    notice: null, conflict: false, pending: null,
  };

  function node(tag, text, className) {
    const el = document.createElement(tag);
    if (text !== undefined && text !== null) el.textContent = String(text);
    if (className) el.className = className;
    return el;
  }

  function button(text, className, attrs = {}) {
    const el = node("button", text, className || "btn");
    el.type = "button";
    for (const [name, value] of Object.entries(attrs)) {
      if (value === undefined || value === null || value === false) continue;
      if (name === "disabled") { el.disabled = true; continue; }
      if (name === "pressed") { el.setAttribute("aria-pressed", value ? "true" : "false"); continue; }
      el.dataset[name] = String(value);
    }
    if (attrs.write !== false) el.setAttribute("data-admin-write", "1");
    return el;
  }

  function isLocked() {
    if (document.documentElement.dataset.adminViewOnly === "1") return true;
    return Boolean(window.PadiemAdminViewOnly && window.PadiemAdminViewOnly.locked && window.PadiemAdminViewOnly.locked());
  }

  function errorText(err) {
    const code = err && typeof err.code === "string" ? err.code : "";
    if (ERROR_TEXT[code]) return ERROR_TEXT[code];
    if (err && err.status === 409) return ERROR_TEXT.model_order_version_conflict;
    return "요청을 마치지 못했습니다. 잠시 후 다시 시도해 주세요.";
  }

  async function api(path, options = {}) {
    let response;
    try {
      response = await fetch(path, {
        credentials: "same-origin", cache: "no-store",
        headers: { Accept: "application/json", ...(options.headers || {}) }, ...options,
      });
    } catch (_) {
      throw { code: "network_error", status: 0 };
    }
    let data = null;
    try { data = await response.json(); } catch (_) {}
    if (!response.ok || !data || data.ok !== true) {
      const code = data && data.error && typeof data.error.code === "string"
        ? data.error.code : "http_" + response.status;
      throw { code, status: response.status };
    }
    return data;
  }

  function modelInfo(id) {
    return state.modelMap.get(id) || { id, display: id, provider: "", capabilities: [] };
  }

  function modelLabel(id) {
    const m = modelInfo(id);
    return m.provider ? `${m.display} (${m.provider}) · ${id}` : `${m.display} · ${id}`;
  }

  function cloneGrade(value) {
    const src = value && typeof value === "object" ? value : {};
    return {
      order: Array.isArray(src.order) ? src.order.slice() : [],
      disabled: new Set(Array.isArray(src.disabled) ? src.disabled : []),
      image_order: Array.isArray(src.image_order) ? src.image_order.slice() : [],
    };
  }

  function plainGrade(value) {
    return {
      order: value.order.slice(),
      disabled: value.order.filter((id) => value.disabled.has(id)),
      image_order: value.image_order.slice(),
    };
  }

  function initialFor(grade) {
    if (state.stored && state.stored[grade]) return cloneGrade(state.stored[grade]);
    const def = state.defaults && state.defaults[grade];
    if (def) return cloneGrade({ order: def.order, disabled: [], image_order: def.image_order });
    return cloneGrade(null);
  }

  function applyOrderData(data) {
    state.loaded = true;
    state.loadFailed = false;
    state.version = Number.isSafeInteger(data.version) ? data.version : 0;
    state.status = typeof data.status === "string" ? data.status : "registry";
    state.reason = typeof data.reason === "string" ? data.reason : null;
    state.skipped = Array.isArray(data.skipped) ? data.skipped : [];
    state.history = Array.isArray(data.history) ? data.history : [];
    state.defaults = data.defaults && typeof data.defaults === "object" ? data.defaults : {};
    state.stored = data.stored && typeof data.stored === "object" ? data.stored : {};
    state.initial = {};
    state.working = {};
    for (const grade of GRADES) {
      state.initial[grade.id] = initialFor(grade.id);
      state.working[grade.id] = cloneGrade(state.initial[grade.id]);
    }
  }

  function kstText(iso) {
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return String(iso || "");
    const kst = new Date(date.getTime() + 9 * 60 * 60 * 1000);
    const pad = (n) => String(n).padStart(2, "0");
    return `${kst.getUTCFullYear()}-${pad(kst.getUTCMonth() + 1)}-${pad(kst.getUTCDate())} ` +
      `${pad(kst.getUTCHours())}:${pad(kst.getUTCMinutes())} KST`;
  }

  function gradeProblem(grade) {
    const w = state.working[grade];
    if (!w) return "";
    const enabled = w.order.filter((id) => !w.disabled.has(id));
    if (enabled.length < 1) return "켜진 모델이 하나 이상 있어야 저장할 수 있습니다.";
    return "";
  }

  function allProblems() {
    return GRADES.filter((g) => gradeProblem(g.id)).map((g) => g.id);
  }

  function dirtyGrades() {
    const dirty = [];
    if (!state.loaded) return dirty;
    for (const grade of GRADES) {
      const id = grade.id;
      if (!state.working[id] || !state.initial[id]) continue;
      const w = plainGrade(state.working[id]);
      const init = state.initial[id];
      const before = { order: init.order, disabled: init.order.filter((m) => init.disabled.has(m)), image_order: init.image_order };
      if (JSON.stringify(w) !== JSON.stringify(before)) dirty.push(id);
    }
    return dirty;
  }

  function updateSaveState() {
    const btn = $("modelOrderSaveBtn");
    if (!btn) return;
    if (!state.loaded) { btn.disabled = true; return; }
    const dirty = dirtyGrades();
    const blocked = allProblems().length > 0;
    btn.disabled = state.loading || state.loadFailed || state.busy || isLocked() || blocked ||
      (dirty.length === 0 && state.status !== "unreadable");
  }

  function legacyFor(grade) {
    const tier = grade.toUpperCase();
    return state.legacyRows.filter((row) =>
      row && row.tier === tier && ["chat", "claw", "b66"].includes(row.product));
  }

  function addSelect(grade, role, values, label) {
    const wrap = node("label", label);
    const select = document.createElement("select");
    select.dataset.grade = grade;
    select.dataset.role = role;
    select.dataset.adminWrite = "1";
    select.setAttribute("aria-label", `${GRADE_LABEL.get(grade)} ${label}`);
    if (!values.length) {
      const empty = node("option", "추가할 등록 모델 없음");
      empty.value = "";
      select.append(empty);
      select.disabled = true;
    } else {
      const empty = node("option", "모델 선택");
      empty.value = "";
      select.append(empty);
      for (const row of values) {
        const option = node("option", row.optionText);
        option.value = row.id;
        select.append(option);
      }
    }
    wrap.append(select);
    return wrap;
  }

  function itemControls(grade, modelId, opts) {
    const info = modelInfo(modelId);
    const name = info.display || modelId;
    const wrap = node("div", null, "model-order-controls");
    const prefix = opts.image ? "image-" : "";
    const suffix = opts.image ? " 사진용 순서" : "";
    const pos = opts.index;
    const size = opts.size;
    const up = button("↑ 위로", "btn", {
      action: prefix + "up", grade, modelId: opts.image ? null : modelId,
      imageModelId: opts.image ? modelId : null,
    });
    up.setAttribute("aria-label", `${name}${suffix} 위로 옮기기`);
    up.disabled = pos === 0 || opts.locked;
    const down = button("↓ 아래로", "btn", {
      action: prefix + "down", grade, modelId: opts.image ? null : modelId,
      imageModelId: opts.image ? modelId : null,
    });
    down.setAttribute("aria-label", `${name}${suffix} 아래로 옮기기`);
    down.disabled = pos === size - 1 || opts.locked;
    wrap.append(up, down);
    if (!opts.image) {
      const off = opts.disabled;
      const toggle = button(off ? "켜기" : "잠시 끄기", "btn", { action: "toggle", grade, modelId });
      toggle.setAttribute("aria-label", `${name} ${off ? "켜기" : "잠시 끄기"}`);
      toggle.setAttribute("aria-pressed", off ? "true" : "false");
      if (opts.locked) toggle.disabled = true;
      const remove = button("빼기", "btn", { action: "remove", grade, modelId });
      remove.setAttribute("aria-label", `${name} 빼기`);
      if (opts.locked) remove.disabled = true;
      wrap.append(toggle, remove);
    } else {
      const remove = button("빼기", "btn", { action: "image-remove", grade, modelId: null, imageModelId: modelId });
      remove.setAttribute("aria-label", `${name} 사진용 순서 빼기`);
      if (opts.locked) remove.disabled = true;
      wrap.append(remove);
    }
    return wrap;
  }

  function renderGradeName(target, modelId) {
    const info = modelInfo(modelId);
    const wrap = node("div", null, "model-order-name");
    wrap.append(node("strong", info.display || modelId));
    if (info.provider) wrap.append(node("small", info.provider));
    wrap.append(node("code", modelId, "model-order-id"));
    target.append(wrap);
  }

  function renderBanners() {
    const root = $("modelOrderNotice");
    root.replaceChildren();
    root.hidden = true;
    const blocks = [];
    const add = (text, kind, extra) => {
      const el = node("div", null, "model-order-banner" + (kind ? " " + kind : ""));
      el.append(node("strong", text));
      if (extra) el.append(extra);
      blocks.push(el);
      return el;
    };
    if (state.loadFailed) {
      add("모델 순서를 불러오지 못했습니다.", "is-error", node("span", errorText(state.lastError)));
    } else if (state.loaded) {
      if (state.status === "registry") {
        add("기본 순서를 쓰고 있습니다", "is-good",
          node("span", "저장된 순서가 없어 등록부의 기본 순서를 보여 주고 있습니다."));
      } else if (state.status === "unreadable") {
        const extra = node("span", "파일을 읽지 못했습니다. 기본 순서로 보여 주고 있으며, 복구 저장은 한 번 더 확인합니다." +
          (state.reason ? " (참고 코드: " + state.reason + ")" : ""));
        const banner = add("저장된 순서 파일이 깨져 있습니다", "is-error", extra);
        const actions = node("div", null, "model-order-banner-actions");
        const recover = button("기본 순서로 복구 저장", "btn primary", { action: "recover-default" });
        recover.disabled = isLocked() || state.busy;
        actions.append(recover);
        banner.append(actions);
      }
      if (state.skipped.length) {
        const lines = state.skipped.map((item) => {
          const grade = GRADE_LABEL.get(item.grade) || item.grade;
          return item.model_id ? `${grade}: ${item.model_id} (${item.reason})` : `${grade}: ${item.reason}`;
        }).join(" · ");
        add("퇴역해 건너뛴 모델이 있습니다", "is-warn",
          node("span", "그 모델만 빼고 보여 줍니다. " + lines));
      }
      if (state.legacyError) {
        add("옛 실행 경로 설정 여부를 확인하지 못했습니다", "is-warn",
          node("span", "잠시 후 새로고침해 주세요."));
      }
      if (state.conflict) {
        const banner = add(ERROR_TEXT.model_order_version_conflict, "is-error",
          node("span", "바꾸던 내용은 그대로 남아 있습니다. 새로 불러온 뒤 다시 바꿔 주세요."));
        const actions = node("div", null, "model-order-banner-actions");
        const reload = button("새로 불러오기", "btn", { action: "reload" });
        reload.setAttribute("data-view-only-keep", "1");
        actions.append(reload);
        banner.append(actions);
      }
      if (state.notice) {
        add(state.notice.text, state.notice.kind === "error" ? "is-error" : "is-good");
      }
    }
    if (!blocks.length) return;
    root.hidden = false;
    for (const block of blocks) root.append(block);
  }

  function renderGrades() {
    const root = $("modelOrderGrades");
    root.replaceChildren();
    if (state.loadFailed) {
      root.append(node("p", "모델 순서를 불러오지 못했습니다. 새로고침을 눌러 다시 시도해 주세요.", "placeholder"));
      return;
    }
    if (state.loading && !state.loaded) {
      root.append(node("p", "모델 순서를 확인하고 있습니다.", "placeholder"));
      return;
    }
    const locked = isLocked();
    for (const grade of GRADES) {
      const id = grade.id;
      const w = state.working[id];
      const card = node("article", null, "model-order-grade");
      card.dataset.grade = id;
      const head = node("div", null, "model-order-grade-head");
      const title = node("h3", grade.label);
      title.tabIndex = -1;
      head.append(title, node("span", null, "켜진 모델 " + w.order.filter((m) => !w.disabled.has(m)).length + "개"));
      card.append(head);
      const problem = gradeProblem(id);
      if (problem) card.append(node("p", problem, "model-order-problem"));
      const legacy = legacyFor(id);
      if (legacy.length) {
        const box = node("div", null, "model-order-legacy");
        box.append(node("strong", "옛 설정이 우선하고 있습니다"));
        box.append(node("span", legacy.map((row) =>
          `${row.product} · ${row.tier} · ${modelLabel(row.primary_model_id || "")}` +
          (row.fallback_model_id ? ` → ${modelLabel(row.fallback_model_id)}` : "") +
          (row.enabled === false ? " (사용 안 함)" : "")).join(" / ")));
        const clear = button("옛 설정 해제", "btn", { action: "legacy-clear", grade: id });
        clear.disabled = locked || state.busy;
        box.append(clear);
        card.append(box);
      }
      const list = node("ol", null, "model-order-list");
      const order = w.order;
      if (!order.length) list.append(node("li", "순서가 비어 있습니다. 아래에서 등록된 모델을 추가해 주세요.", "placeholder"));
      order.forEach((modelId, index) => {
        const off = w.disabled.has(modelId);
        const item = node("li", null, "model-order-item" + (off ? " is-off" : ""));
        const nameRow = node("div", null, "model-order-name");
        renderGradeName(nameRow, modelId);
        if (off) nameRow.append(node("span", "잠시 꺼짐", "model-order-off"));
        item.append(nameRow);
        item.append(itemControls(id, modelId, {
          image: false, index, size: order.length, disabled: off, locked,
        }));
        list.append(item);
      });
      card.append(list);
      const addModels = state.models.filter((row) => !order.includes(row.id)).map((row) => ({
        id: row.id,
        optionText: `${row.display}${row.provider ? " · " + row.provider : ""} (${row.id})${row.enabled === false ? " · 사용 안 함" : ""}`,
      }));
      const addWrap = node("div", null, "model-order-add");
      addWrap.append(addSelect(id, "add-select", addModels, "등록된 모델 추가"));
      const addBtn = button("추가", "btn", { action: "add", grade: id });
      addBtn.setAttribute("aria-label", `${grade.label}에 선택한 모델 추가`);
      addBtn.disabled = locked || !addModels.length;
      addWrap.append(addBtn);
      card.append(addWrap);
      const images = node("details", null, "model-order-images");
      images.append(node("summary", "사진용 순서 (" + w.image_order.length + "개)"));
      const imageList = node("ol", null, "model-order-image-list");
      if (!w.image_order.length) imageList.append(node("li", "사진용 순서가 없습니다.", "placeholder"));
      w.image_order.forEach((modelId, index) => {
        const item = node("li", null, "model-order-item");
        const nameRow = node("div", null, "model-order-name");
        renderGradeName(nameRow, modelId);
        item.append(nameRow);
        item.append(itemControls(id, modelId, {
          image: true, index, size: w.image_order.length, locked,
        }));
        imageList.append(item);
      });
      images.append(imageList);
      const imageCandidates = state.models.filter((row) =>
        Array.isArray(row.capabilities) && row.capabilities.includes("image") && !w.image_order.includes(row.id))
        .map((row) => ({
          id: row.id,
          optionText: `${row.display}${row.provider ? " · " + row.provider : ""} (${row.id})${row.enabled === false ? " · 사용 안 함" : ""}`,
        }));
      const imageAddWrap = node("div", null, "model-order-add");
      imageAddWrap.append(addSelect(id, "image-add-select", imageCandidates, "사진을 읽는 모델 추가"));
      const imageAddBtn = button("추가", "btn", { action: "image-add", grade: id });
      imageAddBtn.setAttribute("aria-label", `${grade.label} 사진용 순서에 선택한 모델 추가`);
      imageAddBtn.disabled = locked || !imageCandidates.length;
      imageAddWrap.append(imageAddBtn);
      images.append(imageAddWrap);
      card.append(images);
      const applyAll = button("모든 등급에 똑같이 적용", "btn", { action: "apply-all", grade: id });
      applyAll.setAttribute("aria-label", `${grade.label} 순서를 모든 등급에 똑같이 적용`);
      applyAll.disabled = locked || state.busy;
      card.append(applyAll);
      root.append(card);
    }
  }

  function summaryList(gradeState) {
    const order = Array.isArray(gradeState.order) ? gradeState.order : [];
    const disabled = new Set(Array.isArray(gradeState.disabled) ? gradeState.disabled : []);
    const list = document.createElement("ol");
    for (const id of order) {
      const li = node("li", modelLabel(id));
      if (disabled.has(id)) {
        li.className = "off";
        li.textContent += " (잠시 꺼짐)";
      }
      list.append(li);
    }
    if (!order.length) list.append(node("li", "모델 없음"));
    return list;
  }

  function diffColumn(title, gradeState) {
    const col = node("div", null, "model-order-diff-col");
    col.append(node("h5", title));
    col.append(summaryList(gradeState));
    const images = Array.isArray(gradeState.image_order) ? gradeState.image_order : [];
    col.append(node("p", "사진: " + (images.length ? images.map(modelLabel).join(" → ") : "없음"),
      "model-order-image-line"));
    return col;
  }

  function renderConfirm() {
    const root = $("modelOrderConfirm");
    const pending = state.pending;
    if (!pending) {
      root.hidden = true;
      root.replaceChildren();
      return;
    }
    root.hidden = false;
    root.replaceChildren();
    const isRevert = pending.kind === "revert";
    const title = isRevert ? "이 순서로 되돌릴까요?" :
      pending.kind === "apply-all" ? "모든 등급에 똑같이 적용할까요?" : "순서를 저장할까요?";
    root.append(node("h3", title));
    const note = isRevert ? "되돌리면 다음 질문부터 바로 적용됩니다." : "다음 질문부터 바로 적용됩니다.";
    root.append(node("p", note));
    if (pending.recover) {
      root.append(node("p", "깨진 순서 파일은 옆에 이름을 바꿔 남기고 새로 저장합니다. 저장할 때 한 번 더 확인합니다."));
    }
    if (isRevert && dirtyGrades().length) {
      root.append(node("p", "저장하지 않은 바꾼 내용은 되돌리기로 사라집니다."));
    }
    const diff = node("div", null, "model-order-diff");
    const grades = pending.kind === "revert" ? GRADES.map((g) => g.id) : Object.keys(pending.grades);
    for (const gradeId of grades) {
      const before = pending.before[gradeId] || { order: [], disabled: [], image_order: [] };
      const after = pending.after[gradeId] || pending.grades[gradeId] || { order: [], disabled: [], image_order: [] };
      const block = node("div", null, "model-order-diff-grade");
      block.append(node("h4", GRADE_LABEL.get(gradeId) || gradeId));
      const cols = node("div", null, "model-order-diff-cols");
      cols.append(diffColumn("전", before), diffColumn("후", after));
      block.append(cols);
      diff.append(block);
    }
    root.append(diff);
    const actions = node("div", null, "model-order-confirm-actions");
    const cancel = button("취소", "btn", { action: "confirm-cancel", write: false });
    cancel.setAttribute("data-view-only-keep", "1");
    cancel.disabled = state.busy;
    const apply = button(isRevert ? "되돌리기 실행" : "저장 실행", "btn primary", { action: "confirm-apply" });
    apply.id = "modelOrderConfirmApply";
    apply.disabled = state.busy || isLocked();
    actions.append(apply, cancel);
    root.append(actions);
  }

  function renderHistory() {
    const root = $("modelOrderHistoryBody");
    root.replaceChildren();
    if (!state.history.length) {
      root.append(node("p", "이전 순서가 없습니다.", "placeholder"));
      return;
    }
    const list = node("ul", null, "model-order-history-list");
    for (const entry of state.history) {
      const item = node("li", null, "model-order-history-item");
      const head = node("div");
      head.append(node("span", kstText(entry.at), "model-order-history-time"), " ",
        node("small", "버전 " + entry.version));
      item.append(head);
      const grades = entry.grades && typeof entry.grades === "object" ? entry.grades : {};
      const parts = [];
      for (const grade of GRADES) {
        const value = grades[grade.id];
        if (!value || !Array.isArray(value.order) || !value.order.length) continue;
        const off = new Set(Array.isArray(value.disabled) ? value.disabled : []);
        parts.push(grade.label + ": " + value.order.map((id) =>
          (modelInfo(id).display || id) + (off.has(id) ? "(꺼짐)" : "")).join(" → "));
      }
      item.append(node("p", parts.length ? parts.join(" · ") : "저장된 등급 없음", "model-order-history-summary"));
      const revert = button("이 순서로 되돌리기", "btn", { action: "revert", historyVersion: entry.version });
      revert.setAttribute("aria-label", kstText(entry.at) + " 순서로 되돌리기");
      revert.disabled = state.busy || isLocked();
      item.append(revert);
      list.append(item);
    }
    root.append(list);
  }

  function renderStatus() {
    const status = $("modelOrderStatus");
    if (state.loading) status.textContent = "확인 중";
    else if (state.loadFailed) status.textContent = "불러오지 못함";
    else if (state.status === "registry") status.textContent = "기본 순서를 쓰고 있습니다";
    else if (state.status === "ok") status.textContent = "저장된 순서 · 버전 " + state.version;
    else if (state.status === "unreadable") status.textContent = "저장 파일을 읽지 못했습니다";
    else status.textContent = "확인 중";
    const mode = $("modeBadge");
    if (mode && state.loaded && !state.loadFailed) {
      mode.textContent = isLocked() ? "보기 전용" : (state.status === "unreadable" ? "복구 저장 필요" : "모델 순서 저장 가능");
    }
    updateSaveState();
  }

  function render() {
    renderStatus();
    renderBanners();
    renderGrades();
    renderConfirm();
    renderHistory();
  }

  function focusAfter(grade, action, modelId, image) {
    const card = document.querySelector(`.model-order-grade[data-grade="${grade}"]`);
    if (!card) return;
    const buttons = [...card.querySelectorAll("button[data-action]")];
    const matches = (b) => b.dataset.action === action && (image
      ? b.dataset.imageModelId === modelId : b.dataset.modelId === modelId);
    let target = buttons.find(matches);
    if (target && !target.disabled) { target.focus(); return; }
    const sameItem = buttons.filter((b) => image
      ? b.dataset.imageModelId === modelId : b.dataset.modelId === modelId);
    target = sameItem.find((b) => !b.disabled) || buttons.find((b) => !b.disabled);
    if (target) { target.focus(); return; }
    const title = card.querySelector("h3");
    if (title) title.focus();
  }

  function moveItem(list, index, delta) {
    const next = index + delta;
    if (index < 0 || next < 0 || next >= list.length) return false;
    const [item] = list.splice(index, 1);
    list.splice(next, 0, item);
    return true;
  }

  async function runAction(action, data) {
    if (isLocked() || state.busy) return;
    if (action === "confirm-apply") { await submitPending(); return; }
    if (action === "confirm-cancel") { state.pending = null; renderConfirm(); return; }
    if (action === "reload") { state.conflict = false; state.notice = null; await loadOrder(); return; }
    if (action === "recover-default") {
      const grades = {};
      for (const grade of GRADES) {
        const def = state.defaults[grade.id] || { order: [], image_order: [] };
        grades[grade.id] = { order: (def.order || []).slice(), disabled: [], image_order: (def.image_order || []).slice() };
      }
      openConfirm("save", grades, { recover: true });
      return;
    }
    if (action === "revert") {
      const version = Number(data.historyVersion);
      const entry = state.history.find((row) => row.version === version);
      if (!entry) return;
      const targetGrades = {};
      for (const g of GRADES) {
        const raw = entry.grades && entry.grades[g.id];
        if (raw && Array.isArray(raw.order) && raw.order.length) {
          targetGrades[g.id] = {
            order: raw.order.slice(),
            disabled: Array.isArray(raw.disabled) ? raw.disabled.slice() : [],
            image_order: Array.isArray(raw.image_order) ? raw.image_order.slice() : [],
          };
        } else {
          const def = state.defaults[g.id] || { order: [], image_order: [] };
          targetGrades[g.id] = { order: (def.order || []).slice(), disabled: [], image_order: (def.image_order || []).slice() };
        }
      }
      const before = {};
      for (const g of GRADES) before[g.id] = plainGrade(state.working[g.id]);
      openConfirm("revert", targetGrades, { before, after: targetGrades, historyVersion: version });
      return;
    }
    const grade = data.grade;
    if (!GRADES.some((g) => g.id === grade)) return;
    if (action === "legacy-clear") { await clearLegacy(grade); return; }
    if (action === "apply-all") {
      const source = plainGrade(state.working[grade]);
      const grades = {};
      const before = {};
      for (const g of GRADES) {
        grades[g.id] = { order: source.order.slice(), disabled: source.disabled.slice(), image_order: source.image_order.slice() };
        before[g.id] = plainGrade(state.working[g.id]);
      }
      openConfirm("apply-all", grades, { before, after: grades });
      return;
    }
    const w = state.working[grade];
    if (action === "add") {
      const select = document.querySelector(`select[data-role="add-select"][data-grade="${grade}"]`);
      const modelId = select ? select.value : "";
      if (!modelId) { state.notice = { kind: "error", text: "추가할 모델을 선택해 주세요." }; render(); return; }
      if (!w.order.includes(modelId)) w.order.push(modelId);
      w.disabled.delete(modelId);
      state.notice = null;
      render();
      focusAfter(grade, "toggle", modelId, false);
      return;
    }
    if (action === "image-add") {
      const select = document.querySelector(`select[data-role="image-add-select"][data-grade="${grade}"]`);
      const modelId = select ? select.value : "";
      if (!modelId) { state.notice = { kind: "error", text: "사진용 순서에 넣을 모델을 선택해 주세요." }; render(); return; }
      if (!w.image_order.includes(modelId)) w.image_order.push(modelId);
      state.notice = null;
      render();
      focusAfter(grade, "image-remove", modelId, true);
      return;
    }
    if (action === "up" || action === "down" || action === "toggle" || action === "remove" ||
        action === "image-up" || action === "image-down" || action === "image-remove") {
      const isImage = action.startsWith("image-");
      const modelId = isImage ? data.imageModelId : data.modelId;
      const list = isImage ? w.image_order : w.order;
      const index = list.indexOf(modelId);
      if (index < 0) return;
      if (action === "up" || action === "image-up") moveItem(list, index, -1);
      else if (action === "down" || action === "image-down") moveItem(list, index, 1);
      else if (action === "toggle") {
        if (w.disabled.has(modelId)) w.disabled.delete(modelId);
        else w.disabled.add(modelId);
      } else {
        list.splice(index, 1);
        if (!isImage) w.disabled.delete(modelId);
      }
      state.notice = null;
      render();
      if (action === "remove") {
        const card = document.querySelector(`.model-order-grade[data-grade="${grade}"]`);
        const next = card && card.querySelector("button[data-action='toggle']:not([disabled])");
        const title = card && card.querySelector("h3");
        if (next) next.focus(); else if (title) title.focus();
      } else if (action === "image-remove") {
        const card = document.querySelector(`.model-order-grade[data-grade="${grade}"]`);
        const next = card && card.querySelector("button[data-action='image-remove']:not([disabled])");
        const title = card && card.querySelector("h3");
        if (next) next.focus(); else if (title) title.focus();
      } else {
        focusAfter(grade, action, modelId, isImage);
      }
    }
  }

  function openConfirm(kind, grades, options = {}) {
    const before = options.before || {};
    if (!options.before) {
      for (const gradeId of Object.keys(grades)) before[gradeId] = plainGrade(state.initial[gradeId]);
    }
    state.pending = {
      kind, grades, before, after: options.after || grades,
      recover: Boolean(options.recover), historyVersion: options.historyVersion || null,
    };
    state.notice = null;
    renderConfirm();
    const root = $("modelOrderConfirm");
    root.scrollIntoView({ block: "nearest" });
    const apply = $("modelOrderConfirmApply");
    if (apply && !apply.disabled) apply.focus();
  }

  function openSaveConfirm() {
    if (isLocked() || state.busy || state.loadFailed) return;
    if (allProblems().length) {
      state.notice = { kind: "error", text: ERROR_TEXT.model_order_empty_grade };
      render(); return;
    }
    let dirty = dirtyGrades();
    if (!dirty.length) {
      if (state.status === "unreadable") {
        const recover = {};
        for (const grade of GRADES) {
          const def = state.defaults[grade.id] || { order: [], image_order: [] };
          recover[grade.id] = { order: (def.order || []).slice(), disabled: [], image_order: (def.image_order || []).slice() };
        }
        openConfirm("save", recover, { recover: true });
      } else {
        state.notice = { kind: "error", text: "바꾼 내용이 없습니다." };
        render();
      }
      return;
    }
    const grades = {};
    for (const id of dirty) grades[id] = plainGrade(state.working[id]);
    openConfirm("save", grades, { recover: state.status === "unreadable" });
  }

  async function submitPending() {
    const pending = state.pending;
    if (!pending || state.busy || isLocked()) return;
    if (pending.recover) {
      if (!window.confirm("깨진 순서 파일을 옆에 이름을 바꿔 남기고 새로 저장할까요?")) return;
    }
    state.busy = true;
    state.conflict = false;
    render();
    try {
      if (pending.kind === "revert") {
        await api(REVERT_API, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ expected_version: state.version, history_version: pending.historyVersion }),
        });
        state.pending = null;
        state.busy = false;
        await loadOrder();
        state.notice = { kind: "good", text: "이전 순서로 되돌렸습니다. 다음 질문부터 바로 적용됩니다." };
        render();
        return;
      }
      const body = { expected_version: state.version, grades: pending.grades };
      if (pending.recover) body.recover = true;
      await api(ORDER_API, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      state.pending = null;
      state.busy = false;
      await loadOrder();
      state.notice = { kind: "good", text: "저장했습니다. 다음 질문부터 바로 적용됩니다." };
      render();
    } catch (err) {
      state.busy = false;
      state.pending = null;
      if (err && (err.code === "model_order_version_conflict" || err.status === 409)) {
        state.conflict = true;
        state.notice = null;
        render();
        return;
      }
      state.notice = { kind: "error", text: errorText(err) };
      render();
    }
  }

  async function clearLegacy(grade) {
    const rows = legacyFor(grade);
    if (!rows.length || state.busy) return;
    if (!window.confirm("이 등급의 옛 실행 경로 설정을 해제할까요? 모델 순서 설정이 바로 적용됩니다.")) return;
    state.busy = true;
    render();
    try {
      for (const row of rows) {
        const preview = await api(LEGACY_PREVIEW_API, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ product: row.product, tier: row.tier, action: "reset" }),
        });
        if (preview.applied !== false || preview.persisted !== false ||
            typeof preview.confirmation_receipt !== "string") throw { code: "legacy_reset_failed" };
        const applied = await api(LEGACY_APPLY_API, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ confirmation_receipt: preview.confirmation_receipt }),
        });
        if (applied.persisted !== true) throw { code: "legacy_reset_failed" };
      }
      state.busy = false;
      state.notice = { kind: "good", text: "옛 실행 경로 설정을 해제했습니다." };
      await loadOrder({ keepNotice: true });
    } catch (err) {
      state.busy = false;
      state.notice = { kind: "error", text: errorText(err) };
      render();
    }
  }

  function registryModels(data) {
    const rows = Array.isArray(data.models) ? data.models : [];
    return rows.filter((row) => row && typeof row.id === "string").map((row) => ({
      id: row.id,
      display: typeof row.display_name === "string" && row.display_name.trim() ? row.display_name : row.id,
      provider: typeof row.provider_name === "string" ? row.provider_name : "",
      capabilities: Array.isArray(row.capabilities) ? row.capabilities : [],
      enabled: row.enabled !== false,
    }));
  }

  async function loadOrder(options = {}) {
    const seq = ++state.seq;
    state.loading = true;
    state.loadFailed = false;
    state.lastError = null;
    if (!options.keepNotice) state.notice = null;
    if (!options.keepConflict) state.conflict = false;
    render();
    try {
      const order = await api(ORDER_API);
      if (seq !== state.seq) return;
      if (!Number.isSafeInteger(order.version) || typeof order.status !== "string" ||
          !order.defaults || typeof order.defaults !== "object" ||
          !order.stored || typeof order.stored !== "object" ||
          !Array.isArray(order.history)) {
        throw { code: "invalid_response", status: 502 };
      }
      const registryPromise = api(REGISTRY_API).catch(() => null);
      const legacyPromise = api(LEGACY_API).catch((err) => ({ error: err }));
      const [registry, legacy] = await Promise.all([registryPromise, legacyPromise]);
      if (seq !== state.seq) return;
      state.models = registry ? registryModels(registry) : [];
      state.modelMap = new Map(state.models.map((row) => [row.id, row]));
      if (legacy && legacy.error) {
        state.legacyRows = [];
        state.legacyError = legacy.error.code || "legacy_unavailable";
      } else {
        state.legacyRows = Array.isArray(legacy && legacy.routes) ? legacy.routes : [];
        state.legacyError = null;
      }
      applyOrderData(order);
      state.loading = false;
      render();
    } catch (err) {
      if (seq !== state.seq) return;
      state.loading = false;
      state.loaded = false;
      state.loadFailed = true;
      state.lastError = err;
      render();
    }
  }

  function wire() {
    const panel = $("modelOrderPanel");
    if (!panel) return;
    panel.addEventListener("click", (event) => {
      const target = event.target.closest("button[data-action]");
      if (!target || target.disabled) return;
      void runAction(target.dataset.action, target.dataset);
    });
    $("modelOrderSaveBtn").addEventListener("click", openSaveConfirm);
    $("modelOrderReloadBtn").addEventListener("click", () => {
      if (state.busy) return;
      void loadOrder();
    });
    document.addEventListener("padiem:b14-catalog-change", () => { void loadOrder(); });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => { wire(); void loadOrder(); });
  } else {
    wire();
    void loadOrder();
  }
  window.PadiemModelOrder = Object.freeze({ reload: () => loadOrder() });
})();
