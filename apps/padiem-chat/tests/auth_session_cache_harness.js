// #9565 PR1 harness for the shared auth/status read (auth-session.js), run by
// node from pytest. A minimal window and a scripted fetch: the shared reader is
// exercised for real. The contract — one network read for overlapping boot
// reads, a 2s shared window, and a session write (logout/login) or a 401
// never serving a stale cached answer.
//
//   node tests/auth_session_cache_harness.js <static-dir> [scenario]
//
// #9565 3단계 scenarios (early_*) run auth-preread.js first, the way index.html does: the request
// leaves at load, before any reader exists, and the first shared read takes it over.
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
function makeWorld(options = {}) {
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
  const world = { sandbox, calls: [], inits: [], serverState: SIGNED_IN, replyStatus: 200, failNext: 0, delayMs: 0 };
  sandbox.fetch = (url, init) => {
    world.calls.push(url);
    world.inits.push(init);
    if (world.failNext > 0) {
      world.failNext -= 1;
      return Promise.reject(new TypeError("network down"));
    }
    const body = world.replyStatus === 401 ? null : world.serverState;
    const answer = { ok: world.replyStatus === 200, status: world.replyStatus, json: async () => body };
    return world.delayMs ? new Promise((done) => setTimeout(() => done(answer), world.delayMs)) : Promise.resolve(answer);
  };
  vm.createContext(sandbox);
  if (options.configure) options.configure(world);
  if (options.preread) vm.runInContext(fs.readFileSync(path.join(STATIC, "auth-preread.js"), "utf8"), sandbox);
  vm.runInContext(fs.readFileSync(path.join(STATIC, "auth-session.js"), "utf8"), sandbox);
  world.reader = sandbox.PadiemAuthStatusRead;
  world.settle = async () => { for (let i = 0; i < 8; i += 1) await Promise.resolve(); };
  return world;
}

