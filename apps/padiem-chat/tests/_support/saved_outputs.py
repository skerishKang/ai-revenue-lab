"""Shipped saved-outputs sheets for the truthfulness contracts (#8060).

Keeps the raw ``read_text`` calls out of the contract tests: the tests receive
the shipped sources and the migration text, with the file paths here.
"""
from __future__ import annotations

from pathlib import Path

_CHAT = Path(__file__).resolve().parents[2]


def index_html() -> str:
    return (_CHAT / "static/index.html").read_text(encoding="utf-8")


def outputs_js() -> str:
    return (_CHAT / "static/outputs.js").read_text(encoding="utf-8")


def a11y_js() -> str:
    return (_CHAT / "static/a11y.js").read_text(encoding="utf-8")


def worker_py() -> str:
    return (_CHAT / "worker.py").read_text(encoding="utf-8")


def saved_outputs_migration() -> str:
    return (_CHAT / "migrations/004_saved_outputs.sql").read_text(encoding="utf-8")


def library_tab_facts() -> dict:
    """Parsed Library '저장한 답변' tab facts from index.html (#8060 style)."""
    from _support.html_tags import tags_for_page

    by_id = {}
    for tag, attrs in tags_for_page("index.html"):
        element_id = attrs.get("id")
        if element_id:
            by_id[element_id] = {"tag": tag, **attrs}
    tab = by_id.get("libraryOutputsTab", {})
    panel = by_id.get("libraryOutputsPanel", {})
    return {
        "sidebar_removed": not any(
            name in by_id for name in ("outputsNavButton", "outputsSection", "outputsList")
        ),
        "tab_tag": tab.get("tag"),
        "tab_role": tab.get("role"),
        "tab_controls": tab.get("aria-controls"),
        "tab_selected": tab.get("aria-selected"),
        "tab_class": tab.get("class"),
        "panel_role": panel.get("role"),
        "panel_labelledby": panel.get("aria-labelledby"),
        "panel_hidden": "hidden" in panel,
        "section_exists": "librarySavedSection" in by_id,
        "section_class": by_id.get("librarySavedSection", {}).get("class"),
        "list_exists": "librarySavedList" in by_id,
        "list_class": by_id.get("librarySavedList", {}).get("class"),
        "empty_exists": "librarySavedEmpty" in by_id,
        "dialog_exists": "savedOutputDialog" in by_id,
    }


_LIBRARY_OUTPUTS_HARNESS = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const staticDir = process.argv[2];
const nodes = {};
class Node {
  constructor(id = '') {
    const node = this;
    this.id = id; this.children = []; this.dataset = {}; this.listeners = {};
    this.attrs = {}; this.textContent = ''; this.disabled = false; this.hidden = false;
    this.open = false; this.value = ''; this.className = '';
    this.classList = {
      add(...names) { const set = new Set(String(node.className).split(/\s+/).filter(Boolean)); names.forEach((n) => set.add(n)); node.className = [...set].join(' '); },
      remove(...names) { const set = new Set(String(node.className).split(/\s+/).filter(Boolean)); names.forEach((n) => set.delete(n)); node.className = [...set].join(' '); },
      contains(name) { return String(node.className).split(/\s+/).includes(name); },
    };
  }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  click() { (this.listeners.click || []).forEach((fn) => fn({ target: this, stopPropagation() {} })); }
  setAttribute(name, value) { this.attrs[name] = String(value); this[name] = value; }
  getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null; }
  appendChild(node) { this.children.push(node); node.parentElement = this; return node; }
  replaceChildren(...nodes) { this.children = nodes; }
  querySelectorAll() { return []; }
  querySelector() { return null; }
  closest() { return { dataset: { accountState: 'signed_in' } }; }
  showModal() { this.open = true; }
  close() { this.open = false; }
  focus() {}
  remove() {}
}
const shell = new Node('appShell');
shell.className = 'app-shell';
shell.dataset = { state: 'home' };
const document = {
  documentElement: { lang: 'ko' },
  getElementById: (id) => nodes[id] ||= new Node(id),
  createElement: () => new Node(),
  querySelector: (sel) => (sel === '.app-shell' ? shell : null),
  querySelectorAll: () => [],
  body: new Node('body'),
};
const listeners = {}, dispatched = [], pending = [];
let session = { authenticated: true, ownerKey: 'owner-a', storage: true };
const sandbox = {
  document, console, setTimeout, clearTimeout, shell,
  MutationObserver: class { observe() {} disconnect() {} },
  CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
  addEventListener: (type, fn) => (listeners[type] ||= []).push(fn),
  dispatchEvent: (event) => {
    dispatched.push(event.type);
    (listeners[event.type] || []).forEach((fn) => fn(event));
    return true;
  },
  fetch: (url) => new Promise((resolve) => pending.push({ url, resolve })),
  PadiemAuthSession: { get: () => session },
  PadiemBootIdle: { run: (fn) => fn() },
  PadiemConfirmDialog: { confirm: () => Promise.resolve(false) },
};
sandbox.window = sandbox;
vm.createContext(sandbox);
const response = (titles) => ({
  ok: true, status: 200,
  json: async () => ({ outputs: titles.map((title) => ({ id: title, title })), next_cursor: null }),
});
const flush = () => new Promise((resolve) => setImmediate(resolve));
const listText = () => document.getElementById('librarySavedList').children
  .map((child) => child.textContent).join(' ');
