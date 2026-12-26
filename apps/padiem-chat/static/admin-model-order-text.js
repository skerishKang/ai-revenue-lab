/* #10261 모델 순서 화면의 등급·문구·순위 표기 (공용). */
(() => {
  "use strict";
  const GRADES = Object.freeze([
    { id: "free", label: "Free" }, { id: "plus", label: "Plus" },
    { id: "pro", label: "Pro" }, { id: "max", label: "Max" },
    { id: "admin", label: "관리자" },
  ]);
  const GRADE_LABEL = new Map(GRADES.map((g) => [g.id, g.label]));
  const UNKNOWN_REASON = "확인이 필요한 이유";
  const REQUEST_FAILED_TEXT = "요청을 마치지 못했습니다. 잠시 후 다시 시도해 주세요.";
  const ERROR_TEXT = Object.freeze({
    model_order_version_conflict: "그사이 순서가 바뀌었습니다. 새로 불러온 뒤 다시 바꿔 주세요",
    model_order_unreadable: "저장된 순서 파일을 읽지 못했습니다. 복구 저장으로 새로 저장할 수 있습니다.",
    model_order_write_failed: "순서를 저장하지 못했습니다. 잠시 후 다시 시도해 주세요.",
    model_order_invalid_shape: "순서 형식을 확인해 주세요.",
    model_order_invalid_grade: "알 수 없는 등급이 있습니다.",
    model_order_duplicate_model: "같은 모델이 두 번 들어 있습니다.",
    model_order_unknown_model: "등록되지 않은 모델이 있습니다. 새로 고친 뒤 다시 시도해 주세요.",
    model_order_disabled_not_in_order: "순서에 있는 모델만 잠시 끌 수 있습니다.",
    model_order_empty_grade: "켜진 모델이 하나 이상 있어야 저장할 수 있습니다.",
    model_order_image_capability: "사진을 읽지 못하는 모델은 사진용 순서에 넣을 수 없습니다.",
    model_order_model_disabled: "등록부에서 사용 안 함으로 표시된 모델은 순서에 넣을 수 없습니다.",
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
    legacy_reset_failed: "옛 설정을 해제하지 못했습니다.",
    invalid_response: "모델 서버 응답을 확인하지 못했습니다. 잠시 후 새로고침해 주세요.",
  });
  const REASON_TEXT = Object.freeze({
    model_order_unreadable: "저장 파일을 읽지 못했습니다",
    model_order_invalid_shape: "저장 파일 형식이 올바르지 않습니다",
    model_order_unknown_model: "등록되지 않은 모델이 있습니다",
    model_order_duplicate_model: "같은 모델이 두 번 들어 있습니다",
    model_order_disabled_not_in_order: "순서에 없는 모델이 잠시 꺼져 있습니다",
    model_order_empty_grade: "켜진 모델이 없는 등급이 있습니다",
    model_order_image_capability: "사진을 읽지 못하는 모델이 사진용 순서에 있습니다",
  });
  const SKIP_TEXT = Object.freeze({
    model_not_registered: "등록부에서 찾을 수 없음",
    model_disabled: "등록부에서 사용 안 함",
    model_cannot_read_image: "사진을 읽지 못함",
    grade_has_no_registered_candidate: "남은 등록 모델이 없어 기본 순서를 사용",
    grade_has_no_enabled_candidate: "켜진 모델이 없어 기본 순서를 사용",
  });

  function modelErrorText(err) {
    const code = err && typeof err.code === "string" ? err.code : "";
    if (Object.prototype.hasOwnProperty.call(ERROR_TEXT, code)) return ERROR_TEXT[code];
    if (err && err.status === 409) return ERROR_TEXT.model_order_version_conflict;
    return `${REQUEST_FAILED_TEXT} (${UNKNOWN_REASON})`;
  }

  function reasonText(code) {
    return Object.prototype.hasOwnProperty.call(REASON_TEXT, code)
      ? REASON_TEXT[code] : UNKNOWN_REASON;
  }

  function skipReasonText(code) {
    return Object.prototype.hasOwnProperty.call(SKIP_TEXT, code)
      ? SKIP_TEXT[code] : UNKNOWN_REASON;
  }

  function kstText(iso) {
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return String(iso || "");
    const kst = new Date(date.getTime() + 9 * 60 * 60 * 1000);
    const pad = (n) => String(n).padStart(2, "0");
    return `${kst.getUTCFullYear()}-${pad(kst.getUTCMonth() + 1)}-${pad(kst.getUTCDate())} ` +
      `${pad(kst.getUTCHours())}:${pad(kst.getUTCMinutes())} KST`;
  }

  function rankedLabels(value, labelFor) {
    const order = Array.isArray(value && value.order) ? value.order : [];
    const disabled = new Set(Array.isArray(value && value.disabled) ? value.disabled : []);
    const rows = [];
    let rank = 0;
    for (const id of order) {
      const label = labelFor(id);
      if (disabled.has(id)) {
        rows.push({ kind: "off", rank: null, text: `꺼짐 ${label}` });
      } else {
        rank += 1;
        rows.push({ kind: "rank", rank, text: `${rank}순위 ${label}` });
      }
    }
    return rows;
  }

  function rankedImageLabels(imageOrder, labelFor, disabledIds) {
    const rows = [];
    const list = Array.isArray(imageOrder) ? imageOrder : [];
    const disabled = new Set(Array.isArray(disabledIds) ? disabledIds : []);
    let rank = 0;
    for (const id of list) {
      if (disabled.has(id)) {
        rows.push({ kind: "off", rank: null, text: `꺼짐 ${labelFor(id)}` });
      } else {
        rank += 1;
        rows.push({ kind: "rank", rank, text: `${rank}순위 ${labelFor(id)}` });
      }
    }
    return rows;
  }


  function cloneGrade(value) {
    const src = value && typeof value === "object" ? value : {};
    return {
      order: Array.isArray(src.order) ? src.order.slice() : [],
      disabled: new Set(src.disabled instanceof Set ? src.disabled
        : (Array.isArray(src.disabled) ? src.disabled : [])),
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

  window.PadiemModelOrderText = Object.freeze({
    GRADES, GRADE_LABEL, UNKNOWN_REASON, modelErrorText, reasonText,
    skipReasonText, kstText, rankedLabels, rankedImageLabels,
    cloneGrade, plainGrade, normalizeGrade, sameGrade,
  });
})();