const unhandled = [];
process.on("unhandledRejection", (reason) => unhandled.push(String(reason)));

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
  // --- #9565 3단계: 첫 인증 확인을 head에서 미리 보낸다 ---
  async early_takeover(world, check) {
    // 읽는 쪽이 없는 로드 시점에 요청이 먼저 나가 있고, 첫 fresh 읽기가 그 요청을 이어받는다.
    const { reader, calls } = world;
    const atLoad = calls.length;
    const first = await reader.read({ fresh: true });
    await world.settle();
    const afterFirst = calls.length;
    const second = await reader.read({ fresh: true });
    check(atLoad === 1 && afterFirst === 1 && first.ok === true && first.data.authenticated === true
      && calls.length === 2 && second.data.authenticated === true,
    `atLoad=${atLoad} afterFirst=${afterFirst} calls=${calls.length}`);
  },
  async early_shape(world, check) {
    // 미리 보낸 요청의 주소·헤더·캐시 모드는 공용 읽기가 직접 보내는 요청과 같다.
    const plain = makeWorld();
    await plain.reader.read({ fresh: true });
    const sent = world.inits[0];
    const own = plain.inits[0];
    check(world.calls[0] === "/api/auth/status" && plain.calls[0] === world.calls[0]
      && sent.cache === own.cache && JSON.stringify(sent.headers) === JSON.stringify(own.headers)
      && Object.keys(sent).sort().join() === Object.keys(own).sort().join(),
    `early=${JSON.stringify(sent)} own=${JSON.stringify(own)}`);
  },
  async early_shared(world, check) {
    // 이어받은 읽기가 진행 중인 동안의 다른 읽기는 그 요청을 같이 쓴다(요청 1회).
    const { reader, calls } = world;
    world.delayMs = 0;
    const [a, b] = await Promise.all([reader.read({ fresh: true }), reader.read()]);
    await world.settle();
    const third = await reader.read();
    check(calls.length === 1 && a === b && third.data.authenticated === true, `calls=${calls.length}`);
  },
  async early_slow(world, check) {
    // 느린 응답: 읽는 쪽이 나중에 와도 같은 요청의 답을 받는다(요청 1회).
    const { reader, calls } = world;
    const answer = await reader.read({ fresh: true });
    check(calls.length === 1 && answer.ok === true && answer.data.session_state === "signed_in", `calls=${calls.length}`);
  },
  async early_failure(world, check) {
    // 요청이 답 없이 끝나면 첫 읽기는 실패를 그대로 받고, 앱의 재시도(fresh)는 새 요청을 보낸다.
    const { reader, calls } = world;
    let failed = "";
    try { await reader.read({ fresh: true }); } catch (error) { failed = String(error.message); }
    await world.settle();
    const retry = await reader.read({ fresh: true });
    check(failed === "network down" && calls.length === 2 && retry.ok === true && retry.data.authenticated === true
      && unhandled.length === 0,
    `failed=${failed} calls=${calls.length} unhandled=${unhandled.length}`);
  },
  async early_unclaimed_failure(world, check) {
    // 아무도 이어받지 않은 실패는 처리 안 된 거절이 되지 않는다.
    await world.settle();
    await new Promise((done) => setTimeout(done, 20));
    check(world.calls.length === 1 && unhandled.length === 0, `calls=${world.calls.length} unhandled=${unhandled.length}`);
  },
  async early_not_ok(world, check) {
    // 비정상 응답(503)은 답으로 돌려주고, 앱의 재시도는 새 요청을 보낸다. 캐시에 묶어 두지 않는다.
    const { reader, calls } = world;
    const down = await reader.read({ fresh: true });
    world.replyStatus = 200;
    const retry = await reader.read({ fresh: true });
    check(down.ok === false && down.status === 503 && calls.length === 2 && retry.ok === true, `calls=${calls.length}`);
  },
  async early_script_after_reader(world, check) {
    // 느린 망에서 async 스크립트가 공용 읽기보다 늦게 실행돼도 같은 요청이 두 번 나가지 않는다.
    const { reader, calls, sandbox } = world;
    const answer = await reader.read({ fresh: true });
    vm.runInContext(fs.readFileSync(path.join(STATIC, "auth-preread.js"), "utf8"), sandbox);
    await world.settle();
    const next = sandbox.PadiemAuthPreread.take();
    check(calls.length === 1 && answer.ok === true && next === null, `calls=${calls.length} next=${next}`);
  },
  async early_absent(world, check) {
    // 미리 보내는 스크립트가 없으면 공용 읽기가 원래대로 읽는다.
    const { reader, calls } = world;
    const atLoad = calls.length;
    const answer = await reader.read({ fresh: true });
    check(atLoad === 0 && calls.length === 1 && answer.data.authenticated === true, `atLoad=${atLoad} calls=${calls.length}`);
  },
  async boot_shared_retry(world, check) {
    // 부팅 비행: 선행 요청의 실패를 두 호출자가 나눠 쓰고 재시도는 비행 안에서 한 번만 탄다.
    const { reader, calls } = world;
    const [a, b] = await Promise.all([reader.readBoot({ fresh: true }), reader.readBoot()]);
    const third = await reader.readBoot();
    check(calls.length === 2 && a === b && a === third && a.data.authenticated === true
      && unhandled.length === 0,
    `calls=${calls.length} auth=${a.data && a.data.authenticated} unhandled=${unhandled.length}`);
  },
  async boot_shared_failure(world, check) {
    // 부팅 비행이 모두 실패하면 같은 실패를 나눠 쓰고, pageshow 뒤의 읽기는 새 비행으로 다시 묻는다.
    const { reader, calls, sandbox } = world;
    const settled = await Promise.allSettled([reader.readBoot({ fresh: true }), reader.readBoot()]);
    const afterFirst = calls.length;
    let sharedFailed = "";
    try { await reader.readBoot(); } catch (error) { sharedFailed = String(error.message); }
    const afterShared = calls.length;
    sandbox.dispatchEvent({ type: "pageshow" });
    let freshFailed = "";
    try { await reader.readBoot(); } catch (error) { freshFailed = String(error.message); }
    check(settled.every((row) => row.status === "rejected")
      && afterFirst === 2 && sharedFailed === "network down" && afterShared === 2
      && freshFailed === "network down" && calls.length === 4,
    `afterFirst=${afterFirst} afterShared=${afterShared} calls=${calls.length} shared=${sharedFailed} fresh=${freshFailed}`);
  },
};

const worldOptions = {
  early_takeover: { preread: true },
  early_shape: { preread: true },
  early_shared: { preread: true },
  early_slow: { preread: true, configure: (world) => { world.delayMs = 40; } },
  early_script_after_reader: {},
  early_failure: { preread: true, configure: (world) => { world.failNext = 1; } },
  early_unclaimed_failure: { preread: true, configure: (world) => { world.failNext = 1; } },
  early_not_ok: { preread: true, configure: (world) => { world.replyStatus = 503; } },
  boot_shared_retry: { preread: true, configure: (world) => { world.failNext = 1; } },
  boot_shared_failure: { preread: true, configure: (world) => { world.failNext = 10; } },
};

(async () => {
  const results = [];
  const names = Object.keys(scenarios).filter((name) => only === "all" || only === name);
  for (const name of names) {
    unhandled.length = 0;
    const world = makeWorld(worldOptions[name] || {});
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
