"""#9911 PDF→MD 화면의 30일 휴지통 연결.

- 지우기 전에 기존 확인 대화(PadiemConfirmDialog)로 대상 이름을 넣어 묻는다.
- 지운 뒤 상태 줄에 "휴지통으로 옮겼어요 · 되돌리기"를 보여 주고,
  되돌리기는 restore API 뒤 목록을 다시 읽는다.
- 지난 기록의 각 줄에도 같은 확인·되돌리기로 기록 전체를 지우는 [지우기]가 있다.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import json
import os
import shutil
import subprocess

import locale_bundle
from _support.claw_static import sheet

ROOT = Path(__file__).resolve().parents[1]
PDFMD_JS = ROOT / "static/util-pdfmd.js"
PDFMD_PAGES_JS = ROOT / "static/util-pdfmd-pages.js"
PDFMD_RECOVERY_JS = ROOT / "static/util-pdfmd-recovery.js"
PDFMD_TRASH_JS = ROOT / "static/util-pdfmd-trash.js"

LOCALE_KEYS = (
    "pdfmd-trash-confirm-title",
    "pdfmd-trash-confirm-action",
    "pdfmd-item-trash-confirm",
    "pdfmd-job-trash-confirm",
    "pdfmd-trash-done",
    "pdfmd-trash-undo",
    "pdfmd-trash-restored",
    "pdfmd-trash-restore-failed",
    "pdfmd-item-trash-failed",
    "pdfmd-job-trash-failed",
    "pdfmd-history-delete",
    "pdfmd-history-delete-aria",
)
OLD_DELETE_KEYS = (
    "pdfmd-job-delete-confirm",
    "pdfmd-job-delete-aria",
    "pdfmd-job-delete-failed",
)


def test_pdfmd_trash_reuses_confirm_dialog_and_has_rows_and_undo() -> None:
    js = sheet("util-pdfmd.js")
    trash = sheet("util-pdfmd-trash.js")
    assert "PadiemPdfMdTrash" in js
    assert "PadiemConfirmDialog" in trash
    assert "window.confirm(" not in js
    assert "window.confirm(" not in trash
    assert "‘{name}’ 파일을 휴지통으로 옮길까요? 30일 동안 되살릴 수 있어요." in trash
    assert "‘{name}’ 기록과 안의 파일 {count}개를 휴지통으로 옮길까요? 30일 동안 되살릴 수 있어요." in trash
    assert 'el("button", "pdfmd-btn pdfmd-history-delete"' in trash
    assert "/restore" in trash
    assert 'copy("pdfmd-trash-confirm-action", "지우기")' in trash
    assert 'copy("delete"' not in trash
    assert 'copy("pdfmd-item-trash-failed", "파일을 지우지 못했어요.")' in trash
    assert 'copy("pdfmd-job-trash-failed", "지난 기록을 지우지 못했어요.")' in trash
    assert "삭제하지 못했습니다" not in trash
    ko = locale_bundle.keys("ko")
    en = locale_bundle.keys("en")
    for key in LOCALE_KEYS:
        assert key in ko and key in en, key
    for key in OLD_DELETE_KEYS:
        assert key not in ko and key not in en, key
    assert ko["pdfmd-trash-confirm-action"] == "지우기"
    assert en["pdfmd-trash-confirm-action"] == "Move to trash"
    assert ko["pdfmd-item-trash-failed"] == "파일을 지우지 못했어요."
    assert en["pdfmd-item-trash-failed"] == "We couldn't move the file to trash."
    assert ko["pdfmd-job-trash-failed"] == "지난 기록을 지우지 못했어요."
    assert en["pdfmd-job-trash-failed"] == "We couldn't move the record to trash."
    note_ko = ko["pdfmd-retention-note"]
    note_en = en["pdfmd-retention-note"]
    assert "30일" in note_ko
    assert note_ko == "올린 원본과 바꾼 결과는 지울 때까지 보관됩니다. 지운 항목은 휴지통에서 30일 동안 되살릴 수 있고, 그 뒤 원본과 바꾼 결과가 함께 지워집니다."
    assert note_en == "Uploaded originals and results are kept until you delete them. Deleted items stay in the trash for 30 days, then the original and result are removed together."
    assert "지운 항목은 휴지통에서 30일 동안 되살릴 수 있고" in js
    assert ko["pdfmd-item-trash-confirm"] == "‘{name}’ 파일을 휴지통으로 옮길까요? 30일 동안 되살릴 수 있어요."
    assert ko["pdfmd-job-trash-confirm"] == "‘{name}’ 기록과 안의 파일 {count}개를 휴지통으로 옮길까요? 30일 동안 되살릴 수 있어요."
    assert en["pdfmd-item-trash-confirm"] == "Move ‘{name}’ file to trash? You can restore it for 30 days."
    assert en["pdfmd-job-trash-confirm"] == "Move ‘{name}’ record and its {count} files to trash? You can restore it for 30 days."
    css = sheet("util-pdfmd-trash.css")
    assert ".pdfmd-history-row" in css
    assert ".pdfmd-history-delete" in css


_HARNESS = r"""
const fs = require("node:fs");
const vm = require("node:vm");

