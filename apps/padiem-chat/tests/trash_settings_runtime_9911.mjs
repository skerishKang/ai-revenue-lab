import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const testsDir = dirname(fileURLToPath(import.meta.url));
const staticDir = resolve(testsDir, "../static");
const moduleSource = readFileSync(resolve(staticDir, "trash-settings.js"), "utf8");
const localeSource = readFileSync(resolve(staticDir, "locale-settings.js"), "utf8");
const indexSource = readFileSync(resolve(staticDir, "index.html"), "utf8");

assert.match(indexSource, /id="trashSettingsSection"/);
assert.match(indexSource, /<script src="\.\/trash-settings\.js"><\/script>/);

const localeWindow = {};
vm.runInNewContext(localeSource, { window: localeWindow });
const settingsLocale = localeWindow.PadiemLocaleGroups.settings;
for (const key of [
  "trash-title", "trash-note", "trash-loading", "trash-empty", "trash-load-failed",
  "trash-restore", "trash-restore-failed", "trash-restored", "trash-more",
  "trash-item-meta", "trash-date-unknown", "trash-untitled",
  "trash-kind-project", "trash-kind-project_file", "trash-kind-approved_memory",
  "trash-kind-byok_key", "trash-kind-document_convert_job", "trash-kind-document_convert_item",
  "trash-kind-calendar_appointment", "trash-kind-calendar_work_log", "trash-kind-saved_output",
  "trash-kind-conversation", "trash-kind-meeting_record", "trash-kind-account_skill",
  "trash-kind-unknown",
]) {
  assert.ok(settingsLocale.ko[key], "missing ko " + key);
  assert.ok(settingsLocale.en[key], "missing en " + key);
}

function makeLocale(lang) {
  // Mirrors window.__padiemLocale.text(key, variables) from locale.js.
  return {
    text(key, vars) {
      let value = settingsLocale[lang][key] || key;
      if (vars) {
        for (const [name, replacement] of Object.entries(vars)) {
          value = value.replaceAll("{" + name + "}", String(replacement));
        }
      }
      return value;
    },
  };
}

class Node {
  constructor(tag) {
    this.tag = tag;
    this.id = "";
    this.className = "";
    this.dataset = {};
    this.attrs = {};
    this.children = [];
    this.listeners = {};
    this.hidden = false;
    this.disabled = false;
    this.type = "";
    this.text = "";
    this.parentNode = null;
  }
  get textContent() {
    return this.text + this.children.map((child) => child.textContent).join("");
  }
  set textContent(value) {
    this.text = String(value);
    this.children = [];
  }
  appendChild(child) {
    this.children.push(child);
    child.parentNode = this;
    return child;
  }
  append(...children) {
    for (const child of children) if (child) this.appendChild(child);
  }
  replaceChildren(...children) {
    this.text = "";
    this.children = [];
    for (const child of children) if (child) this.appendChild(child);
  }
  addEventListener(type, handler) {
    if (!this.listeners[type]) this.listeners[type] = [];
    this.listeners[type].push(handler);
  }
  click() {
    for (const handler of this.listeners.click || []) handler({ target: this });
  }
  setAttribute(name, value) {
    this.attrs[name] = String(value);
  }
  getAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
  }
  removeAttribute(name) {
    delete this.attrs[name];
  }
}

function walk(node, out = []) {
  for (const child of node.children || []) {
    out.push(child);
    walk(child, out);
  }
  return out;
}

