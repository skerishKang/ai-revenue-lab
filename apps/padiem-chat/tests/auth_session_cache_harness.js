// #9565 PR1 harness for the shared auth/status read (auth-session.js), run by
// node from pytest. A minimal window and a scripted fetch: the shared reader is
// exercised for real. The contract — one network read for overlapping boot
// reads, a 2s shared window, and a session write (logout/login) or a 401
// never serving a stale cached answer.
//
//   node tests/auth_session_cache_harness.js <static-dir> [scenario]
//
// Scenario markers: AUTH_STATUS_READ_CACHE_<NAME> PASS|FAIL, summary
// AUTH_STATUS_READ_CACHE=PASS|FAIL. Every scenario runs in its own fresh
// sandbox. No raw-text assertions against the static file: every check
// observes behaviour (call counts and answered state).
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const STATIC = process.argv[2];
const only = process.argv[3] || "all";

const SIGNED_IN = { ok: true, ready: true, authenticated: true,
  user: { name: "A", email: "a@example.test" }, session_state: "signed_in" };
const GUEST = { ok: true, ready: true, authenticated: false,
  user: null, session_state: "guest" };

// One fresh sandbox + fake server per scenario, so no scenario inherits
// another's cache or call log.
function makeWorld() {
  const listeners = {};
  const sandbox = {
    console,
    setTimeout, clearTimeout,
    document: { querySelector: () => null, readyState: "complete" },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
    addEventListener: (type, fn) => (listeners[type] ||= []).push(fn),
    removeEventListener: (type, fn) => { const list = listeners[type] || []; const at = list.indexOf(fn); if (at >= 0) list.splice(at, 1); },
    dispatchEvent: (event) => (listeners[event.type] || []).forEach((fn) => fn(event)),
  };
  sandbox.window = sandbox;
  sandbox.self = sandbox;
  const world = { sandbox, calls: [], serverState: SIGNED_IN, replyStatus: 200 };
  sandbox.fetch = (url) => {
    world.calls.push(url);
    const body = world.replyStatus === 401 ? null : world.serverState;
    return Promise.resolve({ ok: world.replyStatus === 200, status: world.replyStatus, json: async () => body });
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(path.join(STATIC, "auth-session.js"), "utf8"), sandbox);
  world.reader = sandbox.PadiemAuthStatusRead;
  world.settle = async () => { for (let i = 0; i < 8; i += 1) await Promise.resolve(); };
  return world;
}

const scenarios = {
  async dedupe(world, check) {
    const { reader, calls } = world;
    const first = reader.read(); const second = reader.read();
    const [a, b] = await Promise.all([first, second]);
    await world.settle();
    const burstCalls = calls.length;
    const third = await reader.read();
    check(burstCalls === 1 && calls.length === 1
      && a.data.authenticated === true && b.data.authenticated === true
      && third.data.authenticated === true,
      `calls=${calls.length} burst=${burstCalls}`);
  },
  async ttl_expiry(world, check) {
    const { reader, calls } = world;
    await reader.read();
    const afterFirst = calls.length;
    await new Promise((done) => setTimeout(done, 2100));
    await reader.read();
    check(afterFirst === 1 && calls.length === 2,
      `afterFirst=${afterFirst} calls=${calls.length}`);
  },
  async logout(world, check) {
    // 로그아웃 직후: 캐시가 로그인 상태여도, 무효화 뒤 1초 안의 읽기는
    // 서버의 로그아웃 상태를 새로 읻는다.
    const { reader, calls } = world;
    await reader.read();
    const before = calls.length;
    world.serverState = GUEST;
    reader.invalidate();
    const started = Date.now();
    const after = await reader.read();
    check(before === 1 && calls.length === 2
      && after.data.authenticated === false && after.data.session_state === "guest"
      && (Date.now() - started) < 1000,
      `before=${before} calls=${calls.length} state=${after.data.session_state}`);
  },
  async login(world, check) {
    // 로그인 직후: 인증 흐름의 fresh 본 읽기가 캐시를 새 답으로 채우고,
    // 그 뒤의 읽기는 로그인 상태를 본다(계정 전환은 로그아웃→로그인).
    const { reader, calls } = world;
    world.serverState = GUEST;
    await reader.read();
    world.serverState = SIGNED_IN;
    const fresh = await reader.read({ fresh: true });
    const follow = await reader.read();
    check(calls.length === 2
      && fresh.data.authenticated === true && follow.data.authenticated === true,
      `calls=${calls.length} fresh=${fresh.data.authenticated}`);
  },
  async unauthorized(world, check) {
    // 401: 답은 그대로 돌려주되 캐시에 묻히지 않는다 — TTL 안의 다음 읽기도
    // 서버에 다시 물어 만료 뒤 상태를 정확히 반영한다.
    const { reader, calls } = world;
    world.replyStatus = 401;
    const denied = await reader.read();
    const afterDenied = calls.length;
    world.replyStatus = 200;
    world.serverState = GUEST;
    const next = await reader.read();
    check(denied.ok === false && denied.status === 401
      && afterDenied === 1 && calls.length === 2
      && next.data.session_state === "guest",
      `afterDenied=${afterDenied} calls=${calls.length}`);
  },
};

(async () => {
  const results = [];
  const names = Object.keys(scenarios).filter((name) => only === "all" || only === name);
  for (const name of names) {
    const world = makeWorld();
    const check = (ok, detail) => results.push({ name, ok: !!ok, detail: ok ? "" : detail });
    try {
      await scenarios[name](world, check);
    } catch (error) {
      check(false, String(error).slice(0, 160));
    }
  }
  const failures = results.filter((row) => !row.ok);
  for (const row of results) {
    console.log(`AUTH_STATUS_READ_CACHE_${row.name.toUpperCase()} ${row.ok ? "PASS" : "FAIL " + row.detail}`);
  }
  console.log(failures.length ? "AUTH_STATUS_READ_CACHE=FAIL" : "AUTH_STATUS_READ_CACHE=PASS");
  process.exitCode = failures.length ? 1 : 0;
})().catch((error) => { console.error(error); process.exitCode = 1; });
