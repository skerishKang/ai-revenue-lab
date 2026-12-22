/* #10261 모델 순서 확인 화면과 이전 순서 목록. */
(() => {
  "use strict";
  const T = window.PadiemModelOrderText;
  const { GRADES, GRADE_LABEL } = T;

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
      if (name === "ariaLabel") { el.setAttribute("aria-label", String(value)); continue; }
      if (name === "write") continue;
      el.dataset[name] = String(value);
    }
    if (attrs.write !== false) el.setAttribute("data-admin-write", "1");
    return el;
  }

  function summaryList(gradeState, modelLabel) {
    const list = document.createElement("ol");
    const rows = T.rankedLabels(gradeState, modelLabel);
    if (!rows.length) list.append(node("li", "모델 없음"));
    for (const row of rows) {
      const li = node("li", row.text);
      if (row.kind === "off") li.className = "off";
      list.append(li);
    }
    return list;
  }

  function diffColumn(title, gradeState, modelLabel) {
    const col = node("div", null, "model-order-diff-col");
    col.append(node("h5", title));
    col.append(summaryList(gradeState, modelLabel));
    const images = T.rankedImageLabels(
      Array.isArray(gradeState.image_order) ? gradeState.image_order : [], modelLabel,
      Array.isArray(gradeState.disabled) ? gradeState.disabled : [],
    ).map((row) => row.text);
    col.append(node("p", "사진: " + (images.length ? images.join(" → ") : "없음"),
      "model-order-image-line"));
    return col;
  }

  function renderConfirm(root, pending, ctx) {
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
    root.append(node("p", isRevert ? "되돌리면 다음 질문부터 바로 적용됩니다." : "다음 질문부터 바로 적용됩니다."));
    if (pending.recover) {
      root.append(node("p", "깨진 순서 파일은 옆에 이름을 바꿔 남기고 새로 저장합니다. 저장할 때 한 번 더 확인합니다."));
    }
    if (isRevert && ctx.hasDraft()) {
      root.append(node("p", "저장하지 않은 바꾼 내용은 되돌리기로 사라집니다."));
    }
    const diff = node("div", null, "model-order-diff");
    const grades = isRevert ? GRADES.map((g) => g.id) : Object.keys(pending.grades);
    for (const gradeId of grades) {
      const before = ctx.normalizeGrade(pending.before[gradeId]);
      const after = ctx.normalizeGrade(pending.after[gradeId] || pending.grades[gradeId]);
      const block = node("div", null, "model-order-diff-grade");
      block.append(node("h4", GRADE_LABEL.get(gradeId) || gradeId));
      if (ctx.sameGrade(before, after)) {
        block.append(node("p", "바뀌지 않음", "model-order-unchanged"));
      } else {
        const cols = node("div", null, "model-order-diff-cols");
        cols.append(diffColumn("전", before, ctx.modelLabel), diffColumn("후", after, ctx.modelLabel));
        block.append(cols);
      }
      diff.append(block);
    }
    root.append(diff);
    const actions = node("div", null, "model-order-confirm-actions");
    const cancel = button("취소", "btn", { action: "confirm-cancel", write: false });
    cancel.id = "modelOrderConfirmCancel";
    cancel.setAttribute("data-view-only-keep", "1");
    cancel.disabled = ctx.busy();
    const apply = button(isRevert ? "되돌리기 실행" : "저장 실행", "btn primary", { action: "confirm-apply" });
    apply.id = "modelOrderConfirmApply";
    apply.disabled = ctx.busy() || ctx.isLocked();
    actions.append(apply, cancel);
    root.append(actions);
  }

  function renderHistory(root, state, modelLabel) {
    root.replaceChildren();
    if (!state.history.length) {
      root.append(node("p", "이전 순서가 없습니다.", "placeholder"));
      return;
    }
    const list = node("ul", null, "model-order-history-list");
    const ordered = state.history.slice().reverse();
    ordered.forEach((entry, index) => {
      const item = node("li", null, "model-order-history-item");
      const head = node("div");
      head.append(node("span", T.kstText(entry.at), "model-order-history-time"), " ",
        node("small", "버전 " + entry.version));
      if (index === 0) head.append(" ", node("span", "바로 전", "model-order-history-recent"));
      item.append(head);
      const grades = entry.grades && typeof entry.grades === "object" ? entry.grades : {};
      const parts = [];
      for (const grade of GRADES) {
        const value = grades[grade.id];
        if (!value || !Array.isArray(value.order) || !value.order.length) continue;
        const labels = T.rankedLabels(value, modelLabel).map((row) => row.text);
        parts.push(grade.label + ": " + labels.join(" → "));
      }
      item.append(node("p", parts.length ? parts.join(" · ") : "저장된 등급 없음", "model-order-history-summary"));
      const revert = button("이 순서로 되돌리기", "btn", {
        action: "revert", historyVersion: entry.version,
        ariaLabel: T.kstText(entry.at) + " 순서로 되돌리기",
      });
      revert.disabled = state.busy || state.locked;
      item.append(revert);
      list.append(item);
    });
    root.append(list);
  }

  window.PadiemModelOrderPanels = Object.freeze({ renderConfirm, renderHistory });
})();