(async () => {
  vm.runInContext(fs.readFileSync(staticDir + '/outputs.js', 'utf8'), sandbox);
  await flush();
  const checks = { startup_fetched: pending.length === 1 && pending[0].url === '/api/outputs' };
  pending[0].resolve(response(['INITIAL']));
  await flush();
  checks.initial_rendered = listText().includes('INITIAL');

  vm.runInContext(fs.readFileSync(staticDir + '/library.js', 'utf8'), sandbox);
  document.getElementById('libraryOutputsTab').click();
  const tab = document.getElementById('libraryOutputsTab');
  const filesTab = document.getElementById('libraryFilesTab');
  const outputsPanel = document.getElementById('libraryOutputsPanel');
  const filesPanel = document.getElementById('libraryFilesPanel');
  checks.tab_selects_panel = tab.getAttribute('aria-selected') === 'true'
    && filesTab.getAttribute('aria-selected') === 'false'
    && outputsPanel.hidden === false && filesPanel.hidden === true;
  checks.tab_dispatches_open = dispatched.includes('padiem:library-saved-open');
  checks.tab_reload_fetches = pending.length === 2 && pending[1].url === '/api/outputs';
  pending[1].resolve(response(['REFRESHED']));
  await flush();
  const section = document.getElementById('librarySavedSection');
  const empty = document.getElementById('librarySavedEmpty');
  checks.event_reload_rendered = listText().includes('REFRESHED')
    && section.hidden === false && empty.hidden === true;

  shell.dataset.state = 'home';
  document.getElementById('filesNavButton').click();
  checks.open_library_reloads = pending.length === 3 && pending[2].url === '/api/outputs'
    && outputsPanel.hidden === false;
  pending[2].resolve(response(['OPENED']));
  await flush();
  checks.open_library_rendered = listText().includes('OPENED');

  const beforeSignOut = pending.length;
  session = { authenticated: false, ownerKey: '', storage: false };
  sandbox.dispatchEvent({ type: 'padiem:library-saved-open' });
  await flush();
  checks.signed_out_event_clears = pending.length === beforeSignOut
    && section.hidden === true
    && document.getElementById('librarySavedList').children.length === 0;
  console.log(JSON.stringify(checks));
})().catch((error) => { console.error(error); process.exitCode = 1; });
"""


def library_outputs_behavior() -> dict:
    """Run the real library.js + outputs.js in a Node DOM shim."""
    import json
    import shutil
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory(prefix="saved-outputs-library-") as directory:
        harness = Path(directory) / "harness.cjs"
        harness.write_text(_LIBRARY_OUTPUTS_HARNESS, encoding="utf-8")
        result = subprocess.run(
            [shutil.which("node") or "node", str(harness), str(_CHAT / "static")],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
    if result.returncode != 0:
        raise AssertionError(result.stdout + result.stderr)
    return json.loads(result.stdout)