const pagesPath = process.argv[2];
const recoveryPath = process.argv[3];
const trashPath = process.argv[4];
const pdfmdPath = process.argv[5];

class N {
  constructor(tag) {
    this.tagName = String(tag || "div").toUpperCase();
    this.children = [];
    this.attrs = {};
    this.dataset = {};
    this.style = {};
    this.value = "";
    this.textContent = "";
    this.hidden = false;
    this.type = "";
    this.title = "";
    this.id = "";
    this.tabIndex = -1;
    this.disabled = false;
    this._cls = "";
    this._listeners = {};
    const set = new Set();
    this.classList = {
      add: (...c) => c.forEach((x) => set.add(x)),
      remove: (...c) => c.forEach((x) => set.delete(x)),
      contains: (c) => set.has(c),
    };
  }
  set className(v) { this._cls = String(v || ""); }
  get className() { return this._cls || ""; }
  set textContent(v) { this._text = String(v == null ? "" : v); this.children = []; }
  get textContent() { return this._text || ""; }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k === "class") this._cls = String(v);
  }
  getAttribute(k) {
    return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null;
  }
  removeAttribute(k) { delete this.attrs[k]; }
  appendChild(child) { this.children.push(child); child.parentNode = this; return child; }
  append(...children) { children.forEach((child) => this.appendChild(child)); }
  replaceChildren(...children) { this.children = []; this._text = ""; this.append(...children); }
  insertBefore(node, ref) {
    const at = ref ? this.children.indexOf(ref) : -1;
    if (at === -1) return this.appendChild(node);
    this.children.splice(at, 0, node);
    node.parentNode = this;
    return node;
  }
  addEventListener(type, fn) { (this._listeners[type] = this._listeners[type] || []).push(fn); }
  removeEventListener() {}
  async dispatch(type, event) {
    for (const fn of this._listeners[type] || []) await fn.call(this, event || { preventDefault() {} });
  }
  focus() {}
  blur() {}
  scrollIntoView() {}
  getBoundingClientRect() { return { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 }; }
  click() { return this.dispatch("click"); }
  querySelector(sel) { return this.findAll(sel)[0] || null; }
  querySelectorAll(sel) { return this.findAll(sel); }
  _descendants() {
    const out = [];
    for (const child of this.children) { out.push(child); out.push(...child._descendants()); }
    return out;
  }
  findAll(sel) {
    const parts = String(sel).split(/\s+/);
    let scope = [this, ...this.children];
    parts.forEach((part, index) => {
      const next = [];
      for (const node of scope) {
        if (index === 0 && simpleMatch(node, part)) next.push(node);
        for (const descendant of node._descendants()) {
          if (simpleMatch(descendant, part)) next.push(descendant);
        }
      }
      scope = Array.from(new Set(next));
    });
    return scope;
  }
}

