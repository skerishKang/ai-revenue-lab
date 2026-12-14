/* B14 provider and model registration, key-slot writes, and administrator audit. */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const API = "/api/admin/model-admin";
  const POLICY_BLOCKS = [
    "#modeBadge",
    ".content > .route-panel",
    ".content > .work-grid",
    ".content > .route-editor",
    ".content > .position-panel",
    ".content > details.advanced:not(#extAuditBox)",
  ];
  const PROVIDER_MESSAGES = {
    authentication_required: "로그인이 필요합니다. 총관리자 계정으로 다시 로그인해 주세요.",
    global_model_admin_forbidden: "대표(owner) 계정만 사용할 수 있습니다.",
    view_only_admin_forbidden: "보기 전용 계정은 저장할 수 없습니다.",
    central_admin_not_configured: "관리자 권한 확인이 구성되지 않았습니다.",
    central_admin_authority_unavailable: "관리자 권한을 확인하지 못했습니다. 잠시 뒤 다시 시도해 주세요.",
    b14_model_ops_unconfigured: "B14 연결이 구성되지 않아 저장할 수 없습니다.",
    b14_model_ops_proof_unconfigured: "서버 간 증명 비밀값이 구성되지 않았습니다.",
    b14_model_ops_unreachable: "B14에 연결하지 못했습니다.",
    b14_model_ops_refused: "B14가 요청을 거부했습니다. 증명 설정을 확인해 주세요.",
    b14_model_ops_invalid_response: "B14 응답을 확인할 수 없습니다.",
    b14_model_ops_unavailable: "B14 작업을 완료하지 못했습니다.",
    reauth_required: "최근 5분 안에 로그인한 기록이 필요합니다. 아래에서 다시 로그인해 주세요.",
    request_body_invalid: "입력 내용을 확인해 주세요.",
    request_body_too_large: "입력 내용이 너무 큽니다.",
    provider_binding_not_a_governed_slot: "키 슬롯을 선택해 주세요.",
    provider_credential_source_invalid: "키 사용 방식을 확인해 주세요.",
    provider_origin_invalid: "기본 주소는 https:// 로 시작해야 합니다.",
    provider_hosts_invalid: "허용 호스트를 쉼표로 구분해 주세요.",
    provider_id_invalid: "프로바이더 ID를 확인해 주세요.",
    provider_name_invalid: "프로바이더 표시 이름을 확인해 주세요.",
    model_context_window_invalid: "공급자가 명시한 토큰 한도를 확인해 주세요.",
    model_display_name_invalid: "모델 표시 이름을 확인해 주세요.",
    model_visibility_invalid: "보일 등급을 하나 이상 선택해 주세요.",
    model_disabled: "꺼진 모델이나 프로바이더는 시험할 수 없습니다.",
    model_already_registered: "등록된 모델은 목록에서 수정해 주세요.",
    origin_rejected: "모델 관리 화면에서 다시 시도해 주세요.",
    provider_invalid: "프로바이더 정보를 확인해 주세요.",
    provider_unknown_field: "허용되지 않은 항목이 있습니다.",
    provider_not_registered: "프로바이더를 먼저 저장해 주세요.",
    credential_slot_full: "이 키 슬롯은 이미 가득 찼습니다.",
    slot_not_governed: "배정표에 없는 슬롯입니다.",
    credential_value_invalid: "키 값 형식을 확인해 주세요. 공백 없는 8~4096자여야 합니다.",
    credential_value_placeholder: "예시 값은 저장할 수 없습니다.",
    credential_write_unconfigured: "이 배포에는 키를 저장할 환경 파일이 없습니다.",
    credential_write_store_managed: "이 배포는 Cloudflare Secrets Store가 키를 관리합니다.",
    credential_write_failed: "키를 저장하지 못했습니다. 서버 로그를 확인해 주세요.",
    model_probe_required: "모델 점검을 먼저 통과해야 등록할 수 있습니다.",
    model_probe_stale: "점검 후 모델 정보가 바뀌었습니다. 다시 점검해 주세요.",
    model_is_retired: "퇴역한 모델 ID는 다시 등록할 수 없습니다.",
    model_not_registered: "등록된 모델이 아닙니다.",
    model_not_retired: "퇴역 상태가 아닙니다.",
    model_id_must_start_with_provider_id: "모델 ID는 '프로바이더/모델명' 형식이어야 합니다.",
    model_id_invalid: "모델 ID를 확인해 주세요.",
    model_source_must_be_https: "가격 근거 URL은 https:// 로 시작해야 합니다.",
    conversation_policy_invalid: "생각 깊이의 기본값과 허용 범위, 입력 길이의 기본값과 최대를 확인해 주세요.",
    model_unexpected_fields: "입력 항목을 확인해 주세요.",
    b14_model_registry_unavailable: "모델 등록 정보를 읽지 못했습니다.",
    b14_model_registry_write_failed: "저장하지 못했습니다. 서버 로그를 확인해 주세요.",
    register_scope_required: "회사 공용인지 내 개인 키인지 먼저 골라 주세요.",
    provider_format_unsupported: "지금은 /chat/completions 형식만 등록할 수 있습니다.",
    provider_register_unknown_field: "허용되지 않은 항목이 있습니다.",
    provider_enabled_invalid: "사용 여부 값을 확인해 주세요.",
    provider_fallback_invalid: "대체 후보 정보를 확인해 주세요.",
    provider_headers_invalid: "추가 헤더를 확인해 주세요.",
    test_model_invalid: "시험 모델 이름을 확인해 주세요.",
    provider_save_failed: "키는 저장했지만 프로바이더를 저장하지 못했습니다. 다시 등록해 주세요.",
    provider_register_audit_failed: "감사 기록을 남기지 못했습니다. 키와 프로바이더는 저장되었습니다.",
    personal_byok_unavailable: "내 AI 키 저장소를 지금 쓸 수 없습니다.",
    personal_byok_save_failed: "내 AI 키를 저장하지 못했습니다.",
  };
  const ACTION_LABELS = {
    provider_save: "프로바이더 저장",
    model_probe: "시험 호출",
    model_update: "모델 수정",
    model_register: "모델 등록",
    model_retire: "모델 퇴역",
    model_restore: "모델 복구",
    credential_write: "키 저장",
    conversation_policy_update: "대화 옵션 저장",
    provider_register: "프로바이더 한 번에 등록",
  };

  const failureLabels = {
    authentication_failed: "인증 실패", model_not_found: "모델 없음",
    timeout: "시간 초과", address_error: "주소 오류",
  };
  const gradeNames = { free: "Free", plus: "Plus", pro: "Pro", max: "Max", admin: "관리자" };
  const state = {
    active: "policy", registry: null, probe: null, probeRevision: 0,
    editingModel: null, providerId: "", pendingSlotWrite: null,
    pendingRegister: null, extraSlots: new Set(),
  };

  function node(tag, text, className) {
    const el = document.createElement(tag);
    if (text !== undefined && text !== null) el.textContent = String(text);
    if (className) el.className = className;
    return el;
  }

  function cell(content, className) {
    const td = node("td");
    if (className) td.className = className;
    td.append(content);
    return td;
  }

  function show(box, message, variant) {
    if (!box) return;
    box.hidden = !message;
    box.className = "preview" + (variant === "error" ? " error" : "");
    box.replaceChildren();
    if (!message) return;
    const heading = variant === "error" ? "완료하지 못했습니다"
      : variant === "info" ? "진행 중"
      : "완료했습니다";
    box.append(node("strong", heading));
    box.append(node("div", message));
  }

  function messageFor(code) {
    return PROVIDER_MESSAGES[code] || "작업을 완료하지 못했습니다. (code: " + code + ")";
  }

  async function api(path, body) {
    const options = {
      method: body === undefined ? "GET" : "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: { Accept: "application/json" },
    };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    const response = await fetch(API + path, options);
    let data = null;
    try { data = await response.json(); } catch { data = null; }
    if (!response.ok || !data || data.ok !== true) {
      const code = typeof data?.error?.code === "string" ? data.error.code : "http_" + response.status;
      const error = new Error(code);
      error.code = code;
      throw error;
    }
    return data;
  }

  function fail(box, error) {
    const code = String(error?.code || error?.message || "unknown");
    show(box, messageFor(code), "error");
    if (code === "reauth_required") openReauth();
  }

  function failInline(target, error) {
    const code = String(error?.code || error?.message || "unknown");
    target.hidden = false;
    target.className = "ext-status is-bad";
    target.textContent = messageFor(code);
  }

  // --- tabs ------------------------------------------------------------------

  function activate(name) {
    if (state.active !== name) closeReauth();
    state.active = name;
    for (const tab of document.querySelectorAll("[data-ext-tab]")) {
      tab.setAttribute("aria-selected", tab.dataset.extTab === name ? "true" : "false");
    }
    for (const block of document.querySelectorAll(POLICY_BLOCKS)) block.hidden = name !== "policy";
    for (const page of document.querySelectorAll("[data-ext-page]")) page.hidden = true;
    const page = document.querySelector('[data-ext-page="' + name + '"]');
    if (page) page.hidden = false;
    if (name !== "policy") loadRegistry();
    if (name === "providers") loadAudit();
  }

  for (const tab of document.querySelectorAll("[data-ext-tab]")) {
    tab.addEventListener("click", () => activate(tab.dataset.extTab));
  }

  // --- registry --------------------------------------------------------------

  function providerRows() {
    return Array.isArray(state.registry?.providers) ? state.registry.providers : [];
  }

  function slotLabel(binding) {
    const match = /PADIEM_B14_CREDENTIAL_(\d{2,})$/.exec(String(binding || ""));
    return match ? "슬롯 " + match[1] : "—";
  }

  function slotNumbers() {
    const numbers = new Set(
      (Array.isArray(state.registry?.slot_usage) ? state.registry.slot_usage : [])
        .map((slot) => Number(slot.slot_number))
        .filter((number) => Number.isInteger(number) && number > 0)
    );
    for (const number of state.extraSlots) numbers.add(number);
    return [...numbers].sort((a, b) => a - b);
  }

  function slotConfigured(number) {
    return state.registry?.slot_usage?.some((slot) =>
      slot.slot_number === number && slot.configured === true) ?? false;
  }

  function renderSlotSelects() {
    const select = $("providerSlotSelect");
    const previous = select.value;
    select.replaceChildren(new Option("선택하세요", ""), new Option("키 없음", "none"));
    for (const number of slotNumbers()) {
      const value = "PADIEM_B14_CREDENTIAL_" + String(number).padStart(2, "0");
      const status = slotConfigured(number) ? "설정됨" : "비어 있음";
      const option = node("option", "슬롯 " + String(number).padStart(2, "0") + " · " + status);
      option.value = value;
      select.append(option);
    }
    if (previous) select.value = previous;
  }

  function renderProviderTable() {
    const body = $("providerBody");
    body.replaceChildren();
    const rows = providerRows();
    if (!rows.length) {
      const td = node("td", "등록된 프로바이더가 없습니다.", "placeholder");
      td.colSpan = 5;
      const row = node("tr");
      row.append(td);
      body.append(row);
      return;
    }
    for (const row of rows) {
      const tr = node("tr");
      const name = node("div", null, "slot-name col-name");
      name.append(node("strong", row.display_name || row.provider_id));
      if (row.display_name) name.append(node("small", row.provider_id, "dim"));
      tr.append(cell(name), cell(node("span", row.base_origin, "tail"), "col-opt"));
      tr.append(cell(node("span",
        row.credential_source === "platform_secret" ? slotLabel(row.credential_binding_name) : "키 없음",
        "dim"), "col-opt"));
      tr.append(cell(node("span", row.enabled ? "사용" : "꺼짐", "state " + (row.enabled ? "good" : "idle"))));
      const edit = node("button", "수정", "btn");
      edit.type = "button";
      edit.addEventListener("click", () => fillProviderForm(row));
      const toggle = node("button", row.enabled ? "끄기" : "켜기", "btn");
      toggle.type = "button";
      toggle.addEventListener("click", () => setProviderEnabled(row, row.enabled === false, toggle));
      const action = node("div", null, "ext-inline");
      action.append(edit, toggle);
      tr.append(cell(action));
      body.append(tr);
    }
  }

  function fillProviderForm(row = null) {
    $("providerIdInput").value = row?.provider_id || "";
    $("providerIdInput").readOnly = !!row;
    $("providerNameInput").value = row?.display_name || row?.provider_id || "";
    $("providerOriginInput").value = row?.base_origin || "";
    $("providerSlotSelect").value = row ? row.credential_binding_name || "none" : "";
    $("providerEnabledInput").checked = row?.enabled !== false;
    state.providerId = row?.provider_id || "";
    show($("providerResult"), "");
    $(row ? "providerNameInput" : "providerIdInput").focus();
  }

  function renderSlotWriteTable() {
    const body = $("slotWriteBody");
    body.replaceChildren();
    const grouped = new Map();
    for (const row of providerRows()) {
      if (row.credential_source !== "platform_secret") continue;
      const key = String(row.credential_binding_name || "");
      if (!grouped.has(key)) grouped.set(key, []);
      grouped.get(key).push(row.provider_id);
    }
    for (const number of slotNumbers()) {
      const binding = "PADIEM_B14_CREDENTIAL_" + String(number).padStart(2, "0");
      const tr = node("tr");
      const name = node("td", null, "col-name");
      const strong = node("strong", "슬롯 " + String(number).padStart(2, "0"), "slot-name");
      strong.append(node("small", binding));
      name.append(strong);
      tr.append(name, cell(node("span", slotConfigured(number) ? "설정됨" : "비어 있음")));

      const ids = grouped.get(binding) || [];
      const providers = node("div", null, "provider-list");
      if (ids.length) {
        for (const id of ids) providers.append(node("span", id, "provider-tag"));
      } else {
        providers.append(node("span", "비어 있음", "dim"));
      }
      tr.append(cell(providers, "col-opt"));

      const input = document.createElement("input");
      input.type = "password";
      input.autocomplete = "new-password";
      input.spellcheck = false;
      input.placeholder = "새 키 값";
      input.dataset.slotNumber = String(number);
      input.setAttribute("aria-label", "슬롯 " + number + " 새 키 값");
      input.dataset.adminWrite = "1";
      const wrap = node("div", null, "ext-inline");
      wrap.append(input);
      tr.append(cell(wrap));

      const save = node("button", "저장", "btn");
      save.type = "button";
      save.dataset.slotSave = String(number);
      save.addEventListener("click", () => writeSlot(number, input));
      const action = node("div", null, "ext-inline");
      action.append(save);
      tr.append(cell(action));
      body.append(tr);
    }
  }

  function renderModelTables() {
    const body = $("modelAdminBody");
    const retiredBody = $("retiredBody");
    body.replaceChildren();
    retiredBody.replaceChildren();
    const models = Array.isArray(state.registry?.models) ? state.registry.models : [];
    if (!models.length) {
      const tr = node("tr");
      const td = node("td", "등록된 모델이 없습니다.", "placeholder");
      td.colSpan = 5;
      tr.append(td);
      body.append(tr);
    }
    for (const model of models) {
      const tr = node("tr");
      const name = node("td", null, "col-name");
      name.append(node("strong", model.display_name || model.id, "slot-name"));
      name.append(node("small", model.id, "dim"));
      tr.append(name);
      tr.append(cell(node("span", model.provider_id, "provider-tag"), "col-opt"));
      const tiers = model.visible_tiers?.map((tier) => gradeNames[tier]).join(" · ") || "기존 등급 설정";
      tr.append(cell(node("span", tiers + (model.default_candidate ? " · 기본 후보" : "")), "col-opt"));
      const provider = providerRows().find((row) => row.provider_id === model.provider_id);
      const live = model.enabled && provider?.enabled;
      tr.append(cell(node("span", live ? "사용" : "꺼짐", "state " + (live ? "good" : "idle"))));
      const edit = node("button", "수정", "btn");
      edit.type = "button";
      edit.addEventListener("click", () => fillModelForm(model));
      const test = node("button", "시험 호출", "btn");
      test.type = "button";
      test.disabled = !live;
      test.addEventListener("click", () => testRegisteredModel(model.id, test));
      const toggle = node("button", model.enabled ? "끄기" : "켜기", "btn");
      toggle.type = "button";
      toggle.addEventListener("click", () => setModelEnabled(model.id, !model.enabled, toggle));
      const retire = node("button", "퇴역", "btn");
      retire.type = "button";
      retire.addEventListener("click", () => retireModel(model.id, model.display_name || model.id));
      const action = node("div", null, "ext-inline");
      action.append(edit, test, toggle, retire);
      tr.append(cell(action));
      body.append(tr);
    }

    const retired = Array.isArray(state.registry?.retired_models) ? state.registry.retired_models : [];
    if (!retired.length) {
      const tr = node("tr");
      const td = node("td", "퇴역한 모델이 없습니다.", "placeholder");
      td.colSpan = 2;
      tr.append(td);
      retiredBody.append(tr);
      return;
    }
    for (const modelId of retired) {
      const tr = node("tr");
      tr.append(cell(node("span", modelId, "tail"), "col-name"));
      const restore = node("button", "복구", "btn");
      restore.type = "button";
      restore.addEventListener("click", () => retireModel(modelId, modelId, false));
      const action = node("div", null, "ext-inline");
      action.append(restore);
      tr.append(cell(action));
      retiredBody.append(tr);
    }
  }

  function renderModelProviderSelect() {
    const select = $("modelProviderSelect");
    const previous = select.value;
    select.replaceChildren();
    const rows = providerRows();
    if (!rows.length) {
      const option = node("option", "프로바이더를 먼저 저장하세요");
      option.value = "";
      select.append(option);
      return;
    }
    for (const row of rows) {
      const suffix = row.enabled ? "" : " (꺼짐)";
      const option = node("option", (row.display_name || row.provider_id) + suffix);
      option.value = row.provider_id;
      select.append(option);
    }
    if (previous && rows.some((row) => row.provider_id === previous)) select.value = previous;
  }

  function ensureSlotAdder() {
    if ($("newSlotNumber")) return;
    const input = document.createElement("input");
    input.id = "newSlotNumber";
    input.type = "text";
    input.placeholder = "새 슬롯 번호";
    input.setAttribute("aria-label", "새 슬롯 번호");
    input.dataset.adminWrite = "1";
    const button = node("button", "슬롯 추가", "btn");
    button.type = "button";
    button.addEventListener("click", () => {
      const raw = input.value.trim();
      // tier-limit-keep: 1 strict slot number format
      if (!/^[1-9]\d*$/.test(raw)) {
        input.setCustomValidity("양의 정수로 슬롯 번호를 입력해 주세요.");
        input.reportValidity();
        input.setCustomValidity("");
        return;
      }
      state.extraSlots.add(Number(raw));
      input.value = "";
      renderSlotSelects();
      renderSlotWriteTable();
    });
    const wrap = node("div", null, "ext-inline");
    wrap.append(input, button);
    const section = $("extPageSlots");
    const note = section ? section.querySelector(".route-note") : null;
    if (note) note.after(wrap);
    else if (section) section.append(wrap);
  }

  function renderRegistry(data) {
    state.registry = data;
    window.PadiemB14ConversationAdmin?.render(data);
    $("providerStatus").textContent = providerRows().length + "개 프로바이더";
    const slots = Array.isArray(data.slot_usage) ? data.slot_usage : [];
    const configured = slots.filter((slot) => slot.configured === true).length;
    $("slotsStatus").textContent = configured + "개 설정됨";
    $("modelsStatus").textContent = (data.models?.length || 0) + "개 등록 · " +
      (data.retired_models?.length || 0) + "개 퇴역";
    ensureSlotAdder();
    renderSlotSelects();
    renderProviderTable();
    renderSlotWriteTable();
    renderModelTables();
    renderModelProviderSelect();
  }

  let loading = null;
  function loadRegistry() {
    if (loading) return loading;
    loading = (async () => {
      try {
        renderRegistry(await api("/registry"));
        $("providerStatus").classList.remove("is-bad");
      } catch (error) {
        const text = messageFor(error.code);
        $("providerStatus").textContent = "확인 불가";
        $("providerStatus").classList.add("is-bad");
        $("slotsStatus").textContent = "확인 불가";
        $("modelsStatus").textContent = "확인 불가";
        show($("providerResult"), text, "error");
        if (error.code === "authentication_required" ||
            error.code === "b14_model_ops_unconfigured") {
          const notice = $("accessNotice");
          if (notice) {
            notice.hidden = false;
            notice.textContent = text;
          }
        }
      } finally {
        loading = null;
      }
    })();
    return loading;
  }

  // --- providers -------------------------------------------------------------

  async function catalogChanged() {
    if (loading) await loading;
    await loadRegistry();
    window.dispatchEvent(new Event("padiem:b14-catalog-change"));
  }

  window.PadiemB14ConversationAdminTransport = Object.freeze({
    async save(change) {
      await api("/model-apply", { conversation_policy: change });
      await catalogChanged();
    },
    message: (error) => messageFor(error?.code || "unknown"),
  });

  async function setProviderEnabled(row, enabled, button) {
    const box = $("providerResult");
    button.disabled = true;
    try {
      await api("/provider-apply", { provider: {
        provider_id: row.provider_id,
        display_name: row.display_name || row.provider_id,
        base_origin: row.base_origin,
        wire_format: row.wire_format || "chat_completions",
        credential_source: row.credential_source,
        credential_binding_name: row.credential_binding_name || "",
        enabled,
      } });
      show(box, (row.display_name || row.provider_id) + (enabled ? " 켜짐" : " 꺼짐"));
      await catalogChanged();
    } catch (error) {
      fail(box, error);
    } finally {
      button.disabled = false;
    }
  }

  async function saveProvider() {
    const box = $("providerResult");
    const button = $("providerApplyBtn");
    const slot = $("providerSlotSelect").value;
    if (!slot) {
      show(box, messageFor("provider_binding_not_a_governed_slot"), "error");
      return;
    }
    const provider = {
      provider_id: $("providerIdInput").value.trim(),
      display_name: $("providerNameInput").value.trim(),
      base_origin: $("providerOriginInput").value.trim(),
      wire_format: $("providerFormatSelect").value,
      credential_source: slot === "none" ? "none" : "platform_secret",
      credential_binding_name: slot === "none" ? "" : slot,
      enabled: $("providerEnabledInput").checked,
    };
    button.disabled = true;
    try {
      const data = await api("/provider-apply", { provider });
      state.providerId = data.provider_id;
      $("providerIdInput").readOnly = true;
      show(box, provider.display_name + " 저장됨");
      await catalogChanged();
    } catch (error) {
      fail(box, error);
    } finally {
      button.disabled = false;
    }
  }

  // --- key slots -------------------------------------------------------------

  function writeSlot(number, input) {
    const value = input.value.trim();
    const box = $("slotResult");
    if (!value) {
      show(box, "새 키 값을 입력해 주세요.", "error");
      return;
    }
    input.value = "";
    state.pendingSlotWrite = { number, value };
    sendSlotWrite(box);
  }

  async function sendSlotWrite(box) {
    const pending = state.pendingSlotWrite;
    if (!pending) return;
    try {
      await api("/credential-write", {
        slot_number: pending.number,
        value: pending.value,
      });
      state.pendingSlotWrite = null;
      show(box, "슬롯 " + String(pending.number).padStart(2, "0") + " · 설정됨");
      closeReauth();
      if (loading) await loading;
      await loadRegistry();
    } catch (error) {
      if (error.code === "reauth_required") {
        show(box, messageFor("reauth_required"), "error");
        openReauth();
        return;
      }
      state.pendingSlotWrite = null;
      fail(box, error);
    }
  }

  // --- reauthentication ------------------------------------------------------

  function openReauth() {
    $("reauthPanel").hidden = false;
    $("reauthResult").hidden = true;
    $("reauthIdentifier").focus();
  }

  function closeReauth() {
    $("reauthPanel").hidden = true;
    $("reauthPassword").value = "";
    state.pendingSlotWrite = null;
    state.pendingRegister = null;
  }

  async function submitReauth() {
    const box = $("reauthResult");
    const button = $("reauthSubmitBtn");
    const identifier = $("reauthIdentifier").value.trim();
    const password = $("reauthPassword").value;
    $("reauthPassword").value = "";
    if (!identifier || !password) {
      show(box, "이메일/아이디와 비밀번호를 입력해 주세요.", "error");
      return;
    }
    button.disabled = true;
    try {
      const response = await fetch("./api/auth/password/login", {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ identifier, password }),
      });
      if (!response.ok) {
        const data = await response.json().catch(() => null);
        if (response.status === 409 && data?.error?.code === "email_login_moved" &&
            typeof data.login_url === "string" && data.login_url) {
          show(box, "로그인 방식이 바뀌었어요. 공통 로그인으로 이동합니다", "info");
          window.location.assign(data.login_url);
          return;
        }
        const code = typeof data?.error?.code === "string" ? data.error.code : "http_" + response.status;
        throw new Error(code === "invalid_credentials" ? "invalid_credentials" : code);
      }
      show(box, "다시 로그인했습니다. 저장을 이어서 진행합니다.", "info");
      if (state.pendingSlotWrite) await sendSlotWrite($("slotResult"));
      else if (state.pendingRegister) await sendProviderRegister();
    } catch (error) {
      const code = String(error?.message || "unknown");
      show(box, code === "invalid_credentials"
        ? "이메일/아이디 또는 비밀번호가 맞지 않습니다."
        : "로그인하지 못했습니다. (code: " + code + ")", "error");
    } finally {
      button.disabled = false;
    }
  }

  // --- models ----------------------------------------------------------------

  function tierFields() {
    return Array.from(document.querySelectorAll('input[name="modelVisibleTier"]'));
  }

  function modelPayload() {
    return {
      ...(state.editingModel ? { id: state.editingModel.id } : {}),
      provider_id: $("modelProviderSelect").value,
      upstream_model: $("modelUpstreamInput").value.trim(),
      display_name: $("modelDisplayNameInput").value.trim(),
      visible_tiers: tierFields().filter((field) => field.checked).map((field) => field.value),
      default_candidate: $("modelDefaultInput").checked,
      ...($("modelContextWindow").value ? { context_window: $("modelContextWindow").valueAsNumber } : {}),
      enabled: $("modelEnabledInput").checked,
    };
  }

  function fillModelForm(model = null) {
    state.editingModel = model;
    if (model) $("modelProviderSelect").value = model.provider_id;
    $("modelProviderSelect").disabled = !!model;
    $("modelUpstreamInput").value = model?.upstream_model || "";
    $("modelDisplayNameInput").value = model?.display_name || "";
    $("modelContextWindow").value = model?.context_window || "";
    $("modelEnabledInput").checked = model?.enabled !== false;
    $("modelDefaultInput").checked = model?.default_candidate === true;
    for (const field of tierFields()) field.checked = model?.visible_tiers?.includes(field.value) ?? false;
    show($("modelResult"), "");
    clearProbe();
    $("modelUpstreamInput").focus();
  }

  function clearProbe() {
    state.probe = null;
    state.probeRevision += 1;
    $("modelApplyBtn").textContent = state.editingModel ? "모델 수정 저장" : "모델 등록";
    const sameId = state.editingModel &&
      $("modelUpstreamInput").value.trim() === state.editingModel.upstream_model;
    $("modelApplyBtn").disabled = !sameId;
    $("modelProbeBtn").disabled = !$("modelEnabledInput").checked;
  }

  function outcomeText(probe) {
    const time = probe.latency_ms + " ms";
    return probe.status === "PASS" ? "시험 성공 · " + time :
      "시험 실패 · " + (failureLabels[probe.reason] || "주소 오류") + " · " + time;
  }

  async function probeModel() {
    const box = $("modelResult");
    const button = $("modelProbeBtn");
    const model = modelPayload();
    if (!model.provider_id || !model.upstream_model || !model.display_name || !model.visible_tiers.length) {
      show(box, "프로바이더, 모델 ID, 표시 이름과 보일 등급을 입력해 주세요.", "error");
      return;
    }
    clearProbe();
    const revision = state.probeRevision;
    button.disabled = true;
    show(box, "시험 호출 중", "info");
    try {
      const data = await api("/model-probe", { model });
      if (revision !== state.probeRevision) return;
      const passed = data.probe.status === "PASS";
      if (passed && data.probe_id) {
        state.probe = data.probe_id;
        $("modelApplyBtn").disabled = false;
      }
      show(box, outcomeText(data.probe), passed ? "" : "error");
    } catch (error) {
      if (revision === state.probeRevision) fail(box, error);
    } finally {
      if (revision === state.probeRevision) button.disabled = !$("modelEnabledInput").checked;
    }
  }

  async function applyModel() {
    const box = $("modelResult");
    const button = $("modelApplyBtn");
    const editing = !!state.editingModel;
    const model = modelPayload();
    button.disabled = true;
    try {
      const data = await api("/model-apply", { model, ...(state.probe ? { probe_id: state.probe } : {}) });
      await catalogChanged();
      const saved = state.registry?.models?.find((row) => row.id === data.model.id) || data.model;
      fillModelForm(saved);
      show(box, model.display_name + (editing ? " 수정됨" : " 등록됨"));
    } catch (error) {
      clearProbe();
      fail(box, error);
    }
  }

  async function testRegisteredModel(id, button) {
    const box = $("modelResult");
    button.disabled = true;
    show(box, "시험 호출 중", "info");
    try {
      const data = await api("/model-probe", { model_id: id });
      show(box, outcomeText(data.probe), data.probe.status === "PASS" ? "" : "error");
    } catch (error) {
      fail(box, error);
    } finally {
      button.disabled = false;
    }
  }

  async function setModelEnabled(id, enabled, button) {
    const box = $("modelResult");
    button.disabled = true;
    try {
      await api("/model-apply", { model_id: id, enabled });
      await catalogChanged();
      if (state.editingModel?.id === id) {
        fillModelForm(state.registry?.models?.find((row) => row.id === id));
      }
      show(box, enabled ? "모델 켜짐" : "모델 꺼짐");
    } catch (error) {
      fail(box, error);
    } finally {
      button.disabled = false;
    }
  }

  async function retireModel(modelId, label, retire = true) {
    const verb = retire ? "퇴역" : "복구";
    if (!window.confirm("'" + label + "' 모델을 " + verb + "할까요?\n퇴역은 실행 목록에서 빠지고 복구할 수 있습니다.")) return;
    const box = $("modelResult");
    try {
      const data = await api("/model-retire", { model_id: modelId, retire });
      show(box, modelId + " " + verb + "됨 · 전체 " + data.model_count + "개");
      if (state.editingModel?.id === modelId) fillModelForm();
      await catalogChanged();
    } catch (error) {
      fail(box, error);
    }
  }

  // --- audit -----------------------------------------------------------------

  async function loadAudit() {
    const target = $("extAudit");
    if (!target) return;
    try {
      const data = await api("/audit");
      const entries = Array.isArray(data.entries) ? data.entries : [];
      $("extAuditCount").textContent = entries.length + "건";
      target.replaceChildren();
      if (!entries.length) {
        target.append(node("p", "아직 기록이 없습니다.", "placeholder"));
        return;
      }
      const list = node("div");
      for (const entry of entries) {
        const line = node("div", null, "ext-inline");
        line.append(node("span", ACTION_LABELS[entry.action] || entry.action, "provider-tag"));
        line.append(node("span", entry.model_id || entry.provider_id || entry.slot || "", "dim"));
        if (entry.tier) line.append(node("span", gradeNames[entry.tier], "dim"));
        if (entry.slot && entry.provider_id) line.append(node("span", entry.slot, "dim"));
        if (entry.actor_id) line.append(node("span", entry.actor_id, "dim"));
        if (entry.at) line.append(node("time", entry.at, "dim"));
        const result = { pass: "성공", blocked: "차단", requested: "변경 요청" }[entry.result];
        line.append(node("span", result || "기록", "state " + (entry.result === "blocked" ? "bad" : "good")));
        list.append(line);
      }
      target.append(list);
    } catch (error) {
      target.replaceChildren(node("p", messageFor(error.code), "placeholder"));
    }
  }

  // --- one-step registration (#9346) -------------------------------------------

  function registerSummary(scope, data) {
    if (scope === "personal") {
      return data.registered ? ["내 개인 키 설정됨 · 모델 " + data.models_count + "개 확인", ""]
        : ["내 개인 키를 확인하지 못했습니다.", "error"];
    }
    if (!data.registered) return [outcomeText(data.test), "error"];
    return ["회사 공용 " + slotLabel(data.slot) + " 설정됨 · " + outcomeText(data.test), ""];
  }

  async function sendProviderRegister() {
    const pending = state.pendingRegister;
    if (!pending) return;
    const box = $("registerResult");
    const button = $("registerBtn");
    button.disabled = true;
    show(box, "시험 호출 중", "info");
    try {
      const data = await api("/provider-register", pending);
      state.pendingRegister = null;
      const [text, variant] = registerSummary(pending.scope, data);
      show(box, text, variant);
      closeReauth();
      if (data.registered && pending.scope === "company") {
        state.providerId = data.provider_id;
        await catalogChanged();
      }
    } catch (error) {
      if (error.code === "reauth_required") {
        show(box, messageFor("reauth_required"), "error");
        openReauth();
        return;
      }
      state.pendingRegister = null;
      fail(box, error);
    } finally {
      button.disabled = false;
    }
  }

  function startProviderRegister() {
    const box = $("registerResult");
    const scopeField = $("registerScopeSelect");
    const keyField = $("registerKeyInput");
    const scope = scopeField.value;
    const key = keyField.value.trim();
    if (!scope) {
      show(box, messageFor("register_scope_required"), "error");
      return;
    }
    if (!key) {
      show(box, "키를 입력해 주세요.", "error");
      return;
    }
    // The key leaves the field at once and the scope is asked again next time.
    keyField.value = "";
    scopeField.value = "";
    const testModel = $("registerTestModelInput").value.trim();
    state.pendingRegister = {
      scope,
      provider: {
        provider_id: $("registerProviderIdInput").value.trim(),
        ...($("registerProviderNameInput").value.trim()
          ? { display_name: $("registerProviderNameInput").value.trim() } : {}),
        base_origin: $("registerOriginInput").value.trim(),
        wire_format: $("registerFormatSelect").value,
      },
      api_key: key,
      ...(testModel ? { test_model: testModel } : {}),
    };
    sendProviderRegister();
  }

  // --- wiring ----------------------------------------------------------------

  $("providerApplyBtn").addEventListener("click", saveProvider);
  $("registerBtn").addEventListener("click", startProviderRegister);
  $("providerResetBtn").addEventListener("click", () => fillProviderForm());
  $("providerModelBtn").addEventListener("click", () => {
    activate("models");
    fillModelForm();
    if (state.providerId) $("modelProviderSelect").value = state.providerId;
  });
  $("extAuditBox").addEventListener("toggle", () => { if (!$("extAuditBox").open) return; loadAudit(); });

  $("reauthSubmitBtn").addEventListener("click", submitReauth);
  $("reauthCloseBtn").addEventListener("click", closeReauth);
  $("reauthPassword").addEventListener("keydown", (event) => {
    if (event.key === "Enter") { event.preventDefault(); submitReauth(); }
  });

  $("modelProbeBtn").addEventListener("click", probeModel);
  $("modelApplyBtn").addEventListener("click", applyModel);
  $("modelRegistrationFields").addEventListener("input", clearProbe);
  $("modelResetBtn").addEventListener("click", () => fillModelForm());
  const refresh = $("refreshBtn");
  if (refresh) {
    refresh.addEventListener("click", () => {
      if (state.active !== "policy") loadRegistry();
      if (state.active === "providers") loadAudit();
    });
  }

  renderSlotSelects();
})();