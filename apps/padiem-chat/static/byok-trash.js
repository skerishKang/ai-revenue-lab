/* #9911 keys — trashed custom key list, restore and permanent delete,
   moved out of product-capabilities.js so that file stays under its #7216
   cap. product-capabilities.js loads this module right after itself and
   calls it through window.PadiemByokTrash; shared section state is reached
   through window.PadiemByokOneScreenHost, which product-capabilities.js
   publishes. The raw key is never touched here; rows carry mask only. */
(() => {
  const host = window.PadiemByokOneScreenHost;
  if (!host) return;

  const COPY = Object.freeze({
    ko: Object.freeze({
      trashedHeading: "휴지통",
      trashedNote: "삭제한 키는 30일 동안 보관됩니다.",
      restore: "복원",
      permanentDelete: "영구 삭제",
      permanentConfirm: "이 키를 영구 삭제할까요? 복구할 수 없습니다.",
      restored: "키를 복원했습니다.",
      purged: "키를 영구 삭제했습니다.",
      trashFailed: "휴지통 작업을 하지 못했습니다.",
    }),
    en: Object.freeze({
      trashedHeading: "Trash",
      trashedNote: "Deleted keys are kept for 30 days.",
      restore: "Restore",
      permanentDelete: "Delete permanently",
      permanentConfirm: "Permanently delete this key? This cannot be undone.",
      restored: "Key restored.",
      purged: "Key permanently deleted.",
      trashFailed: "Could not complete the trash action.",
    }),
  });

  let rows = [];

  function copy() {
    return COPY[document.documentElement.lang === "en" ? "en" : "ko"];
  }

  function ingest(rawRows) {
    const list = Array.isArray(rawRows) ? rawRows : [];
    rows = list
      .filter((row) => row && typeof row.provider === "string" && row.provider
        && typeof row.key_last4 === "string" && row.key_last4)
      .map((row) => Object.freeze({
        provider: row.provider,
        key_last4: row.key_last4.replace(/[^A-Za-z0-9]/g, "").slice(-4),
        deleted_at: typeof row.deleted_at === "string" ? row.deleted_at : "",
      }));
  }

  function sync() {
    const el = host.trashEl();
    if (!el) return;
    const text = copy();
    el.replaceChildren();
    el.hidden = !rows.length;
    if (!rows.length) return;
    const heading = document.createElement("strong");
    heading.textContent = text.trashedHeading;
    const note = document.createElement("small");
    note.textContent = text.trashedNote;
    el.append(heading, note);
    for (const row of rows) {
      const line = document.createElement("div");
      line.className = "mode-custom-actions";
      const label = document.createElement("span");
      const spec = host.providers.find((item) => item.provider === row.provider);
      const when = row.deleted_at ? " · " + row.deleted_at.slice(0, 10) : ""; // tier-limit-keep: 3 ISO 날짜(YYYY-MM-DD) 앞 10자 표시 절단, 등급 한도 아님
      label.textContent = (spec ? spec.display_name : row.provider)
        + " …" + row.key_last4 + when;
      const restoreButton = document.createElement("button");
      restoreButton.type = "button";
      restoreButton.className = "mode-custom-action";
      restoreButton.textContent = text.restore;
      restoreButton.disabled = host.mutation !== null;
      restoreButton.addEventListener("click", () => void act(row.provider, "restore"));
      const purgeButton = document.createElement("button");
      purgeButton.type = "button";
      purgeButton.className = "mode-custom-action mode-custom-delete";
      purgeButton.textContent = text.permanentDelete;
      purgeButton.disabled = host.mutation !== null;
      purgeButton.addEventListener("click", () => void act(row.provider, "permanent"));
      line.append(label, restoreButton, purgeButton);
      el.appendChild(line);
    }
  }

  async function act(provider, action) {
    if (host.mutation || !(host.auth && host.auth.authenticated)) return;
    const text = copy();
    if (action === "permanent") {
      const dialog = window.PadiemConfirmDialog;
      let confirmed = false;
      if (dialog && typeof dialog.confirm === "function") {
        confirmed = await dialog.confirm({
          title: text.permanentDelete,
          message: text.permanentConfirm,
          cancelLabel: document.documentElement.lang === "en" ? "Cancel" : "취소",
          confirmLabel: text.permanentDelete,
        });
      } else if (typeof window.confirm === "function") {
        confirmed = window.confirm(text.permanentConfirm);
      }
      if (!confirmed) return;
    }
    host.mutation = action;
    host.setCustomMessage("", "info");
    try {
      const path = action === "restore"
        ? "/api/chat/custom/credential/restore?provider="
        : "/api/chat/custom/credential/permanent?provider=";
      const response = await host.nativeFetch(
        path + encodeURIComponent(provider),
        {
          method: action === "restore" ? "POST" : "DELETE",
          headers: { "Accept": "application/json" },
          cache: "no-store",
          credentials: "same-origin",
        },
      );
      const data = await response.json().catch(() => null);
      if (!response.ok || !data || data.ok !== true) {
        if (response.status === 401) {
          host.mutation = null;
          host.setCustomMessage(host.customCopy().authExpired, "error");
          void host.refreshAuth({ force: true });
          return;
        }
        host.setCustomMessage(host.errorMessage(data) || text.trashFailed, "error");
        return;
      }
      host.mutation = null;
      await host.refreshCustomStatus();
      host.setCustomMessage(action === "restore" ? text.restored : text.purged, "ok");
    } catch (_) {
      host.setCustomMessage(text.trashFailed, "error");
    } finally {
      host.mutation = null;
      host.syncCustomSection();
    }
  }

  window.PadiemByokTrash = Object.freeze({ sync, act, ingest });
})();
