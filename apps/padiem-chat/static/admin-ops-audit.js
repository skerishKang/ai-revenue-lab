/* #9494 — 감사 기록 페이지(#8035의 작은 감사 표를 자기 모듈로 옮김, #7216).
   이 페이지가 열린 뒤에만 /api/admin/ops-audit 을 읽는다 — 게스트·일반 회원과
   다른 페이지를 보는 동안에는 호출 0건이다. 값은 textContent로만 넣는다. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const ACTION_LABELS = Object.freeze({
    feedback_status: "의견 상태 변경", feedback_reply: "의견 답글",
    feedback_ai_tester: "AI 테스터 표시 변경", member_detail_view: "회원 상세 열람",
    round_score_view: "회차 점수 열람", round_score_create: "회차 점수 입력",
    round_score_update: "회차 점수 수정", round_score_hide: "회차 점수 숨김",
    ops_alert_view: "알림 상태 열람", ops_alert_dispatch: "알림 다시 보내기",
    news_view: "새 소식 열람", news_create: "새 소식 작성", news_update: "새 소식 수정",
  });
  let deps = null;
  let wired = false;
  let loaded = false;

  function node(tag, value, className) {
    return deps.node(tag, value, className);
  }

  function setStatus(message) {
    deps.setStatus("opsAuditStatus", message);
  }

  function auditRow(row) {
    const tr = document.createElement("tr");
    tr.append(
      node("td", deps.fmtDate(row.created_at), "ops-audit-cell"),
      node("td", row.actor_label || "확인 불가", "ops-audit-cell col-name"),
      node("td", ACTION_LABELS[row.action] || row.action, "ops-audit-cell"),
      node("td", row.target_type === "member"
        ? (row.target_id.slice(0, 10) + "…") // tier-limit-keep: 3 표 칸에 맞춘 표시 절단
        : row.target_id, "ops-audit-cell col-opt")
    );
    return tr;
  }

  async function load() {
    setStatus("");
    try {
      const { status: code, body } = await deps.call("/api/admin/ops-audit");
      const tbody = $("opsAuditBody");
      if (code !== 200 || body?.ok !== true) {
        tbody.replaceChildren();
        setStatus("감사 기록을 열 수 없습니다(" +
          (body?.error?.code || code) + ").");
        return;
      }
      tbody.replaceChildren();
      for (const row of body.audit || []) tbody.append(auditRow(row));
      if (!(body.audit || []).length) {
        const tr = document.createElement("tr");
        const td = node("td", "아직 기록이 없습니다.", "ops-audit-cell");
        td.colSpan = 4;
        tr.append(td);
        tbody.append(tr);
      }
      loaded = true;
    } catch (_) {
      setStatus("감사 기록을 불러오는 중 연결이 끊겼습니다.");
    }
  }

  function wire() {
    if (wired) return;
    wired = true;
    $("opsAuditReload").addEventListener("click", () => { void load(); });
  }

  window.PadiemOpsAudit = Object.freeze({
    bind(wiredDeps) { deps = wiredDeps; },
    activate() {
      if (!deps) return;
      wire();
      if (!loaded) void load();
    },
    refreshIfOpen() {
      if (deps && wired && !$("adminContent").hidden) void load();
    },
  });
})();
