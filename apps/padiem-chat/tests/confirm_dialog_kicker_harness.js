// Shared confirm-dialog header copy, driven as the shipped a11y.js script.
// The harness runs the module in a minimal DOM, with the real common locale
// group, and checks Korean, English, no-locale, and live language switching.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const a11yPath = process.argv[2];
const localePath = process.argv[3];
assert.ok(a11yPath && localePath, "usage: confirm_dialog_kicker_harness.js <a11y.js> <locale-common.js>");

const a11ySource = fs.readFileSync(a11yPath, "utf8");
assert.ok(
  a11ySource.includes('globalThis.__padiemLocale?.text?.("confirm-dialog-kicker")'),
  "a11y.js must read the shared locale through globalThis.__padiemLocale?.",
);
assert.ok(
  !a11ySource.includes("window.__padiemLocale"),
  "a11y.js must not assume window exists for the locale lookup",
);

const localeContext = { window: {} };
vm.runInNewContext(fs.readFileSync(localePath, "utf8"), localeContext);
const common = localeContext.window.PadiemLocaleGroups.common;
const labels = { ko: common.ko, en: common.en };
assert.equal(labels.ko["confirm-dialog-kicker"], "확인");
assert.equal(labels.en["confirm-dialog-kicker"], "Confirm");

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
  const kicker = dialog ? findByClass(dialog, "confirm-dialog-kicker") : null;
  assert.ok(kicker, "confirm dialog kicker was not created");
  return { window, dialog, kicker };
}

{
  const { window, kicker } = install({ text: (key) => labels.ko[key] ?? key });
  assert.equal(kicker.textContent, "확인");
  window.PadiemConfirmDialog.confirm({ title: "t", message: "m" });
  assert.equal(kicker.textContent, "확인");
}

{
  const { window, kicker } = install({ text: (key) => labels.en[key] ?? key });
  assert.equal(kicker.textContent, "Confirm");
  window.PadiemConfirmDialog.confirm({ title: "t", message: "m" });
  assert.equal(kicker.textContent, "Confirm");
}

{
  const state = { lang: "ko" };
  const { window, kicker } = install({ text: (key) => labels[state.lang][key] ?? key });
  assert.equal(kicker.textContent, "확인");
  state.lang = "en";
  window.PadiemConfirmDialog.confirm({ title: "t", message: "m" });
  assert.equal(kicker.textContent, "Confirm", "reopening follows the current screen locale");
}

{
  const { window, kicker } = install(undefined);
  assert.equal(kicker.textContent, "확인");
  window.PadiemConfirmDialog.confirm({ title: "t", message: "m" });
  assert.equal(kicker.textContent, "확인");
}

console.log("CONFIRM_DIALOG_KICKER=PASS");