function simpleMatch(node, sel) {
  let rest = String(sel);
  const idMatch = /^#([\w-]+)/.exec(rest);
  if (idMatch) {
    if (node.id !== idMatch[1]) return false;
    rest = rest.slice(idMatch[0].length);
  }
  const tagMatch = /^([\w-]+)/.exec(rest);
  if (tagMatch) {
    if (tagMatch[1].toUpperCase() !== node.tagName) return false;
    rest = rest.slice(tagMatch[0].length);
  }
  const classes = rest.split(".").filter(Boolean);
  if (classes.length && !classes.every((c) => String(node._cls || "").split(/\s+/).includes(c))) {
    return false;
  }
  return true;
}

function text(node) {
  return String(node.textContent || "") + node.children.map(text).join("");
}

const root = new N("html");
const panel = new N("div");
panel.id = "utilPdfmdPanel";
root.appendChild(panel);

const jobA = { id: "dcj_aaa", mode: "fast", status: "done", item_count: 2,
  created_at: "2026-10-24T02:00:00Z", first_item_name: "report.pdf" };
const jobB = { id: "dcj_bbb", mode: "verify", status: "failed", item_count: 1,
  created_at: "2026-10-23T02:00:00Z", first_item_name: "scan.pdf" };
let jobs = [jobA, jobB];
const itemsA = [
  { id: "dci_a", job_id: jobA.id, name: "report.pdf", status: "done", page_count: 1,
    character_count: 275, has_markdown: true, report: null, error_code: null },
  { id: "dci_b", job_id: jobA.id, name: "damaged.pdf", status: "failed", page_count: 0,
    character_count: 0, has_markdown: false, report: null, error_code: "pdf_magic_mismatch" },
];
let trashedItems = new Set();
const trashedJobs = new Set();
const calls = [];
let listReads = 0;
let failDelete = null;

function json(data, status) {
  const code = status || 200;
  return {
    ok: code < 400,
    status: code,
    headers: { get: () => "application/json" },
    json: async () => {
      if (code === 204) throw new Error("no body");
      return data;
    },
  };
}

async function fetch(url, init) {
  const target = String(url);
  const method = (init && init.method) || "GET";
  calls.push([target, method]);
  if (target.indexOf("/api/document-conversions?limit=") === 0) {
    listReads += 1;
    return json({ jobs: jobs, new_work_enabled: true });
  }
  let match = /^\/api\/document-conversions\/items\/([^/]+)\/restore$/.exec(target);
  if (match && method === "POST") {
    trashedItems.delete(match[1]);
    return json(null, 204);
  }
  match = /^\/api\/document-conversions\/items\/([^/]+)$/.exec(target);
  if (match && method === "DELETE") {
    if (failDelete === match[1]) { failDelete = null; return json({ error: { code: "conversion_failed" } }, 500); }
    trashedItems.add(match[1]);
    return json({ job: jobA });
  }
  match = /^\/api\/document-conversions\/([^/]+)\/restore$/.exec(target);
  if (match && method === "POST") {
    trashedJobs.delete(match[1]);
    if (match[1] === jobA.id && !jobs.some((j) => j.id === jobA.id)) jobs = [jobA, ...jobs];
    if (match[1] === jobB.id && !jobs.some((j) => j.id === jobB.id)) jobs = [...jobs, jobB];
    return json(null, 204);
  }
  match = /^\/api\/document-conversions\/(dcj_[a-z]+)$/.exec(target);
  if (match && method === "DELETE") {
    if (failDelete === match[1]) { failDelete = null; return json({ error: { code: "conversion_failed" } }, 500); }
    trashedJobs.add(match[1]);
    jobs = jobs.filter((j) => j.id !== match[1]);
    return json({ job_id: match[1], deleted_items: 0 });
  }
  if (match && method === "GET") {
    if (match[1] === jobA.id) return json({ items: itemsA.filter((item) => !trashedItems.has(item.id)) });
    return json({ items: [] });
  }
  return json({ error: { code: "not_found" } }, 404);
}