function setup({ lang = "ko", authenticated = true, fetchImpl }) {
  const locale = makeLocale(lang);
  const elements = {};
  const make = (id, tag = "div", text = "") => {
    const node = new Node(tag);
    node.id = id;
    node.textContent = text;
    elements[id] = node;
    return node;
  };
  make("trashSettingsSection", "section").hidden = true;
  make("trashStatus", "p").hidden = true;
  make("trashError", "p").hidden = true;
  make("trashList", "div").hidden = true;
  make("trashEmpty", "p", locale.text("trash-empty")).hidden = true;
  make("trashMore", "button", locale.text("trash-more")).hidden = true;
  make("settingsButton", "button");
  make("settingsDialog", "dialog").open = true;
  const doc = {
    readyState: "loading",
    getElementById: (id) => elements[id] || null,
    createElement: (tag) => new Node(tag),
    addEventListener() {},
  };
  const win = {
    document: doc,
    __padiemLocale: locale,
    PadiemAuthSession: { get: () => ({ authenticated }) },
    listeners: {},
    addEventListener(type, handler) {
      if (!this.listeners[type]) this.listeners[type] = [];
      this.listeners[type].push(handler);
    },
    dispatch(type, detail) {
      for (const handler of this.listeners[type] || []) handler({ detail });
    },
  };
  const context = { window: win, document: doc, console, setTimeout, clearTimeout };
  vm.createContext(context);
  vm.runInContext(moduleSource, context, { filename: "trash-settings.js" });
  const api = win.PadiemTrashSettings;
  const calls = [];
  const fakeFetch = async (url, init = {}) => {
    calls.push([url, init.method || "GET"]);
    return fetchImpl(url, init);
  };
  const mod = api.create({ win, doc, fetch: fakeFetch });
  return { api, win, doc, elements, mod, calls, locale };
}

const tick = () => new Promise((resolveTick) => setTimeout(resolveTick, 5));

function cards(root) {
  return walk(root).filter((node) => node.className === "claw-approved-card");
}
function buttons(root) {
  return walk(root).filter((node) => node.tag === "button");
}
function groups(root) {
  return walk(root).filter((node) => node.className === "claw-approved-memory");
}
function jsonResponse(body, { ok = true, status = 200 } = {}) {
  return { ok, status, json: async () => body };
}

const ROWS = [
  {
    type: "conversation", id: "chat_1", title: "지운 대화",
    deleted_at: "2026-12-10T01:02:03.000Z", expires_at: "2027-01-09T01:02:03.000Z",
  },
  {
    type: "project", id: "proj_1", title: "지운 프로젝트",
    deleted_at: "2026-12-11T01:02:03.000Z", expires_at: "2027-01-10T01:02:03.000Z",
  },
  {
    type: "project_file", id: "f1", project_id: "proj_live", title: "회의.txt",
    deleted_at: "2026-12-12T01:02:03.000Z", expires_at: "2027-01-11T01:02:03.000Z",
  },
  {
    type: "project_file", id: "f2", title: "프로젝트 없는 파일",
    deleted_at: "2026-12-12T01:02:03.000Z", expires_at: "2027-01-11T01:02:03.000Z",
  },
  {
    type: "unknown_kind", id: "x1", title: "알 수 없는 항목",
    deleted_at: "2026-12-13T01:02:03.000Z", expires_at: "2027-01-12T01:02:03.000Z",
  },
];

