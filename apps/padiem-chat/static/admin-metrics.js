/* #9679 admin metrics board. Numbers only: the API returns daily
   aggregates with no user, session or tenant reference, and this page
   renders nothing else. A day before a counter started shows the
   "기록 없음" wording instead of a zero. */
(() => {
  "use strict";

  const API = "/api/admin/metrics?days=14";
  const $ = (id) => document.getElementById(id);
  const ABSENT = "기록 없음";

  const ERROR_LABELS = {
    error_model_stall: "모델 멈춤",
    error_provider_failure: "공급 실패",
    error_http_4xx: "HTTP 4xx",
    error_http_5xx: "HTTP 5xx",
  };
  const UTIL_COLUMNS = [
    ["util_speech", "음성"],
    ["util_sns", "SNS"],
    ["util_meeting", "회의"],
    ["util_pdfmd", "PDF 변환"],
    ["util_quote", "견적"],
    ["util_excel", "엑셀"],
  ];

  function node(tag, text, className) {
    const el = document.createElement(tag);
    if (text !== undefined && text !== null) el.textContent = String(text);
    if (className) el.className = className;
    return el;
  }

  function notice(message) {
    const box = $("accessNotice");
    box.hidden = !message;
    box.textContent = message || "";
  }

  function format(value) {
    if (value === null || value === undefined) return ABSENT;
    return Number(value).toLocaleString("ko-KR");
  }

  function cell(value, className) {
    return node("td", format(value), className);
  }

  function chip(label, value) {
    const wrap = node("div", null, "ops-metric");
    wrap.append(node("span", label, "ops-metric-label"));
    wrap.append(node("span", format(value), "ops-metric-value"));
    return wrap;
  }

  function utilsCell(features) {
    const parts = [];
    for (const [key, label] of UTIL_COLUMNS) {
      const value = features ? features[key] : null;
      if (value !== null && value !== undefined) {
        parts.push(label + " " + format(value));
      }
    }
    return parts.length ? parts.join(" · ") : ABSENT;
  }

  function errorsCell(errors) {
    const parts = [];
    for (const [code, label] of Object.entries(ERROR_LABELS)) {
      const value = errors ? errors[code] : null;
      if (value !== null && value !== undefined) {
        parts.push(label + " " + format(value));
      }
    }
    return parts.length ? parts.join(" · ") : ABSENT;
  }

  function resetBody(message) {
    const tr = node("tr");
    const td = node("td", message, "placeholder");
    td.colSpan = 14;
    tr.append(td);
    $("metricsBody").replaceChildren(tr);
  }

  function render(payload) {
    $("dayCount").textContent = String(payload.days_count);
    $("modeBadge").textContent = "읽기 전용";
    $("generatedStatus").textContent = "기준일 " + payload.generated_day;
    $("tableStatus").textContent = payload.days_count + "일";

    const summary = payload.summary || {};
    const today = summary.today || {};
    const last7 = summary.last_7d || {};
    const chips = $("metricsSummary");
    chips.replaceChildren(
      chip("오늘 신규 가입", today.signups_new),
      chip("오늘 접속자", today.active_users),
      chip("오늘 AI 성공", today.ai_calls_ok),
      chip("오늘 AI 실패", today.ai_calls_failed),
      chip("7일 신규 가입", last7.signups_new),
      chip("7일 접속자 최대", last7.active_users),
      chip("7일 AI 성공", last7.ai_calls_ok),
      chip("7일 AI 실패", last7.ai_calls_failed),
    );

    const body = $("metricsBody");
    body.replaceChildren();
    for (const row of payload.days) {
      const tr = node("tr");
      tr.dataset.day = row.day;
      // 보이는 날짜는 MM-DD만 둔다(연도는 위 기준일에 있다). 전체 날짜는
      // time의 datetime·title에 남겨 좁은 폭에서도 한 줄로 읽히게 한다.
      const visibleDay = /^\d{4}-/.test(row.day) ? row.day.slice(5) : row.day;
      const time = node("time", visibleDay, "ops-score-trend");
      time.dateTime = row.day;
      time.title = row.day;
      const dayCell = node("td");
      dayCell.append(time);
      tr.append(dayCell);
      tr.append(cell(row.signups_new));
      tr.append(cell(row.active_users));
      tr.append(cell(row.ai_calls_ok));
      tr.append(cell(row.ai_calls_failed));
      tr.append(cell(row.signups_total, "col-opt"));
      const features = row.features || {};
      tr.append(cell(features.web_search_ok, "col-opt"));
      tr.append(cell(features.web_search_failed, "col-opt"));
      tr.append(cell(features.web_search_zero, "col-opt"));
      tr.append(cell(features.auto_continuation, "col-opt"));
      tr.append(cell(features.claw_run, "col-opt"));
      tr.append(cell(features.pc_no_response, "col-opt"));
      tr.append(node("td", utilsCell(features), "col-opt"));
      tr.append(node("td", errorsCell(row.errors), "col-opt"));
      body.append(tr);
    }
  }

  async function load() {
    $("refreshBtn").disabled = true;
    $("modeBadge").textContent = "불러오는 중";
    $("generatedStatus").textContent = "확인 중";
    $("tableStatus").textContent = "확인 중";
    resetBody("지표를 확인하고 있습니다.");
    notice("");
    try {
      const response = await fetch(API, {
        credentials: "same-origin", cache: "no-store",
        headers: {"Accept": "application/json"},
      });
      let data = null;
      try { data = await response.json(); } catch { data = null; }
      if (!response.ok || data?.ok !== true) {
        const code = typeof data?.error?.code === "string" ? data.error.code : "http_" + response.status;
        throw new Error(code);
      }
      if (!Array.isArray(data.days) || !data.summary) {
        throw new Error("admin_metrics_invalid_response");
      }
      render(data);
    } catch (err) {
      $("modeBadge").textContent = "확인 불가";
      $("generatedStatus").textContent = "확인 불가";
      $("tableStatus").textContent = "확인 불가";
      $("metricsSummary").replaceChildren();
      resetBody("지표를 표시할 수 없습니다.");
      notice(messageFor(String(err.message || "unknown")));
    } finally {
      $("refreshBtn").disabled = false;
    }
  }

  function messageFor(code) {
    if (code === "authentication_required") {
      return "로그인이 필요합니다. 총관리자 계정으로 다시 로그인해 주세요.";
    }
    if (code === "global_model_admin_forbidden") {
      return "대표(owner) 계정만 볼 수 있는 화면입니다.";
    }
    if (code === "central_admin_not_configured" || code === "central_admin_authority_unavailable") {
      return "관리자 권한 확인이 구성되지 않았습니다. (code: " + code + ")";
    }
    if (code === "admin_metrics_unavailable") {
      return "지표 저장소가 이 배포에 연결되지 않았습니다.";
    }
    if (/^(?:typeerror:\s*)?(?:failed to fetch|networkerror\b|network request failed|load failed|fetch failed|xmlhttprequest error|net::err_)/i.test(String(code || ""))
        || !/^[a-z][a-z0-9_]{0,63}$/.test(code)) {
      return "지표를 가져오지 못했습니다. 잠시 후 다시 시도해 주세요.";
    }
    return "지표를 가져오지 못했습니다. (code: " + code + ")";
  }

  $("refreshBtn").addEventListener("click", load);
  load();
})();
