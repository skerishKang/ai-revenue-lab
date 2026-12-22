/* #10261 관리자 모델 순서: 등급별 순서·잠시 끄기·사진용 순서·되돌리기. */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const T = window.PadiemModelOrderText;
  const { GRADES, GRADE_LABEL } = T;
  const ORDER_API = "/api/admin/model-admin/model-order";
  const REVERT_API = "/api/admin/model-admin/model-order/revert";
  const REGISTRY_API = "/api/admin/model-admin/registry";
  const LEGACY_API = "/api/admin/models/routes";
  const LEGACY_PREVIEW_API = "/api/admin/models/route-preview";
  const LEGACY_APPLY_API = "/api/admin/models/route-apply";
  const state = {
    seq: 0, loading: false, loaded: false, loadFailed: false, busy: false,
    version: 0, status: "", reason: null, skipped: [], history: [],
    defaults: {}, stored: {}, initial: {}, working: {},
    models: [], modelMap: new Map(), registryError: null,
    legacyRows: [], legacyError: null, notice: null, conflict: false, pending: null,
    lastError: null, actionsHome: null, actionsNext: null,
  };
  let beforeUnloadBound = false;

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
      if (name === "ariaLabel") { el.setAttribute("aria-label", String(value)); continue; }
      if (name === "write") continue;
      el.dataset[name] = String(value);
    }
    if (attrs.write !== false) el.setAttribute("data-admin-write", "1");
    return el;
  }

  function isLocked() {
    if (document.documentElement.dataset.adminViewOnly === "1") return true;
    return Boolean(window.PadiemAdminViewOnly && window.PadiemAdminViewOnly.locked &&
      window.PadiemAdminViewOnly.locked());
  }

  function errorText(err) {
    return T.modelErrorText(err);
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
    return state.modelMap.get(id) || {
      id, display: id, provider: "", capabilities: [], enabled: true, keyMissing: false,
    };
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

  function normalizeGrade(value) {
    const src = value && typeof value === "object" ? value : {};
    const order = Array.isArray(src.order) ? src.order.slice() : [];
    const off = src.disabled instanceof Set ? src.disabled
      : new Set(Array.isArray(src.disabled) ? src.disabled : []);
    return {
      order,
      disabled: order.filter((id) => off.has(id)),
      image_order: Array.isArray(src.image_order) ? src.image_order.slice() : [],
    };
  }

  function sameGrade(a, b) {
    return JSON.stringify(normalizeGrade(a)) === JSON.stringify(normalizeGrade(b));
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

  function gradeProblem(grade) {
    const w = state.working[grade];
    if (!w) return "";
    const enabled = w.order.filter((id) => !w.disabled.has(id));
    if (!enabled.length) return "켜진 모델이 하나 이상 있어야 저장할 수 있습니다.";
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
      if (!sameGrade(state.working[id], state.initial[id])) dirty.push(id);
    }
    return dirty;
  }

  function hasDraft() {
    return state.loaded && !state.loadFailed && Boolean(dirtyGrades().length);
  }

  function saveBlockedReason() {
    if (state.loading) return "확인 중";
    if (state.loadFailed) return "불러오지 못했습니다";
    if (isLocked()) return "보기 전용 계정은 저장할 수 없습니다";
    if (allProblems().length) return "켜진 모델이 없는 등급이 있습니다";
    if (!dirtyGrades().length) {
      return state.status === "unreadable" ? "복구 저장이 필요합니다" : "바꾼 내용이 없습니다";
    }
    return "";
  }

  function updateSaveState() {
    const btn = $("modelOrderSaveBtn");
    const reason = $("modelOrderSaveReason");
    if (!btn) return;
    if (!state.loaded) {
      btn.disabled = true;
      if (reason) reason.textContent = state.loadFailed ? "불러오지 못했습니다" : "확인 중";
      return;
    }
    const blocked = Boolean(allProblems().length);
    const noSaveWork = !dirtyGrades().length && state.status !== "unreadable";
    btn.disabled = state.loading || state.loadFailed || state.busy || isLocked() ||
      blocked || noSaveWork;
    if (reason) reason.textContent = saveBlockedReason();
  }

  function beforeUnloadHandler(event) {
    event.preventDefault();
    event.returnValue = "";
    return "";
  }

  function updateDraftGuard() {
    const draft = hasDraft();
    if (draft && !beforeUnloadBound) {
      window.addEventListener("beforeunload", beforeUnloadHandler);
      beforeUnloadBound = true;
    } else if (!draft && beforeUnloadBound) {
      window.removeEventListener("beforeunload", beforeUnloadHandler);
      beforeUnloadBound = false;
    }
  }

  function updateStickyActions() {
    const actions = $("modelOrderActions");
    const panel = $("modelOrderPanel");
    if (!actions || !panel) return;
    const narrow = window.matchMedia("(max-width: 640px)").matches;
    const sticky = narrow && hasDraft() && !state.pending;
    actions.classList.toggle("is-draft", sticky);
    panel.classList.toggle("has-draft", sticky);
    if (sticky) {
      if (actions.parentElement !== document.body) {
        state.actionsHome = actions.parentElement;
        state.actionsNext = actions.nextSibling;
        document.body.append(actions);
      }
    } else if (state.actionsHome && actions.parentElement === document.body) {
      state.actionsHome.insertBefore(actions, state.actionsNext || null);
      state.actionsHome = null;
      state.actionsNext = null;
    }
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
    let selectable = false;
    if (!values.length) {
      const empty = node("option", "추가할 등록 모델 없음");
      empty.value = "";
      select.append(empty);
      select.disabled = true;
    } else {
      const placeholder = node("option", "모델 선택");
      placeholder.value = "";
      select.append(placeholder);
      for (const row of values) {
        const option = node("option", row.optionText);
        option.value = row.id;
        if (row.disabled) option.disabled = true;
        else selectable = true;
        select.append(option);
      }
    }
    wrap.append(select);
    return { wrap, selectable };
  }

  function itemControls(grade, modelId, opts) {
    const name = modelInfo(modelId).display || modelId;
    const wrap = node("div", null, "model-order-controls");
    const prefix = opts.image ? "image-" : "";
    const suffix = opts.image ? " 사진용 순서" : "";
    const idAttrs = opts.image ? { imageModelId: modelId } : { modelId };
    const up = button("↑ 위로", "btn", {
      action: prefix + "up", grade, ...idAttrs, ariaLabel: `${name}${suffix} 위로 옮기기`,
    });
    up.disabled = opts.index === 0 || opts.locked;
    const down = button("↓ 아래로", "btn", {
      action: prefix + "down", grade, ...idAttrs, ariaLabel: `${name}${suffix} 아래로 옮기기`,
    });
    down.disabled = opts.index === opts.size - 1 || opts.locked;
    wrap.append(up, down);
    if (!opts.image) {
      const toggle = button(opts.disabled ? "켜기" : "잠시 끄기", "btn", {
        action: "toggle", grade, modelId,
        ariaLabel: `${name} ${opts.disabled ? "켜기" : "잠시 끄기"}`,
      });
      toggle.setAttribute("aria-pressed", opts.disabled ? "true" : "false");
      toggle.disabled = opts.locked;
      const remove = button("빼기", "btn", {
        action: "remove", grade, modelId, ariaLabel: `${name} 빼기`,
      });
      remove.disabled = opts.locked;
      wrap.append(toggle, remove);
    } else {
      const remove = button("빼기", "btn", {
        action: "image-remove", grade, imageModelId: modelId,
        ariaLabel: `${name} 사진용 순서 빼기`,
      });
      remove.disabled = opts.locked;
      wrap.append(remove);
    }
    return wrap;
  }

  function renderName(target, modelId) {
    const info = modelInfo(modelId);
    const wrap = node("div", null, "model-order-name");
    wrap.append(node("strong", info.display || modelId));
    if (info.provider) wrap.append(node("small", info.provider));
    wrap.append(node("code", modelId, "model-order-id"));
    if (info.enabled === false) wrap.append(node("span", "사용 안 함", "model-order-badge is-off"));
    if (info.enabled !== false && info.keyMissing) {
      wrap.append(node("span", "키 없음", "model-order-badge is-warn"));
    }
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
      if (state.registryError) {
        const banner = add("모델 목록을 불러오지 못했습니다", "is-error",
          node("span", "모델 이름과 추가할 모델을 알 수 없습니다."));
        const actions = node("div", null, "model-order-banner-actions");
        const retry = button("모델 목록 다시 불러오기", "btn", { action: "reload-models" });
        retry.setAttribute("data-view-only-keep", "1");
        retry.disabled = state.busy;
        actions.append(retry);
        banner.append(actions);
      }
      if (state.status === "registry") {
        add("기본 순서를 쓰고 있습니다", "is-good",
          node("span", "저장된 순서가 없어 등록부의 기본 순서를 보여 주고 있습니다."));
      } else if (state.status === "unreadable") {
        const banner = add("저장된 순서 파일이 깨져 있습니다", "is-error",
          node("span", "파일을 읽지 못해 기본 순서로 보여 주고 있습니다. (" +
            T.reasonText(state.reason) + ") 복구 저장은 한 번 더 확인합니다."));
        const actions = node("div", null, "model-order-banner-actions");
        const recover = button("기본 순서로 복구 저장", "btn primary", { action: "recover-default" });
        recover.disabled = isLocked() || state.busy;
        actions.append(recover);
        banner.append(actions);
      }
      if (state.skipped.length) {
        const lines = state.skipped.map((item) => {
          const grade = GRADE_LABEL.get(item.grade) || item.grade;
          const reason = T.skipReasonText(item.reason);
          return item.model_id ? `${grade}: ${item.model_id} (${reason})` : `${grade}: ${reason}`;
        }).join(" · ");
        add("건너뛴 모델이 있습니다", "is-warn",
          node("span", "그 모델만 빼고 보여 줍니다. " + lines));
      }
      if (state.legacyError) {
        add("옛 실행 경로 설정 여부를 확인하지 못했습니다", "is-warn",
          node("span", "잠시 후 새로고침해 주세요."));
      }
      if (state.conflict) {
        const banner = add(ERROR_CONFLICT, "is-error",
          node("span", "바꾸던 내용은 그대로 남아 있습니다. 새로 불러온 뒤 다시 바꿔 주세요."));
        const actions = node("div", null, "model-order-banner-actions");
        const reload = button("새로 불러오기", "btn", { action: "reload" });
        reload.setAttribute("data-view-only-keep", "1");
        actions.append(reload);
        banner.append(actions);
      }
      if (state.notice) {
        const kind = state.notice.kind === "good" ? "is-good"
          : state.notice.kind === "warn" ? "is-warn" : "is-error";
        add(state.notice.text, kind);
      }
    }
    if (!blocks.length) return;
    root.hidden = false;
    for (const block of blocks) root.append(block);
  }

  const ERROR_CONFLICT = "그사이 순서가 바뀌었습니다. 새로 불러온 뒤 다시 바꿔 주세요";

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
    if (!state.loaded) return;
    const locked = isLocked();
    const modelsReady = !state.registryError;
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
      let rank = 0;
      if (!w.order.length) {
        list.append(node("li", "순서가 비어 있습니다. 아래에서 등록된 모델을 추가해 주세요.", "placeholder"));
      }
      w.order.forEach((modelId, index) => {
        const off = w.disabled.has(modelId);
        let rankText;
        if (off) rankText = "꺼짐";
        else { rank += 1; rankText = `${rank}순위`; }
        const item = node("li", null, "model-order-item" + (off ? " is-off" : ""));
        item.append(node("span", rankText, "model-order-rank" + (off ? " is-off" : "")));
        renderName(item, modelId);
        item.append(itemControls(id, modelId, {
          image: false, index, size: w.order.length, disabled: off, locked,
        }));
        list.append(item);
      });
      card.append(list);
      const addModels = state.models.filter((row) => !w.order.includes(row.id)).map((row) => ({
        id: row.id,
        disabled: !row.enabled,
        optionText: `${row.display}${row.provider ? " · " + row.provider : ""} (${row.id})` +
          (!row.enabled ? " — 등록부에서 사용 안 함" : (row.keyMissing ? " — 키 없음" : "")),
      }));
      const addField = addSelect(id, "add-select", addModels,
        modelsReady ? "등록된 모델 추가" : "모델 목록을 불러오지 못했습니다");
      const addWrap = node("div", null, "model-order-add");
      addWrap.append(addField.wrap);
      const addBtn = button("추가", "btn", {
        action: "add", grade: id, ariaLabel: `${grade.label}에 선택한 모델 추가`,
      });
      addBtn.disabled = locked || !modelsReady || !addField.selectable;
      addWrap.append(addBtn);
      card.append(addWrap);
      const images = node("details", null, "model-order-images");
      images.append(node("summary", "사진용 순서 (" + w.image_order.length + "개)"));
      const imageList = node("ol", null, "model-order-image-list");
      if (!w.image_order.length) imageList.append(node("li", "사진용 순서가 없습니다.", "placeholder"));
      w.image_order.forEach((modelId, index) => {
        const item = node("li", null, "model-order-item");
        item.append(node("span", `${index + 1}순위`, "model-order-rank"));
        renderName(item, modelId);
        item.append(itemControls(id, modelId, {
          image: true, index, size: w.image_order.length, locked,
        }));
        imageList.append(item);
      });
      images.append(imageList);
      const imageModels = state.models.filter((row) =>
        Array.isArray(row.capabilities) && row.capabilities.includes("image") &&
        !w.image_order.includes(row.id)).map((row) => ({
        id: row.id,
        disabled: !row.enabled,
        optionText: `${row.display}${row.provider ? " · " + row.provider : ""} (${row.id})` +
          (!row.enabled ? " — 등록부에서 사용 안 함" : (row.keyMissing ? " — 키 없음" : "")),
      }));
      const imageField = addSelect(id, "image-add-select", imageModels,
        modelsReady ? "사진을 읽는 모델 추가" : "모델 목록을 불러오지 못했습니다");
      const imageAddWrap = node("div", null, "model-order-add");
      imageAddWrap.append(imageField.wrap);
      const imageAddBtn = button("추가", "btn", {
        action: "image-add", grade: id,
        ariaLabel: `${grade.label} 사진용 순서에 선택한 모델 추가`,
      });
      imageAddBtn.disabled = locked || !modelsReady || !imageField.selectable;
      imageAddWrap.append(imageAddBtn);
      images.append(imageAddWrap);
      card.append(images);
      const applyAll = button("모든 등급에 똑같이 적용", "btn", {
        action: "apply-all", grade: id,
        ariaLabel: `${grade.label} 순서를 모든 등급에 똑같이 적용`,
      });
      applyAll.disabled = locked || state.busy;
      card.append(applyAll);
      root.append(card);
    }
  }

  const P = window.PadiemModelOrderPanels;
  function renderConfirm() {
    P.renderConfirm($("modelOrderConfirm"), state.pending, {
      modelLabel, hasDraft, isLocked,
      busy: () => state.busy,
      normalizeGrade, sameGrade,
    });
  }

  function renderHistory() {
    P.renderHistory($("modelOrderHistoryBody"), {
      history: state.history, busy: state.busy, locked: isLocked(),
    }, modelLabel);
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
      mode.textContent = isLocked() ? "보기 전용" :
        (state.status === "unreadable" ? "복구 저장 필요" : "모델 순서 저장 가능");
    }
    updateSaveState();
  }

  function render() {
    updateDraftGuard();
    renderStatus();
    renderBanners();
    renderGrades();
    renderConfirm();
    renderHistory();
    updateStickyActions();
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
    if (action === "confirm-cancel") { state.pending = null; render(); return; }
    if (action === "reload") {
      if (hasDraft() && !window.confirm("저장하지 않은 바꾼 내용이 있습니다. 버리고 새로 불러올까요?")) return;
      state.conflict = false;
      state.notice = null;
      await loadOrder();
      return;
    }
    if (action === "reload-models") { await reloadModelsOnly(); return; }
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
      for (const g of GRADES) before[g.id] = plainGrade(state.initial[g.id]);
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
        before[g.id] = plainGrade(state.initial[g.id]);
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
    if (["up", "down", "toggle", "remove", "image-up", "image-down", "image-remove"].includes(action)) {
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
      if (action === "remove" || action === "image-remove") {
        const card = document.querySelector(`.model-order-grade[data-grade="${grade}"]`);
        const selector = action === "remove"
          ? "button[data-action='toggle']:not([disabled])"
          : "button[data-action='image-remove']:not([disabled])";
        const next = card && card.querySelector(selector);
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
    render();
    const root = $("modelOrderConfirm");
    root.scrollIntoView({ block: "nearest" });
    const apply = $("modelOrderConfirmApply");
    if (apply && !apply.disabled) apply.focus();
  }

  function openSaveConfirm() {
    if (isLocked() || state.busy || state.loadFailed) return;
    if (allProblems().length) {
      state.notice = { kind: "error", text: "켜진 모델이 하나 이상 있어야 저장할 수 있습니다." };
      render(); return;
    }
    const dirty = dirtyGrades();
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
        await loadOrder({ keepNotice: true });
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
      await loadOrder({ keepNotice: true });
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
    if (hasDraft()) {
      if (!window.confirm("옛 설정을 해제한 뒤 순서를 새로 불러오면 저장하지 않은 바꾼 내용이 사라집니다. 계속할까요?")) return;
    } else if (!window.confirm("이 등급의 옛 실행 경로 설정을 해제할까요? 모델 순서 설정이 바로 적용됩니다.")) {
      return;
    }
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
      await loadOrder({ keepNotice: true });
      state.notice = { kind: "good", text: "옛 실행 경로 설정을 해제했습니다." };
      render();
    } catch (err) {
      state.busy = false;
      state.notice = { kind: "error", text: errorText(err) };
      render();
    }
  }

  function registryModels(data) {
    const providers = new Map();
    for (const row of (Array.isArray(data.providers) ? data.providers : [])) {
      if (row && typeof row.provider_id === "string") providers.set(row.provider_id, row);
    }
    const slots = new Map();
    for (const row of (Array.isArray(data.slot_usage) ? data.slot_usage : [])) {
      if (row && Number.isSafeInteger(row.slot_number)) slots.set(row.slot_number, row.configured === true);
    }
    const slotNumber = (name) => {
      const match = /^PADIEM_B14_CREDENTIAL_(0[1-9]|[1-9]\d*)$/.exec(typeof name === "string" ? name : "");
      return match ? Number(match[1]) : null;
    };
    const rows = Array.isArray(data.models) ? data.models : [];
    return rows.filter((row) => row && typeof row.id === "string").map((row) => {
      const provider = providers.get(row.provider_id);
      const providerEnabled = !provider || provider.enabled !== false;
      const enabled = row.enabled !== false && providerEnabled;
      let keyMissing = false;
      if (enabled && provider && provider.credential_source === "platform_secret") {
        const number = slotNumber(provider.credential_binding_name);
        if (number !== null && slots.has(number)) keyMissing = slots.get(number) !== true;
      }
      return {
        id: row.id,
        display: typeof row.display_name === "string" && row.display_name.trim() ? row.display_name : row.id,
        provider: typeof row.provider_name === "string" ? row.provider_name : "",
        capabilities: Array.isArray(row.capabilities) ? row.capabilities : [],
        enabled, keyMissing,
      };
    });
  }

  async function reloadModelsOnly() {
    if (state.busy) return;
    try {
      const registry = await api(REGISTRY_API);
      state.registryError = null;
      state.models = registryModels(registry);
      state.modelMap = new Map(state.models.map((row) => [row.id, row]));
      state.notice = { kind: "good", text: "모델 목록을 다시 불러왔습니다." };
    } catch (err) {
      state.registryError = err && err.code ? err.code : "registry_unavailable";
    }
    render();
  }

  async function onCatalogChange() {
    if (!hasDraft()) { await loadOrder(); return; }
    try {
      const order = await api(ORDER_API).catch((err) => ({ error: err }));
      const registry = await api(REGISTRY_API).catch((err) => ({ error: err }));
      if (registry.error) {
        state.registryError = registry.error.code || "registry_unavailable";
      } else {
        state.registryError = null;
        state.models = registryModels(registry);
        state.modelMap = new Map(state.models.map((row) => [row.id, row]));
      }
      const changed = !order.error &&
        (order.version !== state.version || order.status !== state.status);
      state.notice = changed ? {
        kind: "warn",
        text: "모델 목록을 새로 고쳤습니다. 그사이 서버의 순서가 바뀌었습니다. 저장하기 전에 새로 불러와 주세요.",
      } : { kind: "good", text: "모델 목록을 새로 고쳤습니다. 바꾸던 순서는 그대로 두었습니다." };
    } catch (_err) {
      state.registryError = "registry_unavailable";
    }
    render();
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
      const registry = await api(REGISTRY_API).catch((err) => ({ error: err }));
      const legacy = await api(LEGACY_API).catch((err) => ({ error: err }));
      if (seq !== state.seq) return;
      if (registry.error) {
        state.registryError = registry.error.code || "registry_unavailable";
        state.models = [];
        state.modelMap = new Map();
      } else {
        state.registryError = null;
        state.models = registryModels(registry);
        state.modelMap = new Map(state.models.map((row) => [row.id, row]));
      }
      if (legacy.error) {
        state.legacyRows = [];
        state.legacyError = legacy.error.code || "legacy_unavailable";
      } else {
        state.legacyRows = Array.isArray(legacy.routes) ? legacy.routes : [];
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
      if (hasDraft() && !window.confirm("저장하지 않은 바꾼 내용이 있습니다. 버리고 새로 불러올까요?")) return;
      void loadOrder();
    });
    window.addEventListener("padiem:b14-catalog-change", () => { void onCatalogChange(); });
    window.addEventListener("resize", updateStickyActions);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => { wire(); void loadOrder(); });
  } else {
    wire();
    void loadOrder();
  }
  window.PadiemModelOrder = Object.freeze({ reload: () => loadOrder() });
})();