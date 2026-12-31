/* #9911: meeting record trash UI. Reuses the existing meeting-records
 * status line and window.confirm; no new CSS and no new dialog surface.
 * Ledger changes are owner-scoped server calls. Google Drive files are never
 * deleted by this page.
 */
(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module && module.exports) module.exports = api;
  if (root) root.PadiemMeetingTrash = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";
  const MODE_LABEL = { record: "녹음만", transcribe: "받아쓰기만", both: "녹음 + 받아쓰기" };

  function mount(host) {
    const win = host.win;
    const doc = host.doc;
    const ledgerPath = host.ledgerPath;
    const ledger = host.ledger;
    let trashMode = false;
    let inFlight = false;

    win.addEventListener?.("padiem:trash-restored", (event) => {
      if (event.detail?.type !== "meeting_record" || doc.getElementById("meetingView")?.hidden !== false) return;
      void host.loadLive({ afterRestore: true });
    });

    function noteText(value) {
      const status = host.status;
      if (status) status.textContent = value;
    }

    function noteWithUndo(value, ref) {
      const status = host.status;
      if (!status) return;
      status.textContent = value;
      if (!ref) return;
      const undo = doc.createElement("button");
      undo.type = "button";
      undo.className = "meeting-record-open";
      undo.textContent = "되돌리기";
      undo.addEventListener("click", () => { void restoreRecord(ref, true); });
      status.appendChild(undo);
    }

    function renderTrashed(rows) {
      const list = host.list;
      if (!list) return;
      list.replaceChildren();
      if (host.empty) host.empty.hidden = Boolean(rows.length);
      rows.forEach((row) => {
        const item = doc.createElement("div");
        item.className = "meeting-record";
        const label = doc.createElement("span");
        label.className = "meeting-record-open";
        label.textContent = row.title + " · " + (MODE_LABEL[row.mode] || row.mode) + " · 휴지통";
        const restore = doc.createElement("button");
        restore.type = "button";
        restore.textContent = "되돌리기";
        restore.addEventListener("click", () => { void restoreRecord(row.meeting_ref, false); });
        const purge = doc.createElement("button");
        purge.type = "button";
        purge.textContent = "완전 삭제";
        purge.addEventListener("click", () => { void permanentRecord(row.meeting_ref, row.title); });
        item.append(label, restore, purge);
        list.appendChild(item);
      });
    }

    async function loadTrash() {
      if (!host.list || inFlight) return;
      inFlight = true;
      try {
        const data = await ledger("GET", ledgerPath + "?trashed=1");
        renderTrashed(data.meetings || []);
      } catch (_) {
        renderTrashed([]);
        noteText("휴지통을 불러오지 못했습니다. 녹음과 다운로드는 계속 사용할 수 있습니다.");
      } finally {
        inFlight = false;
      }
    }

    function reset() {
      trashMode = false;
      if (host.toggle) {
        host.toggle.setAttribute("aria-pressed", "false");
        host.toggle.textContent = "휴지통 보기";
      }
    }

    function toggle() {
      trashMode = !trashMode;
      const button = host.toggle;
      if (button) {
        button.setAttribute("aria-pressed", trashMode ? "true" : "false");
        button.textContent = trashMode ? "기록 보기" : "휴지통 보기";
      }
      if (trashMode) void loadTrash();
      else host.loadLive();
    }

    async function restoreRecord(ref, undo) {
      try {
        const data = await ledger("POST", ledgerPath + "/" + encodeURIComponent(ref) + "/restore", {});
        if (data.restored !== true) throw new Error("restore_unverified");
        noteText("회의 기록을 되돌렸습니다. Google Drive 파일은 그대로 있습니다.");
        if (trashMode) await loadTrash();
        else await host.loadLive();
      } catch (_) {
        noteText(undo ? "되돌리지 못했습니다." : "회의 기록을 되돌리지 못했습니다.");
      }
    }

    async function permanentRecord(ref, title) {
      if (typeof win.confirm === "function" && !win.confirm(
          "회의 기록을 완전 삭제합니다. 되돌릴 수 없습니다. Google Drive 파일은 지워지지 않습니다.")) return;
      try {
        const data = await ledger("DELETE", ledgerPath + "/" + encodeURIComponent(ref) + "/permanent",
          { title });
        if (data.purged !== true || data.drive_files_deleted !== false) {
          throw new Error("purge_unverified");
        }
        noteText("회의 기록을 완전히 지웠습니다. Google Drive 파일은 사용자 Drive에 남아 있습니다.");
        if (trashMode) await loadTrash();
        else await host.loadLive();
      } catch (_) {
        noteText("회의 기록을 완전히 지우지 못했습니다.");
      }
    }

    async function removeRecord(ref) {
      if (typeof win.confirm === "function" && !win.confirm(
          "Padiem 회의 기록만 삭제합니다. Google Drive에 저장된 파일은 삭제되지 않습니다.")) return;
      try {
        const data = await ledger("DELETE", ledgerPath + "/" + encodeURIComponent(ref));
        if (data.record_trashed !== true || data.drive_files_deleted !== false) {
          throw new Error("ledger_trash_unverified");
        }
        if (host.getMeetingRef() === ref) {
          host.setMeetingRef("");
          if (host.detail) host.detail.replaceChildren();
          host.setSaveTitleDisabled(true);
        }
        noteWithUndo("휴지통으로 옮겼어요. 30일 뒤 완전히 지워져요. "
          + "Google Drive 파일은 지워지지 않습니다.", ref);
        if (trashMode) await loadTrash();
        else await host.loadLive();
      } catch (_) {
        noteText("회의 기록을 삭제하지 못했습니다.");
      }
    }

    if (host.toggle) {
      host.toggle.setAttribute("aria-pressed", "false");
      host.toggle.addEventListener("click", toggle);
    }

    return Object.freeze({
      showingTrash: () => trashMode,
      loadTrash,
      reset,
      removeRecord,
      restoreRecord,
      permanentRecord,
    });
  }

  return Object.freeze({ mount });
});