async function main() {
  // 1. Grouped list, item name/dates, restore only where an API exists, no permanent delete.
  {
    const { api, elements, mod, calls, locale } = setup({
      fetchImpl: async (url) => {
        assert.equal(url, "/api/trash");
        return jsonResponse({ items: ROWS, next_cursor: null, limit: 50, partial: false, failures: [] });
      },
    });
    assert.equal(api.KINDS.length, 12);
    assert.equal(api.restorePath({ type: "byok_key", id: "openai" }),
      "/api/chat/custom/credential/restore?provider=openai");
    assert.equal(api.restorePath({ type: "project_file", id: "f1", project_id: "p 1" }),
      "/api/projects/p%201/files/f1/restore");
    assert.equal(api.restorePath({ type: "project_file", id: "f2" }), null);
    assert.equal(api.restorePath({ type: "unknown_kind", id: "x1" }), null);

    elements.settingsButton.click();
    await tick();
    assert.deepEqual(calls, [["/api/trash", "GET"]]);
    assert.equal(elements.trashSettingsSection.hidden, false);
    assert.equal(elements.trashList.hidden, false);
    assert.equal(elements.trashEmpty.hidden, true);
    assert.equal(elements.trashMore.hidden, true);

    const grouped = groups(elements.trashList);
    assert.deepEqual(grouped.map((node) => node.dataset.trashKind),
      ["project", "project_file", "conversation", "unknown_kind"]);
    assert.ok(grouped[0].children[0].textContent === "프로젝트");
    assert.ok(grouped[3].children[0].textContent === "기타");

    const rows = cards(elements.trashList);
    assert.equal(rows.length, 5);
    const conversation = rows.find((node) => node.dataset.trashType === "conversation");
    assert.ok(conversation.textContent.includes("지운 대화"));
    assert.ok(conversation.textContent.includes("지운 날 2026-12-10"));
    assert.ok(conversation.textContent.includes("자동 삭제 2027-01-09"));
    const conversationButtons = buttons(conversation);
    assert.equal(conversationButtons.length, 1);
    assert.equal(conversationButtons[0].textContent, "되살리기");

    const noProject = rows.find((node) => node.dataset.trashId === "f2");
    assert.equal(noProject.dataset.trashType, "project_file");
    assert.equal(buttons(noProject).length, 0);
    const unknown = rows.find((node) => node.dataset.trashType === "unknown_kind");
    assert.equal(buttons(unknown).length, 0);

    for (const button of buttons(elements.trashList)) {
      assert.ok(!/영구|permanent|delete/i.test(button.textContent));
    }
    assert.ok(!calls.some(([, method]) => method === "DELETE"));
  }

  // 2. "더 보기" reads the next page with cursor and merges into the same kind group.
  {
    let page = 0;
    const { elements, mod } = setup({
      fetchImpl: async (url) => {
        page += 1;
        if (page === 1) {
          assert.equal(url, "/api/trash");
          return jsonResponse({
            items: [ROWS[0]],
            next_cursor: "cur_1",
            limit: 1,
          });
        }
        assert.equal(url, "/api/trash?cursor=cur_1");
        return jsonResponse({
          items: [
            {
              type: "conversation", id: "chat_2", title: "다음 대화",
              deleted_at: "2026-12-09T01:02:03.000Z", expires_at: "2027-01-08T01:02:03.000Z",
            },
            ROWS[1],
          ],
          next_cursor: null,
          limit: 1,
        });
      },
    });
    await mod.load(true);
    assert.equal(elements.trashMore.hidden, false);
    elements.trashMore.click();
    await tick();
    assert.equal(elements.trashMore.hidden, true);
    const grouped = groups(elements.trashList);
    assert.deepEqual(grouped.map((node) => node.dataset.trashKind), ["project", "conversation"]);
    const conversationGroup = grouped.find((node) => node.dataset.trashKind === "conversation");
    assert.equal(cards(conversationGroup).length, 2);
    assert.ok(cards(conversationGroup).some((node) => node.textContent.includes("다음 대화")));
  }

  // 3. Restore success removes the item; a failed restore keeps it and shows guidance.
  {
    let failRestore = false;
    const { elements, mod, calls, locale } = setup({
      fetchImpl: async (url, init = {}) => {
        if ((init.method || "GET") === "GET") {
          return jsonResponse({ items: [ROWS[0], ROWS[1]], next_cursor: null, limit: 50 });
        }
        if (failRestore) return jsonResponse({ error: { code: "x" } }, { ok: false, status: 503 });
        return jsonResponse({ restored: true });
      },
    });
    await mod.load(true);
    const conversation = cards(elements.trashList)
      .find((node) => node.dataset.trashType === "conversation");
    buttons(conversation)[0].click();
    await tick();
    assert.ok(calls.some(([url, method]) =>
      url === "/api/conversations/chat_1/restore" && method === "POST"));
    assert.equal(cards(elements.trashList).length, 1);
    assert.equal(cards(elements.trashList)[0].dataset.trashType, "project");
    assert.equal(elements.trashStatus.textContent, locale.text("trash-restored"));
    assert.equal(elements.trashError.hidden, true);

    failRestore = true;
    const project = cards(elements.trashList)[0];
    buttons(project)[0].click();
    await tick();
    assert.equal(cards(elements.trashList).length, 1);
    assert.equal(elements.trashError.hidden, false);
    assert.equal(elements.trashError.textContent, locale.text("trash-restore-failed"));
    assert.equal(elements.trashError.dataset.state, "error");
  }

  // 4. Empty trash.
  {
    const { elements, mod } = setup({
      fetchImpl: async () => jsonResponse({ items: [], next_cursor: null, limit: 50 }),
    });
    await mod.load(true);
    assert.equal(elements.trashEmpty.hidden, false);
    assert.equal(elements.trashList.hidden, true);
    assert.equal(elements.trashMore.hidden, true);
    assert.equal(elements.trashError.hidden, true);
    assert.equal(elements.trashEmpty.textContent, "휴지통이 비어 있습니다.");
  }

  // 5. List load failure (Korean), and English locale copy for failure/empty.
  {
    const { elements, mod, locale } = setup({
      fetchImpl: async () => jsonResponse({ error: { code: "trash_unavailable" } }, { ok: false, status: 503 }),
    });
    await mod.load(true);
    assert.equal(elements.trashError.hidden, false);
    assert.equal(elements.trashError.textContent, locale.text("trash-load-failed"));
    assert.equal(elements.trashList.hidden, true);
    assert.equal(elements.trashEmpty.hidden, true);
    assert.equal(elements.trashMore.hidden, true);
  }
  {
    const { elements, mod, locale } = setup({
      lang: "en",
      fetchImpl: async () => jsonResponse({ error: { code: "trash_unavailable" } }, { ok: false, status: 503 }),
    });
    await mod.load(true);
    assert.equal(elements.trashError.textContent, "Could not load the trash. Please try again in a moment.");
    assert.equal(elements.trashError.textContent, locale.text("trash-load-failed"));
  }
  {
    const { elements, mod } = setup({
      lang: "en",
      fetchImpl: async () => jsonResponse({ items: [], next_cursor: null, limit: 50 }),
    });
    await mod.load(true);
    assert.equal(elements.trashEmpty.hidden, false);
    assert.equal(elements.trashEmpty.textContent, "Trash is empty.");
  }

  // 6. Signed-out session hides the section and sends no request.
  {
    const { elements, mod, calls } = setup({
      authenticated: false,
      fetchImpl: async () => jsonResponse({ items: [], next_cursor: null, limit: 50 }),
    });
    assert.equal(elements.trashSettingsSection.hidden, true);
    elements.settingsButton.click();
    await tick();
    assert.deepEqual(calls, []);
  }

  // Restore through Settings with the real memory reader, editor and refresh listener.
  {
    const { win, doc, elements, mod } = setup({ fetchImpl: async () => jsonResponse({ ok: true }) });
    const session = { authenticated: true, ownerKey: "first" };
    win.PadiemAuthSession.get = () => ({ ...session });
    doc.createElement = (tag) => {
      const node = new Node(tag);
      node.querySelector = (selector) => walk(node).find(child => "." + child.className === selector);
      node.remove = () => node.parentNode.children.splice(node.parentNode.children.indexOf(node), 1);
      return node;
    };
    for (const id of ["Memory", "Refresh", "List", "Error", "Loading", "Empty"]) {
      elements["clawApproved" + id] = doc.createElement(id === "Refresh" ? "button" : "div");
    }
    const reads = [];
    const fetch = url => url === "/api/claw/memory/editing"
      ? jsonResponse({ memory: { memory_id: "editing" } })
      : new Promise(resolveRead => reads.push(resolveRead));
    const context = vm.createContext({ window: win, document: doc, fetch });
    for (const filename of ["chat-memory-render-module.js", "chat-memory-module.js"]) {
      vm.runInContext(readFileSync(resolve(staticDir, filename), "utf8"), context, { filename });
    }
    const deps = { authState: session, clawT: key => key, uiT: key => key,
      safeLocalUiMessage: () => "failed", failureCodeNote: () => null };
    Object.assign(deps, win.PadiemChatMemoryModule.create(deps));
    deps.wireMemoryListeners();
    deps.wireMemoryReviewContract();
    await deps.loadApprovedMemoryDetail("editing", { editing: true });
    const list = elements.clawApprovedList;
    const form = list.querySelector(".claw-approved-edit");
    const name = form.querySelector(".claw-approved-edit-name");
    const note = form.querySelector(".claw-approved-edit-note");
    name.value = "draft";
    note.value = "unsaved";
    const restore = id => mod.restore({ type: "approved_memory", id });
    const rows = (...ids) => jsonResponse({ memories: ids.map(memory_id => ({ memory_id })) });
    await restore("one");
    assert.equal(list.hidden, false);
    assert.equal(list.querySelector(".claw-approved-edit"), form);
    note.value = "edited while waiting";
    await restore("two");
    assert.equal(reads.length, 1);
    reads[0](rows("one", "editing"));
    await tick();
    assert.deepEqual(cards(list).map(card => card.dataset.memoryId), ["one", "editing"]);
    assert.equal(reads.length, 2);
    reads[1](rows("two", "one", "editing"));
    await tick();
    assert.deepEqual(cards(list).map(card => card.dataset.memoryId), ["two", "one", "editing"]);
    assert.equal(list.querySelector(".claw-approved-edit"), form);
    assert.equal(list.querySelector(".claw-approved-edit-name"), name);
    assert.equal(list.querySelector(".claw-approved-edit-note"), note);
    assert.equal(name.value, "draft");
    assert.equal(note.value, "edited while waiting");
    await restore("three");
    reads[2](Promise.reject(new Error("offline")));
    await tick();
    assert.equal(elements.clawApprovedError.hidden, false);
    assert.equal(list.hidden, false);
    assert.equal(list.querySelector(".claw-approved-edit"), form);
    assert.equal(note.value, "edited while waiting");
    await restore("four");
    await restore("five");
    session.ownerKey = "second";
    win.dispatch("padiem:auth-state", { authenticated: true });
    reads[3](rows("four"));
    await tick();
    assert.equal(reads.length, 4);
    assert.equal(list.children.length, 0);
  }

  // 기대값: 복원에 성공한 종류의 목록만 갱신한다. 실패한 행은 남긴다.
  {
    let ok = true;
    const { win, elements, mod, api } = setup({
      fetchImpl: async () => jsonResponse({ restored: ok }, { ok, status: ok ? 200 : 503 }),
    });
    const calls = [];
    win.CustomEvent = class {
      constructor(type, options) { this.type = type; this.detail = options?.detail; }
    };
    win.dispatchEvent = event => win.dispatch(event.type, event.detail);
    win.addEventListener("padiem:trash-restored", ({ detail }) => {
      calls.push(detail.type === "project_file" ? detail.projectId : detail.type);
    });
    win.addEventListener("padiem:library-saved-open", () => calls.push("outputs"));
    win.addEventListener("padiem:account-skill-changed", () => calls.push("reference"));
    win.PadiemAccountSkills = { openLibrary: () => calls.push("library") };
    win.PadiemByokOneScreenHost = { refreshCustomStatus: () => calls.push("providers") };
    win.PadiemChatMemoryReview = { refreshAfterRestore: () => calls.push("memory") };
    elements.calendarView = { hidden: false };
    elements.calendarRefresh = { click: () => calls.push("calendar") };
    elements.utilPdfmdPanel = { refreshAfterRestore: type => calls.push("pdf:" + type) };
    const expected = {
      conversation: ["conversation"], project: ["project"], project_file: ["parent"],
      approved_memory: ["memory"], byok_key: ["providers"], saved_output: ["outputs"],
      calendar_appointment: ["calendar"], calendar_work_log: ["calendar"],
      document_convert_job: ["pdf:document_convert_job"], document_convert_item: ["pdf:document_convert_item"],
      meeting_record: ["meeting_record"], account_skill: ["reference", "library"],
    };
    const observed = {};
    for (const type of api.KINDS) {
      await mod.restore({type, id: "one", project_id: "parent"});
      observed[type] = calls.splice(0);
    }
    assert.deepEqual(observed, expected);
    elements.calendarView.hidden = true;
    await mod.restore({type: "calendar_work_log", id: "two"});
    ok = false;
    await mod.restore({type: "conversation", id: "three"});
    assert.deepEqual(calls, []);
    assert.equal(elements.trashError.hidden, false);
  }

  process.stdout.write("TRASH_SETTINGS_RUNTIME_CONTRACT=PASS\n");
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
