/* #9911: PDF→MD 30-day trash actions. Reuses the app's PadiemConfirmDialog
 * and the PDF→MD status line; no new dialog surface. */
(function (root, factory) {
  "use strict";
  const api = factory(root);
  if (typeof module === "object" && module && module.exports) module.exports = api;
  if (root) root.PadiemPdfMdTrash = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function (root) {
  "use strict";

  function copyVars(copy, key, fallback, vars) {
    return copy(key, fallback).replace(/\{(\w+)\}/g, (match, name) => (
      Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : match
    ));
  }

  function create(deps) {
    const { api, el, uploadStatus, describeError, copy, itemNames, formatWhen, modeLabel,
      loadJob, loadHistory, getCurrentJobId, clearCurrentJob } = deps;

    // The panel is replaced on navigation. Do not retain a global listener
    // or start queued conversions just to refresh the restored list.
    if (deps.panel) {
      deps.panel.refreshAfterRestore = (type) => {
        if (!deps.panel.isConnected) return;
        const reads = [loadHistory(true)];
        if (type === "document_convert_item" && getCurrentJobId()) reads.push(loadJob(true));
        return Promise.all(reads);
      };
    }

    async function confirmTrash(message) {
      const dialog = root.PadiemConfirmDialog;
      if (!dialog || typeof dialog.confirm !== "function") return false;
      return dialog.confirm({
        title: copy("pdfmd-trash-confirm-title", "휴지통으로 옮길까요?"),
        message: message,
        cancelLabel: copy("cancel", "취소"),
        confirmLabel: copy("pdfmd-trash-confirm-action", "지우기"),
      });
    }

    function showTrashUndo(restorePath, refresh) {
      uploadStatus.replaceChildren(el("span", null, copy("pdfmd-trash-done", "휴지통으로 옮겼어요") + " · "));
      const undo = el("button", "pdfmd-link", copy("pdfmd-trash-undo", "되돌리기"));
      undo.type = "button";
      undo.addEventListener("click", async () => {
        undo.disabled = true;
        try {
          await api(restorePath, { method: "POST" });
          uploadStatus.replaceChildren(el("span", null, copy("pdfmd-trash-restored", "되돌렸어요")));
          await refresh();
        } catch (e) {
          uploadStatus.replaceChildren(el("span", null,
            copy("pdfmd-trash-restore-failed", "되돌리지 못했습니다.") + " " + describeError(e) + " · "));
          undo.disabled = false;
          uploadStatus.appendChild(undo);
        }
      });
      uploadStatus.appendChild(undo);
    }

    function bindItemDelete(button, item, menu) {
      button.type = "button";
      button.setAttribute("aria-label", item.name + " 삭제");
      if (menu) button.setAttribute("role", "menuitem");
      button.addEventListener("click", async () => {
        menu?.removeAttribute("open");
        await deleteItem(item);
      });
    }

    async function deleteItem(item) {
      const message = copyVars(copy, "pdfmd-item-trash-confirm",
        "‘{name}’ 파일을 휴지통으로 옮길까요? 30일 동안 되살릴 수 있어요.",
        { name: item.name });
      if (!(await confirmTrash(message))) return;
      try {
        await api("/api/document-conversions/items/" + encodeURIComponent(item.id), { method: "DELETE" });
        await loadJob();
        await loadHistory();
        showTrashUndo(
          "/api/document-conversions/items/" + encodeURIComponent(item.id) + "/restore",
          async () => { await loadJob(); await loadHistory(); },
        );
      } catch (e) {
        uploadStatus.textContent = copy("pdfmd-item-trash-failed", "파일을 지우지 못했어요.") + " " + describeError(e);
      }
    }

    function jobName(job) {
      const names = itemNames.get(job.id);
      if (names && names.length) return names.join(", ");
      if (job.first_item_name) return job.first_item_name;
      return formatWhen(job.created_at) + " " + modeLabel(job.mode);
    }

    async function deleteJob(job) {
      const message = copyVars(copy, "pdfmd-job-trash-confirm",
        "‘{name}’ 기록과 안의 파일 {count}개를 휴지통으로 옮길까요? 30일 동안 되살릴 수 있어요.",
        { name: jobName(job), count: Math.max(0, Number(job.item_count) || 0) });
      if (!(await confirmTrash(message))) return;
      try {
        await api("/api/document-conversions/" + encodeURIComponent(job.id), { method: "DELETE" });
        if (getCurrentJobId() === job.id) clearCurrentJob();
        await loadHistory();
        showTrashUndo(
          "/api/document-conversions/" + encodeURIComponent(job.id) + "/restore",
          async () => { await loadHistory(); },
        );
      } catch (e) {
        uploadStatus.textContent = copy("pdfmd-job-trash-failed", "지난 기록을 지우지 못했어요.") + " " + describeError(e);
      }
    }

    function rowButton(job) {
      const delBtn = el("button", "pdfmd-btn pdfmd-history-delete", copy("pdfmd-history-delete", "지우기"));
      delBtn.type = "button";
      delBtn.setAttribute("aria-label", copyVars(copy, "pdfmd-history-delete-aria",
        "‘{name}’ 지난 기록 지우기", { name: jobName(job) }));
      delBtn.addEventListener("click", () => { void deleteJob(job); });
      return delBtn;
    }

    return Object.freeze({ bindItemDelete, deleteItem, deleteJob, rowButton });
  }

  return Object.freeze({ create });
});
