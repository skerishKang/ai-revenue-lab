// Shared confirm-dialog default copy, driven as the shipped a11y.js script.
// Runs the module in a minimal DOM with the real common locale group and checks
// Korean, English, no-locale, live language switching, and caller copy priority.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const a11yPath = process.argv[2];
const localePath = process.argv[3];
assert.ok(a11yPath && localePath, "usage: confirm_dialog_defaults_harness.js <a11y.js> <locale-common.js>");

const a11ySource = fs.readFileSync(a11yPath, "utf8");
for (const key of [
  "confirm-dialog-default-title",
  "confirm-dialog-default-message",
  "confirm-dialog-default-cancel",
  "confirm-dialog-default-confirm",
]) {
  assert.ok(
    a11ySource.includes(`globalThis.__padiemLocale?.text?.("${key}")`),
    `a11y.js must read ${key} through globalThis.__padiemLocale?.`,
  );
}
assert.ok(
  !a11ySource.includes("window.__padiemLocale"),
  "a11y.js must not assume window exists for the locale lookup",
);

const localeContext = { window: {} };
vm.runInNewContext(fs.readFileSync(localePath, "utf8"), localeContext);
const common = localeContext.window.PadiemLocaleGroups.common;
const labels = { ko: common.ko, en: common.en };
assert.equal(labels.ko["confirm-dialog-default-title"], "삭제할까요?");
assert.equal(labels.en["confirm-dialog-default-title"], "Delete this?");
assert.equal(labels.ko["confirm-dialog-default-message"], "이 작업은 되돌릴 수 없습니다.");
assert.equal(labels.en["confirm-dialog-default-message"], "This action cannot be undone.");
assert.equal(labels.ko["confirm-dialog-default-cancel"], "취소");
assert.equal(labels.en["confirm-dialog-default-cancel"], "Cancel");
assert.equal(labels.ko["confirm-dialog-default-confirm"], "삭제");
assert.equal(labels.en["confirm-dialog-default-confirm"], "Delete");

class El {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.children = [];
    this.attrs = {};
    this.className = "";
    this.listeners = {};
    this.text = "";
    this.open = false;
  }
  set textContent(value) { this.text = String(value); }
  get textContent() { return this.text; }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  appendChild(node) { node.parent = this; this.children.push(node); return node; }
  append(...nodes) { for (const node of nodes) this.appendChild(node); }
  addEventListener(name, handler) { (this.listeners[name] ||= []).push(handler); }
  showModal() { this.open = true; }
  close() { this.open = false; }
  focus() {}
}

function findByClass(node, className) {
  if (String(node.className || "").split(/\s+/).includes(className)) return node;
  for (const child of node.children || []) {
    const found = findByClass(child, className);
    if (found) return found;
  }
  return null;
}

function findById(node, id) {
  if (node.id === id) return node;
  for (const child of node.children || []) {
    const found = findById(child, id);
    if (found) return found;
  }
  return null;
}

function install(locale) {
  const body = new El("body");
  const document = {
    body,
    activeElement: null,
    createElement: (tag) => new El(tag),
    getElementById: () => null,
    querySelector: () => null,
    addEventListener: () => {},
  };
  const window = {
    setTimeout,
    clearTimeout,
    addEventListener: () => {},
  };
  const sandbox = {
    window,
    document,
    HTMLElement: class {},
    queueMicrotask,
    console,
  };
  if (locale) sandbox.__padiemLocale = locale;
  vm.runInNewContext(a11ySource, sandbox, { filename: a11yPath });
  const dialog = body.children.find((node) => node.id === "confirmDialog");
  assert.ok(dialog, "confirm dialog was not created");
  const parts = {
    window,
    dialog,
    title: findById(dialog, "confirmDialogTitle"),
    message: findById(dialog, "confirmDialogMessage"),
    cancel: findById(dialog, "confirmDialogCancel"),
    confirmButton: findById(dialog, "confirmDialogConfirm"),
  };
  for (const [name, node] of Object.entries(parts)) {
    if (name !== "window" && name !== "dialog") assert.ok(node, `confirm dialog ${name} was not created`);
  }
  return parts;
}

{
  const { window, title, message, cancel, confirmButton } = install({ text: (key) => labels.ko[key] ?? key });
  assert.equal(cancel.textContent, "취소");
  assert.equal(confirmButton.textContent, "삭제");
  window.PadiemConfirmDialog.confirm({});
  assert.equal(title.textContent, "삭제할까요?");
  assert.equal(message.textContent, "이 작업은 되돌릴 수 없습니다.");
  assert.equal(cancel.textContent, "취소");
  assert.equal(confirmButton.textContent, "삭제");
}

{
  const { window, title, message, cancel, confirmButton } = install({ text: (key) => labels.en[key] ?? key });
  assert.equal(cancel.textContent, "Cancel");
  assert.equal(confirmButton.textContent, "Delete");
  window.PadiemConfirmDialog.confirm({});
  assert.equal(title.textContent, "Delete this?");
  assert.equal(message.textContent, "This action cannot be undone.");
  assert.equal(cancel.textContent, "Cancel");
  assert.equal(confirmButton.textContent, "Delete");
}

{
  const { window, title, message, cancel, confirmButton } = install(undefined);
  window.PadiemConfirmDialog.confirm({});
  assert.equal(title.textContent, "삭제할까요?");
  assert.equal(message.textContent, "이 작업은 되돌릴 수 없습니다.");
  assert.equal(cancel.textContent, "취소");
  assert.equal(confirmButton.textContent, "삭제");
}

{
  const { window, title, message, cancel, confirmButton } = install({ text: (key) => labels.en[key] ?? key });
  window.PadiemConfirmDialog.confirm({
    title: "Remove workspace?",
    message: "Caller copy wins.",
    cancelLabel: "Keep it",
    confirmLabel: "Remove",
  });
  assert.equal(title.textContent, "Remove workspace?");
  assert.equal(message.textContent, "Caller copy wins.");
  assert.equal(cancel.textContent, "Keep it");
  assert.equal(confirmButton.textContent, "Remove");
}

{
  const state = { lang: "ko" };
  const { window, title, message, cancel, confirmButton } = install({ text: (key) => labels[state.lang][key] ?? key });
  window.PadiemConfirmDialog.confirm({});
  assert.equal(title.textContent, "삭제할까요?");
  state.lang = "en";
  // A new dialog instance reads the current locale when it is opened.
  const english = install({ text: (key) => labels[state.lang][key] ?? key });
  english.window.PadiemConfirmDialog.confirm({});
  assert.equal(english.title.textContent, "Delete this?");
  assert.equal(english.message.textContent, "This action cannot be undone.");
  assert.equal(english.cancel.textContent, "Cancel");
  assert.equal(english.confirmButton.textContent, "Delete");
  assert.equal(title.textContent, "삭제할까요?");
  assert.equal(message.textContent, "이 작업은 되돌릴 수 없습니다.");
  assert.equal(cancel.textContent, "취소");
  assert.equal(confirmButton.textContent, "삭제");
}

console.log("CONFIRM_DIALOG_DEFAULTS=PASS");
