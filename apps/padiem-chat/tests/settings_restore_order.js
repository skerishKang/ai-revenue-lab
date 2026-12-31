// Run with the shared project DOM. The only network is the in-memory fixture below.
const scenario = process.argv[4];
const by = id => documentStub.getElementById(id);
const tick = () => new Promise(resolve => setImmediate(resolve));
const response = (body, status = 200) => ({ok: status < 400, status, json: async () => body});
const posts = [];
const unexpected = [];
const auth = {authenticated: true, project_files_ready: true, history_ready: true};
window.PadiemAuthSession = {get: () => auth};
window.dispatchEvent = windowEvents.dispatchEvent.bind(windowEvents);
window.CustomEvent = class extends Event {
  constructor(type, options) {
    super(type);
    this.detail = options.detail;
  }
};
function load(name) {
  const path = require("node:path").join(process.argv[3], name + ".js");
  vm.runInContext(fs.readFileSync(path, "utf8"), sandbox, {filename: name});
}
function settings(fetch) {
  documentStub.readyState = "loading";
  load("trash-settings");
  return window.PadiemTrashSettings.create({win: window, doc: documentStub, fetch});
}
function hold() {
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  return {pending, release};
}
function nodes(root, cls) {
  const children = root.children.flatMap(child => nodes(child, cls));
  return root.classList.contains(cls) ? [root, ...children] : children;
}
function rejectUnexpected(url) {
  unexpected.push(url);
  throw new Error("unexpected request");
}

async function conversions() {
  const jobs = scenario.startsWith("jobs");
  const switched = scenario.startsWith("switch");
  const error = scenario.endsWith("-error");
  const type = jobs ? "document_convert_job" : "document_convert_item";
  const base = "/api/document-conversions";
  const rows = [];
  const first = hold();
  const job = id => ({id, mode: "fast", status: "done", first_item_name: id + ".pdf", item_count: 1});
  let delayed = false;
  const panel = by("utilPdfmdPanel");
  const find = cls => nodes(panel, "pdfmd-" + cls);
  const names = () => find("item-title").map(node => node.textContent);
  const ids = () => find("history-item").map(node => node.dataset.jobId);
  const status = () => find("status").find(node => node.id === "pdfmdStatus").textContent;
  const create = documentStub.createElement;
  documentStub.createElement = tag => {
    const node = create(tag);
    node.style = {};
    node.insertBefore = (child, ref) => node.children.splice(node.children.indexOf(ref), 0, child);
    node.querySelectorAll = selector => nodes(node, selector.slice(1));
    return node;
  };
  window.fetch = async (url, init = {}) => {
    if (url === "/api/pc/pairings") return response({links: []});
    if (init.method === "POST") {
      posts.push(url);
      if (!url.endsWith("/restore")) return rejectUnexpected(url);
      const id = url.split("/").at(-2);
      rows.push(jobs ? job(id) : {id, job_id: "a", name: id + ".pdf", status: "queued"});
      return response(null, 204);
    }
    const history = url.startsWith(base + "?limit=");
    let body;
    if (history) {
      const list = jobs ? rows.slice() : [{...job("a"), item_count: rows.length}, job("b")];
      body = {jobs: list, new_work_enabled: true};
    } else if (url === base + "/a") {
      body = {items: rows.slice()};
    } else if (url === base + "/b") {
      body = {items: [{id: "b1", name: "b.pdf", status: "done"}]};
    } else return rejectUnexpected(url);
    if (!delayed && rows.length === 1 && (jobs ? history : url === base + "/a")) {
      delayed = true;
      await first.pending;
      if (error) return response({}, 503);
    }
    return response(body);
  };
  const trash = settings(window.fetch);
  for (const module of ["util-pdfmd-pages", "util-pdfmd-recovery", "util-pdfmd-trash", "util-pdfmd"]) load(module);
  window.initPdfMdUtility(panel, "open");
  await tick();
  assert.deepEqual(ids(), jobs ? [] : ["a", "b"]);
  assert.deepEqual(names(), []);
  const restore = id => trash.restore({type, id});
  await restore("one");
  await tick();
  assert.equal(delayed, true);
  if (switched) await find("history-item")[1].listeners.click[0]();
  else await restore("two");
  await tick();
  const expected = switched ? ["b.pdf"] : jobs ? ["one", "two"] : ["one.pdf", "two.pdf"];
  const displayed = () => jobs ? ids() : names();
  assert.deepEqual(displayed(), expected);
  const before = status();
  first.release();
  await tick();
  const prefix = jobs ? base : base + "/items";
  assert.deepEqual(posts, (switched ? ["one"] : ["one", "two"]).map(id => `${prefix}/${id}/restore`));
  assert.equal(rows.length, posts.length);
  // 기대값: 늦은 첫 조회로 두 번째 행이나 현재 작업, 개수, 안내가 바뀌지 않는다.
  assert.deepEqual(displayed(), expected);
  assert.equal(status(), before);
  assert.equal(find("history-summary")[0].textContent, "지난 기록 2건");
  if (!jobs && !switched) assert.match(find("history-meta")[0].textContent, /^2개 파일/);
  if (switched) assert.equal(find("history-item")[1].getAttribute("aria-current"), "true");
}