const ctx = {
  document: {
    body: new N("body"),
    documentElement: root,
    getElementById: (id) => (id === "utilPdfmdPanel" ? panel : null),
    querySelector: (sel) => root.findAll(sel)[0] || null,
    querySelectorAll: (sel) => root.findAll(sel),
    createElement: (tag) => new N(tag),
    addEventListener() {},
  },
  window: {},
  fetch: fetch,
  console: console,
  setTimeout: () => 0,
  URL: { createObjectURL: () => "blob:fixture", revokeObjectURL() {} },
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(pagesPath, "utf8"), ctx, { filename: "util-pdfmd-pages.js" });
vm.runInContext(fs.readFileSync(recoveryPath, "utf8"), ctx, { filename: "util-pdfmd-recovery.js" });
vm.runInContext(fs.readFileSync(trashPath, "utf8"), ctx, { filename: "util-pdfmd-trash.js" });
vm.runInContext(fs.readFileSync(pdfmdPath, "utf8"), ctx, { filename: "util-pdfmd.js" });

const dialog = {
  calls: [],
  answer: false,
  confirm: async (options) => {
    dialog.calls.push(options);
    return dialog.answer;
  },
};
ctx.PadiemConfirmDialog = dialog;
ctx.confirm = () => { throw new Error("browser confirm must not be used"); };
const KO = {
  "pdfmd-trash-confirm-title": "휴지통으로 옮길까요?",
  "pdfmd-trash-confirm-action": "지우기",
  "pdfmd-item-trash-confirm": "‘{name}’ 파일을 휴지통으로 옮길까요? 30일 동안 되살릴 수 있어요.",
  "pdfmd-job-trash-confirm": "‘{name}’ 기록과 안의 파일 {count}개를 휴지통으로 옮길까요? 30일 동안 되살릴 수 있어요.",
  "pdfmd-trash-done": "휴지통으로 옮겼어요",
  "pdfmd-trash-undo": "되돌리기",
  "pdfmd-trash-restored": "되돌렸어요",
  "pdfmd-trash-restore-failed": "되돌리지 못했습니다.",
  "pdfmd-item-trash-failed": "파일을 지우지 못했어요.",
  "pdfmd-job-trash-failed": "지난 기록을 지우지 못했어요.",
  "pdfmd-history-delete": "지우기",
  "pdfmd-history-delete-aria": "‘{name}’ 지난 기록 지우기",
};
ctx.__padiemLocale = { text: (key) => (Object.prototype.hasOwnProperty.call(KO, key) ? KO[key] : key) };

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));
function fail(label, extra) {
  console.log(JSON.stringify({ ok: false, fail: label, extra: extra === undefined ? null : extra }));
  process.exit(1);
}
function status() { return panel.querySelector("#pdfmdStatus"); }
function deleteCount() {
  return calls.filter(([url, method]) => method === "DELETE" && url.indexOf("/api/document-conversions/") === 0).length;
}
function rowFor(jobId) {
  return root.findAll(".pdfmd-history-item").find((row) => row.dataset.jobId === jobId) || null;
}

