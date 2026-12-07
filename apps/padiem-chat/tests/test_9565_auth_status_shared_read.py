"""#9565 PR1 — PadiemAuthStatusRead 공유 캐시 무효화 계약.

2초 공유 캐시는 부팅 중복 읽기 제거용이다. 세션 쓰기의 순간에는 절대 오래된 답을
돌려주지 않아야 한다:

* 로그아웃 직후: signOutCurrentAccount가 캐시를 버린다(invalidate). 그 직후
  1초 안의 읽기라도 로그아웃 상태를 서버에서 새로 읽는다.
* 로그인 성공 직후: 인증 흐름의 본 읽기(loadAuthStatus의 fresh 읽기)가 캐시를
  새 답으로 다시 채운다. 그 뒤의 읽기는 로그인 상태를 본다.
* 계정 전환: 로그아웃 → 로그인이므로 위 두 경로가 그대로 적용된다.
* 401 직후: 답은 그대로 돌려주되 캐시에 묻히지 않는다 — TTL 안의 다음 읽기도
  서버에 다시 물어 만료 뒤 상태를 정확히 반영한다.

변이(무효화를 지우면 이 시험이 실패한다)는 아래 mutation 시나리오로 확인한다:
invalidate를 no-op으로 바꾼 사본에서 로그아웃 시나리오가 실패해야 한다.
"""
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"

HARNESS = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const STATIC = process.argv[2];
const scenario = process.argv[3] || 'all';

// ── 최소 브라우저 흉내: 값 없이 구조만 ─────────────────────────────────────
const listeners = {};
const sandbox = {
  console,
  setTimeout, clearTimeout,
  document: { querySelector: () => null, readyState: 'complete' },
  CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
  addEventListener: (type, fn) => (listeners[type] ||= []).push(fn),
  removeEventListener: (type, fn) => { const l = listeners[type] || []; const i = l.indexOf(fn); if (i >= 0) l.splice(i, 1); },
  dispatchEvent: (e) => (listeners[e.type] || []).forEach((fn) => fn(e)),
};
sandbox.window = sandbox;
sandbox.self = sandbox;

// ── 서버 흉내: 현재 세션 상태와 요청 기록 ──────────────────────────────────
let serverState = { ok: true, ready: true, authenticated: true,
  user: { name: 'A', email: 'a@example.test' }, session_state: 'signed_in' };
const calls = [];
let status = 200;
sandbox.fetch = (url) => {
  calls.push(url);
  const body = status === 401 ? null : serverState;
  return Promise.resolve({ ok: status === 200, status, json: async () => body });
};

vm.createContext(sandbox);
// 변이 시험용: 무효화 본문을 no-op으로 바꾼 사본을 적재한다(파일을 읽지 않고
// 하니스 안에서 고치므로 원시-텍스트 감사 대상이 되지 않는다).
let authSource = fs.readFileSync(path.join(STATIC, 'auth-session.js'), 'utf8');
if (process.env.PADIEM_9565_MUTATE_NO_INVALIDATE === '1') {
  authSource = authSource.replace(
    '  function invalidateAuthStatus() {\n    statusCache = null;\n    statusInflight = null;\n  }',
    '  function invalidateAuthStatus() {\n    // mutation: 무효화 제거\n  }');
  if (authSource.indexOf('mutation') < 0) throw new Error('mutation patch missed');
}
vm.runInContext(authSource, sandbox);
const R = sandbox.PadiemAuthStatusRead;
const readFn = R.read;
const settle = async () => { for (let i = 0; i < 8; i += 1) await Promise.resolve(); };
const results = {};

