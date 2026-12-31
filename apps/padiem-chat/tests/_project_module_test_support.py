"""Shared project module Node test harness."""
import shutil
import subprocess
from pathlib import Path

import pytest

_DOM_SETUP = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const modulePath = process.argv[1];
const strictPath = process.argv[2];
const byId = new Map();
const created = [];
const registrationLog = [];
const formActions = makeElement("div");

function makeElement(tag) {
  const el = {
    tagName: String(tag || "div").toUpperCase(),
    id: "", className: "", textContent: "", hidden: false, disabled: false,
    open: false, isConnected: true, value: "", files: [], dataset: {}, attrs: {},
    children: [], listeners: {}, focused: 0, scrolled: 0,
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; },
    removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(type, fn) {
      (this.listeners[type] ??= []).push(fn);
      registrationLog.push(this.id + " " + type);
    },
    append(...xs) { this.children.push(...xs); },
    appendChild(x) { this.children.push(x); return x; },
    prepend(...xs) { this.children.unshift(...xs); },
    replaceChildren(...xs) { this.children = xs; },
    querySelector(selector) { return selector === ".project-form-actions" ? formActions : null; },
    querySelectorAll(selector) {
      if (selector !== ".project-item") return [];
      const out = [];
      const walk = (node) => {
        for (const child of node.children || []) {
          if (child.className.split(/\s+/).includes("project-item")) out.push(child);
          walk(child);
        }
      };
      walk(this);
      return out;
    },
    focus() { this.focused += 1; },
    scrollIntoView() { this.scrolled += 1; },
    showModal() { this.open = true; },
    close() { this.open = false; },
  };
  el.classList = {
    add(name) { if (!el.className.split(/\s+/).includes(name)) el.className = (el.className + " " + name).trim(); },
    remove(name) { el.className = el.className.split(/\s+/).filter((x) => x !== name).join(" "); },
    contains(name) { return el.className.split(/\s+/).includes(name); },
  };
  return el;
}

const documentStub = {
  getElementById(id) {
    if (!byId.has(id)) {
      const el = makeElement("div");
      el.id = id;
      byId.set(id, el);
    }
    return byId.get(id);
  },
  createElement(tag) { const el = makeElement(tag); created.push(el); return el; },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  addEventListener() {}, removeEventListener() {},
};
const windowEvents = new EventTarget();
const sandbox = {
  addEventListener: windowEvents.addEventListener.bind(windowEvents),
  document: documentStub,
  console,
  setTimeout,
  requestAnimationFrame(fn) { fn(); return 1; },
};
sandbox.window = sandbox;
const window = sandbox;
sandbox.PadiemSharedTooltip = { label() {} };
sandbox.PadiemConfirmDialog = { confirm: async () => true };
sandbox.padiemProjectDriveFolder = { reset() {}, loadStatus() {} };
sandbox.PadiemProjectFileUpload = {
  upload: async () => ({ file: { id: "uploaded" } }),
  listTrash: (fetchFn, projectId) => fetchFn(`/api/projects/${encodeURIComponent(projectId)}/files/trash`, { headers: { Accept: "application/json" }, cache: "no-store" }),
  actOnTrashFile: (fetchFn, projectId, fileId, permanent) => fetchFn(`/api/projects/${encodeURIComponent(projectId)}/files/${encodeURIComponent(fileId)}/${permanent ? "permanent" : "restore"}`, { method: permanent ? "DELETE" : "POST" }),
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(strictPath, "utf8"), sandbox, { filename: "_r5_strict_deps.js" });
vm.runInContext(fs.readFileSync(modulePath, "utf8"), sandbox, { filename: "chat-project-module.js" });
assert.equal(Object.prototype.propertyIsEnumerable.call(window, "PadiemChatProjectModule"), false);
assert.equal(typeof window.PadiemChatProjectModule.create, "function");
"""


def _node(script: str, *args: Path) -> subprocess.CompletedProcess:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed in this runner")
    return subprocess.run(
        [node, "-e", script, *(str(arg) for arg in args)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