(async () => {
  ctx.initPdfMdUtility(panel, "open");
  await flush();
  await flush();
  await flush();

  // 1) Item delete asks first with the existing confirm dialog and the name.
  const failedCard = root.findAll(".pdfmd-item").find((card) => text(card).includes("damaged.pdf"));
  if (!failedCard) fail("FAILED_CARD_MISSING");
  const itemDelete = failedCard.findAll("button").find((b) => text(b) === "지우기");
  if (!itemDelete) fail("ITEM_DELETE_MISSING");
  dialog.answer = false;
  await itemDelete.dispatch("click");
  await flush();
  const itemAsk = dialog.calls[dialog.calls.length - 1];
  if (!itemAsk) fail("ITEM_CONFIRM_NOT_CALLED");
  if (itemAsk.title !== "휴지통으로 옮길까요?") fail("ITEM_CONFIRM_TITLE", itemAsk.title);
  if (itemAsk.message !== "‘damaged.pdf’ 파일을 휴지통으로 옮길까요? 30일 동안 되살릴 수 있어요.") {
    fail("ITEM_CONFIRM_MESSAGE", itemAsk.message);
  }
  if (itemAsk.cancelLabel !== "취소" || itemAsk.confirmLabel !== "지우기") fail("ITEM_CONFIRM_LABELS", itemAsk);
  if (deleteCount() !== 0) fail("CANCELLED_ITEM_WAS_DELETED");

  // 1b) A failed item delete takes its sentence from the locale key.
  failDelete = "dci_b";
  dialog.answer = true;
  await itemDelete.dispatch("click");
  await flush();
  await flush();
  if (text(status()) !== "파일을 지우지 못했어요. 일시적인 오류입니다. 잠시 후(5분 뒤) 다시 시도해 주세요.") {
    fail("ITEM_FAILED_LOCALE_COPY", text(status()));
  }
  if (trashedItems.has("dci_b")) fail("FAILED_ITEM_DELETE_TRASHED");

  // 2) Confirmed item delete moves to trash, shows undo, and undo restores + reloads.
  dialog.answer = true;
  const readsBeforeDelete = listReads;
  await itemDelete.dispatch("click");
  await flush();
  await flush();
  if (!calls.some(([url, method]) => url === "/api/document-conversions/items/dci_b" && method === "DELETE")) {
    fail("ITEM_DELETE_NOT_CALLED", calls);
  }
  if (text(status()) !== "휴지통으로 옮겼어요 · 되돌리기") fail("ITEM_UNDO_NOTICE", text(status()));
  const undo = status().findAll("button").find((b) => text(b) === "되돌리기");
  if (!undo) fail("ITEM_UNDO_BUTTON_MISSING");
  await undo.dispatch("click");
  await flush();
  await flush();
  if (!calls.some(([url, method]) => url === "/api/document-conversions/items/dci_b/restore" && method === "POST")) {
    fail("ITEM_RESTORE_NOT_CALLED", calls);
  }
  if (listReads <= readsBeforeDelete) fail("LIST_NOT_RELOADED_AFTER_ITEM_RESTORE", listReads);
  if (text(status()) !== "되돌렸어요") fail("ITEM_RESTORED_NOTICE", text(status()));

  // 3) Every past row carries its own 지우기; cancel asks with name and count.
  const rows = root.findAll(".pdfmd-history-item");
  if (rows.length !== 2) fail("HISTORY_ROWS_CHANGED", rows.length);
  for (const row of rows) {
    const holder = row.parentNode;
    if (!holder || !String(holder.className).split(/\s+/).includes("pdfmd-history-row")) {
      fail("HISTORY_ROW_WRAPPER_MISSING");
    }
    const del = holder.findAll(".pdfmd-history-delete")[0];
    if (!del || text(del) !== "지우기") fail("HISTORY_DELETE_MISSING");
    if (!String(del.className).split(/\s+/).includes("pdfmd-btn")) fail("HISTORY_DELETE_NOT_PDFMD_BTN", del.className);
    if (del.getAttribute("aria-label") !== "‘" + (row.dataset.jobId === "dcj_aaa" ? "report.pdf, damaged.pdf" : "scan.pdf") + "’ 지난 기록 지우기") {
      fail("HISTORY_DELETE_ARIA", del.getAttribute("aria-label"));
    }
  }
  const jobBRow = rowFor("dcj_bbb");
  const jobBDelete = jobBRow.parentNode.findAll(".pdfmd-history-delete")[0];
  dialog.answer = false;
  await jobBDelete.dispatch("click");
  await flush();
  const jobAsk = dialog.calls[dialog.calls.length - 1];
  if (jobAsk.message !== "‘scan.pdf’ 기록과 안의 파일 1개를 휴지통으로 옮길까요? 30일 동안 되살릴 수 있어요.") {
    fail("JOB_CONFIRM_MESSAGE", jobAsk.message);
  }
  if (calls.some(([url, method]) => url === "/api/document-conversions/dcj_bbb" && method === "DELETE")) {
    fail("CANCELLED_JOB_WAS_DELETED");
  }

  // 3b) A failed job delete takes its sentence from the locale key.
  failDelete = "dcj_bbb";
  dialog.answer = true;
  await jobBDelete.dispatch("click");
  await flush();
  await flush();
  if (text(status()) !== "지난 기록을 지우지 못했어요. 일시적인 오류입니다. 잠시 후(5분 뒤) 다시 시도해 주세요.") {
    fail("JOB_FAILED_LOCALE_COPY", text(status()));
  }
  if (root.findAll(".pdfmd-history-item").length !== 2) fail("FAILED_JOB_DELETE_REMOVED_ROW");

  // 4) Confirmed job delete removes the whole past record and undo restores it.
  dialog.answer = true;
  await jobBDelete.dispatch("click");
  await flush();
  await flush();
  if (!calls.some(([url, method]) => url === "/api/document-conversions/dcj_bbb" && method === "DELETE")) {
    fail("JOB_DELETE_NOT_CALLED", calls);
  }
  if (root.findAll(".pdfmd-history-item").length !== 1) fail("JOB_ROW_NOT_REMOVED");
  if (text(status()) !== "휴지통으로 옮겼어요 · 되돌리기") fail("JOB_UNDO_NOTICE", text(status()));
  const jobUndo = status().findAll("button").find((b) => text(b) === "되돌리기");
  if (!jobUndo) fail("JOB_UNDO_BUTTON_MISSING");
  const readsBeforeUndo = listReads;
  await jobUndo.dispatch("click");
  await flush();
  await flush();
  if (!calls.some(([url, method]) => url === "/api/document-conversions/dcj_bbb/restore" && method === "POST")) {
    fail("JOB_RESTORE_NOT_CALLED", calls);
  }
  if (listReads <= readsBeforeUndo) fail("LIST_NOT_RELOADED_AFTER_JOB_RESTORE", listReads);
  if (root.findAll(".pdfmd-history-item").length !== 2) fail("JOB_ROW_NOT_RESTORED");
  if (text(status()) !== "되돌렸어요") fail("JOB_RESTORED_NOTICE", text(status()));

  console.log(JSON.stringify({ ok: true, confirmCalls: dialog.calls.length, listReads: listReads }));
})().catch((error) => {
  console.log(JSON.stringify({ ok: false, error: String((error && error.stack) || error) }));
});
"""


@lru_cache(maxsize=1)
def _run_harness() -> dict:
    node = shutil.which("node")
    assert node, "node runtime is required for the util-pdfmd trash harness"
    harness_path = ROOT / "tests" / "_9911_pdfmd_trash_ui_harness.js"
    harness_path.write_text(_HARNESS, encoding="utf-8")
    try:
        result = subprocess.run(
            [node, str(harness_path), str(PDFMD_PAGES_JS), str(PDFMD_RECOVERY_JS),
             str(PDFMD_TRASH_JS), str(PDFMD_JS)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ},
            timeout=60,
            cwd=str(ROOT),
        )
    finally:
        harness_path.unlink(missing_ok=True)
    stdout = result.stdout.strip()
    assert result.returncode == 0 and stdout, f"harness crashed: stdout={stdout!r} stderr={result.stderr!r}"
    payload = json.loads(stdout.splitlines()[-1])
    assert payload.get("ok"), f"harness failed: {payload!r}"
    return payload


def test_pdfmd_item_and_job_trash_confirm_undo_and_reload() -> None:
    payload = _run_harness()
    assert payload["ok"] is True