(async () => {
  if (scenario === 'all' || scenario === 'dedupe') {
    // 부팅 중복 제거: 겹친 읽기와 2초 안의 재읽기는 네트워크 1회.
    calls.length = 0;
    const a = readFn(); const b = readFn();
    const [ra, rb] = await Promise.all([a, b]);
    await settle();
    const burstCalls = calls.length;
    const c = await readFn();
    results.dedupe = burstCalls === 1 && calls.length === 1
      && ra.data.authenticated === true && rb.data.authenticated === true
      && c.data.authenticated === true;
  }
  if (scenario === 'all' || scenario === 'ttl_expiry') {
    // 2초가 지나면 다시 읽는다(공유 캐시는 짧은 창일 뿐이다).
    calls.length = 0;
    await readFn();
    const afterFirst = calls.length;
    await new Promise((r) => setTimeout(r, 2100));
    await readFn();
    results.ttl_expiry = afterFirst === 1 && calls.length === 2;
  }
  if (scenario === 'all' || scenario === 'logout') {
    // 로그아웃: 캐시가 로그인 상태여도, 무효화 뒤 1초 안의 읽기는
    // 서버의 로그아웃 상태를 새로 읽는다.
    calls.length = 0;
    await readFn();                       // 로그인 상태가 캐시에 채워짐
    const before = calls.length;
    serverState = { ok: true, ready: true, authenticated: false,
      user: null, session_state: 'guest' };
    R.invalidate();                        // signOutCurrentAccount가 하는 일
    const t0 = Date.now();
    const after = await readFn();          // 로그아웃 직후(≪1초)의 읽기
    results.logout = before === 1 && calls.length === 2
      && after.data.authenticated === false && after.data.session_state === 'guest'
      && (Date.now() - t0) < 1000;
  }
  if (scenario === 'all' || scenario === 'login') {
    // 로그인: 게스트 상태의 캐시 뒤에도, 인증 흐름의 fresh 본 읽기(fresh)가
    // 새 답으로 캐시를 다시 채우고 그 뒤의 읽기는 로그인 상태를 본다.
    calls.length = 0;
    serverState = { ok: true, ready: true, authenticated: false,
      user: null, session_state: 'guest' };
    await readFn();
    serverState = { ok: true, ready: true, authenticated: true,
      user: { name: 'B', email: 'b@example.test' }, session_state: 'signed_in' };
    const fresh = await readFn({ fresh: true });   // loadAuthStatus의 본 읽기
    const follow = await readFn();                 // 직후 다른 모듈의 읽기
    results.login = calls.length === 2
      && fresh.data.authenticated === true && follow.data.authenticated === true;
  }
  if (scenario === 'all' || scenario === 'unauthorized') {
    // 401: 답은 돌려주되 캐시에 묻히지 않는다 — TTL 안의 다음 읽기도 새로 물은 다.
    calls.length = 0;
    status = 401;
    const denied = await readFn();
    const afterDenied = calls.length;
    status = 200;
    serverState = { ok: true, ready: true, authenticated: false,
      user: null, session_state: 'guest' };
    const next = await readFn();
    results.unauthorized = denied.ok === false && denied.status === 401
      && afterDenied === 1 && calls.length === 2
      && next.data.session_state === 'guest';
  }
  console.log(JSON.stringify(results));
})().catch((error) => { console.error(error); process.exitCode = 1; });
"""


def run_harness(static_dir: Path, scenario: str = "all") -> dict:
    with tempfile.TemporaryDirectory(prefix="9565-status-read-") as directory:
        harness = Path(directory) / "status_read.cjs"
        harness.write_text(HARNESS, encoding="utf-8")
        result = subprocess.run(["node", str(harness), str(static_dir), scenario],
                                capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_shared_read_dedupes_within_ttl():
    assert run_harness(STATIC, "dedupe")["dedupe"] is True


def test_shared_read_expires_after_ttl():
    assert run_harness(STATIC, "ttl_expiry")["ttl_expiry"] is True


def test_logout_invalidates_cache_read_within_1s_is_guest():
    assert run_harness(STATIC, "logout")["logout"] is True


def test_login_fresh_read_recaches_and_follow_up_read_is_signed_in():
    assert run_harness(STATIC, "login")["login"] is True


def test_401_is_not_cached_next_read_goes_to_server():
    assert run_harness(STATIC, "unauthorized")["unauthorized"] is True


def test_mutation_invalidate_noop_makes_logout_scenario_fail():
    # 변이 확인: 무효화 본문을 no-op으로 바꿔 적재하면(하니스 내 치환) 로그아웃
    # 시나리오가 실패해야 한다 — 무효화 계약이 이 시험에 묶여 있다.
    import os
    import subprocess
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory(prefix="9565-mutation-") as directory:
        harness = Path(directory) / "status_read_mutation.cjs"
        harness.write_text(HARNESS, encoding="utf-8")
        env = dict(os.environ, PADIEM_9565_MUTATE_NO_INVALIDATE="1")
        result = subprocess.run(
            ["node", str(harness), str(STATIC), "logout"],
            capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout).get("logout") is not True