async function projects() {
  const list = scenario.startsWith("projects");
  const dialog = scenario.startsWith("dialog");
  const newerCount = scenario.startsWith("dialog-count-");
  const newerDialog = scenario.startsWith("files-dialog-");
  const denied = scenario.endsWith("-denied");
  const changed = scenario.endsWith("logout") || scenario.endsWith("owner");
  const read = list ? "/api/projects" : "/api/projects/a/files";
  const target = list ? {type: "project", id: "b"} : {type: "project_file", project_id: "a", id: "f4"};
  const records = [{id: "a", name: "A"}];
  const files = [1, 2, 3].map(i => ({id: "f" + i, name: i + ".txt"}));
  const oldFiles = files.slice();
  const first = hold();
  let ordinary;
  let delayed = false;
  const fetch = async (url, init = {}) => {
    if (init.method === "POST") {
      posts.push(url);
      if (list) records.push({id: "b", name: "B"});
      else files.push({id: "f4", name: "4.txt"});
      return response(null, 204);
    }
    if (!["/api/projects", "/api/projects/a/files"].includes(url)) return rejectUnexpected(url);
    const body = url === "/api/projects" ? {projects: records.slice()} : {files: files.slice()};
    if (ordinary && !posts.length && url === read) await ordinary.pending;
    if (posts.length && url === read && !delayed) {
      delayed = true;
      await first.pending;
      if (scenario.endsWith("-success")) return response({files: oldFiles});
      if (!changed) return response({}, denied ? 403 : 503);
    }
    return response(body);
  };
  const deps = {
    fetch, authState: auth, authViewEpoch: 1, projectsReady: false, selectedAttachments: [],
    resetConversationView() {}, idleNote: () => "", setNote() {}, sidebarActionIcon: () => makeElement("i"),
    uiT: (key, vars) => vars?.count == null ? key : key + ":" + vars.count,
    mappedUiError: message => new Error(message), safeLocalUiMessage: (_, fallback) => fallback,
    failureCodeNote: () => null,
  };
  const trash = settings(fetch);
  const mod = window.PadiemChatProjectModule.create(deps);
  mod.wireProjectListeners();
  assert.equal(await mod.loadProjects(), true);
  mod.selectProject(mod.projectById("a"));
  if (dialog) mod.openProjectDialog(deps.activeProject);
  await tick();
  const selection = () => [deps.activeProject?.id, deps.activeProjectFileCount,
    by("projectsList").querySelectorAll(".project-item").map(node => node.dataset.projectId)];
  assert.deepEqual(selection(), ["a", 3, ["a"]]);
  let previous;
  if (scenario === "projects-overlap") {
    ordinary = hold();
    previous = mod.loadProjects();
    assert.equal(by("projectsNavButton").disabled, true);
    assert.equal(by("projectsNavButton").getAttribute("aria-disabled"), "true");
    assert.equal(by("projectsBadge").textContent, "checking");
  }
  await trash.restore(target);
  assert.equal(delayed, true);
  if (newerCount) await mod.refreshActiveProjectFileCount();
  if (newerDialog) {
    mod.openProjectDialog(deps.activeProject);
    await tick();
  }
  if (newerCount || newerDialog) assert.equal(deps.activeProjectFileCount, 4);
  if (changed) {
    deps.authViewEpoch++;
    auth.authenticated = !scenario.endsWith("logout");
    mod.clearProjectsUI();
  }
  first.release();
  await tick();
  if (ordinary) {
    assert.equal(by("trashError").textContent, "project-refresh-failed");
    ordinary.release();
    assert.equal(await previous, false);
  }
  assert.equal(by("trashStatus").textContent, "trash-restored");
  assert.deepEqual(posts, [read + "/" + target.id + "/restore"]);
  if (newerCount || newerDialog) {
    // 늦게 도착한 성공·실패 모두 더 최근에 확인한 목록과 개수를 바꾸지 않는다.
    assert.deepEqual(selection(), ["a", 4, ["a"]]);
    assert.equal(by("activeProjectFiles").textContent, "project-files-count:4");
    assert.equal(by("projectFilesList").children.length, 4);
    assert.equal(by("projectFormError").hidden, true);
    for (const id of ["trashError", "projectsListNote"]) {
      assert.ok(by(id).hidden || !by(id).textContent);
    }
    return;
  }
  if (changed || (denied && list)) {
    assert.deepEqual(selection(), [undefined, 0, []]);
    return;
  }
  if (denied) {
    assert.equal(deps.activeProjectFileCount, 0);
    if (dialog) assert.equal(by("projectFilesList").children.length, 0);
    return;
  }
  // 기대값: 일시적인 조회 실패 뒤에도 기존 선택과 목록, 마지막 파일 수를 보존한다.
  assert.deepEqual(selection(), ["a", 3, ["a"]]);
  assert.equal(by("activeProjectFiles").textContent, "project-files-count:3");
  assert.equal(by("projectsNavButton").disabled, false);
  assert.equal(by("projectsNavButton").getAttribute("aria-disabled"), "false");
  assert.equal(by("projectsBadge").textContent, "1");
  assert.equal(by("trashError").hidden, false);
  assert.equal(by("trashError").textContent, "project-refresh-failed");
  const note = by(dialog ? "projectFormError" : "projectsListNote");
  assert.ok(!note.hidden && note.textContent);
  if (dialog) assert.equal(by("projectFilesList").children.length, 3);
  if (list) assert.equal(await mod.loadProjects(), true);
  else if (dialog) await mod.loadProjectFilesForDialog("a");
  else await mod.refreshActiveProjectFileCount();
  assert.deepEqual(selection(), list ? ["a", 3, ["a", "b"]] : ["a", 4, ["a"]]);
  assert.equal(by("activeProjectFiles").textContent, "project-files-count:" + (list ? 3 : 4));
  if (dialog) assert.equal(by("projectFilesList").children.length, 4);
  assert.equal(note.hidden, true);
  assert.equal(posts.length, 1);
}

const timeout = setTimeout(() => { throw new Error("restore check timed out"); }, 5000);
const run = /^(jobs|items|switch)/.test(scenario) ? conversions : projects;
run().then(() => {
  assert.deepEqual(unexpected, []);
  process.stdout.write(scenario + " passed\n");
}).catch(error => {
  console.error(error);
  process.exitCode = 1;
}).finally(() => clearTimeout(timeout));
