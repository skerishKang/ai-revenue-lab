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

  function prepareContext(ctx, ids) {
    const seen = new Set();
    const duplicates = new Set();
    for (const id of new Set(ids || [])) {
      const info = (ctx.modelInfo && ctx.modelInfo(id)) || { id, display: id, provider: "" };
      const name = info.display || id;
      if (seen.has(name)) duplicates.add(name);
      seen.add(name);
    }
    return { ...ctx, duplicateNames: duplicates };
  }

  function modelView(ctx, id) {
    const info = (ctx.modelInfo && ctx.modelInfo(id)) || { id, display: id, provider: "" };
    const name = info.display || id;
    const provider = info.provider || "";
    const showId = ctx.duplicateNames.has(name);
    return { id, name, provider, showId };
  }

  function modelText(ctx, id) {
    const info = modelView(ctx, id);
    return info.showId ? `${info.name} (${info.id})` : info.name;
  }

  function modelNameNode(ctx, id) {
    const info = modelView(ctx, id);
    const wrap = node("span", null, "model-order-model");
    wrap.append(node("span", `${info.name}${info.provider ? ` (${info.provider})` : ""}`,
      "model-order-model-name"));
    if (info.showId) {
      wrap.append(" ", node("small", info.id, "model-order-model-id"));
    }
    return wrap;
  }

  function rankedRows(gradeState, image) {
    const order = image
      ? (Array.isArray(gradeState.image_order) ? gradeState.image_order : [])
      : (Array.isArray(gradeState.order) ? gradeState.order : []);
    const disabled = new Set(Array.isArray(gradeState.disabled) ? gradeState.disabled : []);
    const rows = [];
    let rank = 0;
    for (const id of order) {
      if (disabled.has(id)) {
        rows.push({ id, kind: "off", text: "꺼짐" });
      } else {
        rank += 1;
        rows.push({ id, kind: "rank", text: `${rank}순위` });
      }
    }
    return rows;
  }

  function summaryList(ctx, gradeState) {
    const list = document.createElement("ul");
    list.className = "model-order-rank-list";
    const rows = rankedRows(gradeState, false);
    if (!rows.length) list.append(node("li", "모델 없음"));
    for (const row of rows) {
      const li = node("li", null, row.kind === "off" ? "off" : "");
      li.append(node("span", row.text, "model-order-diff-rank"));
      li.append(" ", modelNameNode(ctx, row.id));
      list.append(li);
    }
    return list;
  }

  function imageLine(ctx, gradeState) {
    const line = node("p", null, "model-order-image-line");
    line.append("사진: ");
    const rows = rankedRows(gradeState, true);
    if (!rows.length) {
      line.append("없음");
      return line;
    }
    rows.forEach((row, index) => {
      if (index) line.append(" → ");
      line.append(node("span", row.text, "model-order-diff-rank" + (row.kind === "off" ? " off" : "")), " ");
      line.append(modelNameNode(ctx, row.id));
    });
    return line;
  }

  function diffColumn(ctx, title, gradeState) {
    const col = node("div", null, "model-order-diff-col");
    col.append(node("h5", title));
    col.append(summaryList(ctx, gradeState));
    col.append(imageLine(ctx, gradeState));
    return col;
  }

  function rankMap(order, disabled) {
    const map = new Map();
    let rank = 0;
    for (const id of order) {
      if (disabled.has(id)) continue;
      rank += 1;
      map.set(id, rank);
    }
    return map;
  }

  function describeList(ctx, beforeOrder, afterOrder, beforeOff, afterOff) {
    const items = [];
    const beforeSet = new Set(beforeOrder);
    const afterSet = new Set(afterOrder);
    for (const id of afterOrder) {
      if (!beforeSet.has(id)) {
        items.push(`${modelText(ctx, id)} 넣기`);
        continue;
      }
      const wasOff = beforeOff.has(id);
      const isOff = afterOff.has(id);
      if (wasOff !== isOff) items.push(`${modelText(ctx, id)} ${isOff ? "끔" : "켬"}`);
    }
    for (const id of beforeOrder) {
      if (!afterSet.has(id)) items.push(`${modelText(ctx, id)} 빼기`);
    }
    const beforeRank = rankMap(beforeOrder, beforeOff);
    const afterRank = rankMap(afterOrder, afterOff);
    for (const id of afterOrder) {
      if (!beforeSet.has(id)) continue;
      if (beforeOff.has(id) || afterOff.has(id)) continue;
      const from = beforeRank.get(id);
      const to = afterRank.get(id);
      if (from && to && from !== to) items.push(`${modelText(ctx, id)} ${from}순위 → ${to}순위`);
    }
    return items;
  }

  function describeChanges(ctx, before, after) {
    const beforeOff = new Set(Array.isArray(before.disabled) ? before.disabled : []);
    const afterOff = new Set(Array.isArray(after.disabled) ? after.disabled : []);
    const textChanges = describeList(ctx, before.order, after.order, beforeOff, afterOff);
    const imageChanges = describeList(
      ctx,
      Array.isArray(before.image_order) ? before.image_order : [],
      Array.isArray(after.image_order) ? after.image_order : [],
      beforeOff, afterOff,
    ).map((item) => `사진: ${item}`);
    const items = [...textChanges, ...imageChanges];
    if (ctx.sameGrade(before, after)) return [];
    return items.length ? items : ["순서 바뀜"];
  }

  function renderConfirm(root, pending, rawCtx) {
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
    const grades = isRevert ? GRADES.map((g) => g.id) : Object.keys(pending.grades);
    const beforeGrades = {};
    const afterGrades = {};
    const shownIds = [];
    for (const gradeId of grades) {
      beforeGrades[gradeId] = rawCtx.normalizeGrade(pending.before[gradeId]);
      afterGrades[gradeId] = rawCtx.normalizeGrade(pending.after[gradeId] || pending.grades[gradeId]);
      for (const value of [beforeGrades[gradeId], afterGrades[gradeId]]) {
        shownIds.push(...value.order, ...value.image_order);
      }
    }
    const ctx = prepareContext(rawCtx, shownIds);
    const summary = node("div", null, "model-order-change-summary");
    summary.append(node("h4", "바뀐 점"));
    let changedCount = 0;
    for (const gradeId of grades) {
      if (ctx.sameGrade(beforeGrades[gradeId], afterGrades[gradeId])) continue;
      const line = node("p", null, "model-order-change-line");
      line.append(node("strong", GRADE_LABEL.get(gradeId) || gradeId), ": " +
        describeChanges(ctx, beforeGrades[gradeId], afterGrades[gradeId]).join(", "));
      summary.append(line);
      changedCount += 1;
    }
    if (!changedCount) summary.append(node("p", "바뀐 점이 없습니다.", "model-order-change-none"));
    root.append(summary);
    root.append(node("p", isRevert ? "되돌리면 다음 질문부터 바로 적용됩니다." : "다음 질문부터 바로 적용됩니다."));
    if (pending.recover) {
      root.append(node("p", "깨진 순서 파일은 옆에 이름을 바꿔 남기고 새로 저장합니다. 저장할 때 한 번 더 확인합니다."));
    }
    if (isRevert && ctx.hasDraft()) {
      root.append(node("p", "저장하지 않은 바꾼 내용은 되돌리기로 사라집니다."));
    }
    const diff = node("div", null, "model-order-diff");
    for (const gradeId of grades) {
      const before = beforeGrades[gradeId];
      const after = afterGrades[gradeId];
      const block = node("div", null, "model-order-diff-grade");
      block.append(node("h4", GRADE_LABEL.get(gradeId) || gradeId));
      if (ctx.sameGrade(before, after)) {
        block.append(node("p", "바뀌지 않음", "model-order-unchanged"));
      } else {
        const cols = node("div", null, "model-order-diff-cols");
        cols.append(diffColumn(ctx, "전", before), diffColumn(ctx, "후", after));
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

  function groupHistoryGrades(grades) {
    const groups = [];
    const byKey = new Map();
    for (const grade of GRADES) {
      const value = grades[grade.id];
      if (!value || !Array.isArray(value.order) || !value.order.length) continue;
      const normalized = T.normalizeGrade(value);
      const key = JSON.stringify({ order: normalized.order, disabled: normalized.disabled });
      let group = byKey.get(key);
      if (!group) {
        group = { value: normalized, grades: [] };
        byKey.set(key, group);
        groups.push(group);
      }
      group.grades.push(grade);
    }
    return groups;
  }

  function historyRanks(ctx, gradeState) {
    const wrap = node("span", null, "model-order-history-ranks");
    const rows = rankedRows(gradeState, false);
    rows.forEach((row, index) => {
      if (index) wrap.append(" → ");
      wrap.append(node("span", row.text, "model-order-history-rank" + (row.kind === "off" ? " off" : "")), " ");
      wrap.append(modelNameNode(ctx, row.id));
    });
    if (!rows.length) wrap.append("모델 없음");
    return wrap;
  }

  function renderHistory(root, state, rawCtx) {
    root.replaceChildren();
    if (!state.history.length) {
      root.append(node("p", "이전 순서가 없습니다.", "placeholder"));
      return;
    }
    const ordered = state.history.slice().reverse();
    const shownIds = [];
    for (const entry of ordered) {
      const grades = entry.grades && typeof entry.grades === "object" ? entry.grades : {};
      for (const value of Object.values(grades)) {
        if (!value || !Array.isArray(value.order)) continue;
        const normalized = T.normalizeGrade(value);
        shownIds.push(...normalized.order, ...normalized.image_order);
      }
    }
    const ctx = prepareContext(rawCtx, shownIds);
    const list = node("ul", null, "model-order-history-list");
    ordered.forEach((entry, index) => {
      const item = node("li", null, "model-order-history-item");
      const head = node("div");
      head.append(node("span", T.kstText(entry.at), "model-order-history-time"), " ",
        node("small", "버전 " + entry.version));
      if (index === 0) head.append(" ", node("span", "바로 전", "model-order-history-recent"));
      item.append(head);
      const grades = entry.grades && typeof entry.grades === "object" ? entry.grades : {};
      const nextRaw = index === 0 ? (state.current || {}) : ((ordered[index - 1].grades) || {});
      const lines = node("div", null, "model-order-history-summary model-order-history-lines");
      const groups = groupHistoryGrades(grades);
      if (!groups.length) lines.append(node("p", "저장된 등급 없음", "model-order-history-empty"));
      for (const group of groups) {
        const changed = group.grades.filter((grade) => {
          const nextValue = nextRaw[grade.id];
          if (!nextValue) return false;
          return !ctx.sameGrade(group.value, nextValue);
        });
        const line = node("p", null, "model-order-history-line" + (changed.length ? " is-changed" : ""));
        line.append(node("strong", group.grades.map((grade) => grade.label).join("·"),
          "model-order-history-grades"), ": ", historyRanks(ctx, group.value));
        if (changed.length) {
          const labels = changed.map((grade) => grade.label).join("·");
          const single = Boolean(changed[0]) && !changed[1];
          const marker = changed.length === group.grades.length && !single
            ? "바뀜" : `바뀜: ${labels}`;
          line.append(" ", node("span", marker, "model-order-history-changed"));
        }
        lines.append(line);
      }
      item.append(lines);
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
