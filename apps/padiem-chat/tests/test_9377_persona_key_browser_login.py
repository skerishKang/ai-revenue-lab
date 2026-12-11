"""#9377 키 파일로 브라우저 프로필에 로그인시키는 도구.

가짜 사이트(로컬 서버: 키 로그인 경로가 쿠키를 준다)로 로그인됨 / 이미 로그인 / 다른 계정이면 멈춤 /
401 / 429 / 사이트 오류를 보고, 키가 명령줄 인자·출력·로그·임시 파일 어디에도 남지 않음을 본다.
"""
import http.client
import json
import os
import re
import sys
import textwrap
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import persona_key_browser_login as tool  # noqa: E402

KEY_A = "pak_" + "A" * 43
KEY_B = "pak_" + "B" * 43
BAD = "pak_" + "Z" * 43
ID_A, ID_B = "pkey_" + "a" * 32, "pkey_" + "b" * 32
KEYS = {KEY_A: ID_A, KEY_B: ID_B}
MAIL = "someone@example.test"


class Fake(BaseHTTPRequestHandler):
    mode = "ok"                      # ok | limited | broken

    def log_message(self, *a):
        pass

    def _send(self, status, body, cookie=None):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(raw)

    def _who(self):
        m = re.search(r"sess=([^;]+)", self.headers.get("Cookie", ""))
        return m.group(1) if m else None

    def do_GET(self):
        if self.path == "/logout":
            return self._send(200, {"ok": True}, cookie="sess=; Path=/; Max-Age=0")
        if self.server.mode == "broken":
            return self._send(500, {})
        who = self._who()
        body = {"ready": True, "authenticated": bool(who),
                "user": {"email": MAIL, "name": "n", "picture": ""} if who else None}
        if who and who.startswith("pkey_"):
            body["persona_key_id"] = who          # 키 세션일 때만
        self._send(200, body)

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        data = json.loads(self.rfile.read(size) or b"{}")
        self.server.seen.append(data)
        if self.server.mode == "limited":
            return self._send(429, {"error": {"code": "persona_key_rate_limited"}})
        if self.server.mode == "broken":
            return self._send(502, {})
        key_id = KEYS.get(data.get("key"))
        if key_id is None:
            return self._send(401, {"error": {"code": "persona_key_invalid"}})
        self._send(200, {"ok": True}, cookie="sess=" + key_id + "; Path=/; HttpOnly")


@pytest.fixture()
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    server.mode, server.seen = "ok", []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


class HttpDriver:
    """브라우저 대역: 쿠키를 서버가 준 대로만 들고 같은 출처로 요청한다."""

    def __init__(self, port, cookie=None):
        self.port, self.cookie = port, cookie

    def open(self, url):
        pass

    def fetch(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        headers = {"Content-Type": "application/json"}
        if self.cookie:
            headers["Cookie"] = self.cookie
        conn.request(method, path, json.dumps(body) if body is not None else None, headers)
        resp = conn.getresponse()
        raw = resp.read()
        set_cookie = resp.getheader("Set-Cookie")
        if set_cookie:
            self.cookie = set_cookie.split(";")[0]
        conn.close()
        return resp.status, json.loads(raw or b"null")

    def close(self):
        pass


def _run(site, key, tmp_path, driver=None, key_id=None, name="k"):
    key_file = tmp_path / (name + ".key")
    key_file.write_text(key + "\n")
    if key_id:
        (tmp_path / (name + ".key.id")).write_text(key_id + "\n")
    origin = f"http://127.0.0.1:{site.server_port}"
    driver = driver or HttpDriver(site.server_port)
    result = tool.login(driver, key=key, key_file=str(key_file), origin=origin, site=tool.SITES["chat"])
    return result, driver, key_file, origin


def test_logs_in_and_browser_receives_the_cookie(site, tmp_path):
    result, driver, key_file, origin = _run(site, KEY_A, tmp_path, key_id=ID_A)
    assert result == tool.LOGGED_IN
    assert driver.cookie == "sess=" + ID_A              # 쿠키는 서버 응답으로만 생겼다
    assert site.seen == [{"key": KEY_A}]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["k.key", "k.key.id"]   # 해시 파일 없음


def test_same_key_again_is_already_logged_in_and_sends_no_key(site, tmp_path):
    first, driver, key_file, origin = _run(site, KEY_A, tmp_path, key_id=ID_A)
    assert first == tool.LOGGED_IN
    site.seen.clear()
    again = tool.login(driver, key=KEY_A, key_file=str(key_file), origin=origin,
                       site=tool.SITES["chat"])
    assert again == tool.ALREADY
    assert site.seen == []


def test_another_key_session_stops_without_overwriting(site, tmp_path):
    first, driver, key_file, origin = _run(site, KEY_A, tmp_path, key_id=ID_A)
    site.seen.clear()
    result, _, _, _ = _run(site, KEY_B, tmp_path, driver=driver, key_id=ID_B, name="b")
    assert result == tool.OTHER_ACCOUNT
    assert driver.cookie == "sess=" + ID_A              # 덮어쓰지 않았다
    assert site.seen == []


def test_password_login_stops_like_before(site, tmp_path):
    driver = HttpDriver(site.server_port, "sess=password-login")   # 키 세션 표시가 없는 로그인
    result, driver, *_ = _run(site, KEY_A, tmp_path, driver=driver, key_id=ID_A)
    assert result == tool.OTHER_ACCOUNT and driver.cookie == "sess=password-login"
    assert site.seen == []


def test_key_session_without_a_key_id_file_is_not_provably_the_same(site, tmp_path):
    driver = HttpDriver(site.server_port, "sess=" + ID_A)
    result, *_ = _run(site, KEY_A, tmp_path, driver=driver)       # .id 파일 없음
    assert result == tool.OTHER_ACCOUNT


def test_refused_blocked_and_site_error(site, tmp_path):
    assert _run(site, BAD, tmp_path)[0] == tool.REFUSED
    site.mode = "limited"
    assert _run(site, KEY_A, tmp_path)[0] == tool.BLOCKED
    site.mode = "broken"
    assert _run(site, KEY_A, tmp_path)[0] == tool.SITE_ERROR
    assert tool.EXIT[tool.REFUSED] == 1 and tool.EXIT[tool.BLOCKED] == 2


class BrokenDriver:
    def open(self, url):
        pass

    def fetch(self, *a, **k):
        raise RuntimeError("secret " + KEY_A)

    def close(self):
        pass


def _main(args, monkeypatch, driver):
    monkeypatch.setattr(tool, "EgoDriver", lambda space, origin, close_space=False: driver)
    return tool.main(args)


def test_cli_output_is_one_line_with_no_key_or_email(site, tmp_path, capsys, monkeypatch):
    key_file = tmp_path / "k.key"
    key_file.write_text(KEY_A + "\n")
    code = _main(["--key-file", str(key_file), "--site-url", f"http://127.0.0.1:{site.server_port}",
                  "--space", "persona-chat-sample", "--driver", "ego"], monkeypatch,
                 HttpDriver(site.server_port))
    out = capsys.readouterr()
    assert code == 0
    assert out.out == "persona-login: 로그인됨\n" and out.err == ""
    assert KEY_A not in out.out + out.err and MAIL not in out.out + out.err
    assert [p.name for p in tmp_path.iterdir()] == ["k.key"]


def test_driver_failure_prints_only_site_error(tmp_path, capsys, monkeypatch):
    key_file = tmp_path / "k.key"
    key_file.write_text(KEY_A + "\n")
    code = _main(["--key-file", str(key_file), "--site-url", "http://127.0.0.1:9",
                  "--space", "persona-chat-sample", "--driver", "ego"], monkeypatch, BrokenDriver())
    out = capsys.readouterr()
    assert code == 3 and out.out == "persona-login: 사이트 오류\n" and out.err == ""


def test_bad_input_is_refused_without_echoing_the_key(tmp_path, capsys):
    key_file = tmp_path / "k.key"
    key_file.write_text("two words\n")
    base = ["--site-url", "https://chat.example.test", "--space", "persona-chat-sample", "--driver", "ego"]
    assert tool.main(["--key-file", str(key_file), *base]) == 64
    assert "two" not in capsys.readouterr().out
    key_file.write_text(KEY_A)
    assert tool.main(["--key-file", str(key_file), "--site-url", "http://chat.example.test",
                      "--space", "persona-chat-sample", "--driver", "ego"]) == 64
    assert tool.main(["--key-file", str(key_file), "--site-url", "https://chat.example.test",
                      "--space", "bad space;rm", "--driver", "ego"]) == 64
    assert tool.main(["--key-file", str(tmp_path / "missing"), *base]) == 64


def test_ego_driver_runs_the_script_on_stdin_and_never_puts_the_key_on_the_command_line(site, tmp_path):
    """가짜 ego 명령: 받은 인자를 기록하고, 표준입력으로 받은 스크립트의 요청만 사이트로 보낸다."""
    fake = tmp_path / "fake_ego.py"
    argv_log = tmp_path / "argv.log"
    jar = tmp_path / "jar.txt"
    fake.write_text(textwrap.dedent(f'''
        import http.client, json, re, sys
        open({str(argv_log)!r}, "a").write(" ".join(sys.argv[1:]) + "\\n")
        js = sys.stdin.read()
        req = json.loads(re.search(r"REQ = (.*?);\\n", js).group(1))
        out = {{"s": 0, "j": None}}
        if req:
            try:
                cookie = open({str(jar)!r}).read()
            except OSError:
                cookie = ""
            c = http.client.HTTPConnection("127.0.0.1", {site.server_port})
            body = None if req["body"] is None else json.dumps(req["body"])
            c.request(req["method"], req["path"], body,
                      {{"Cookie": cookie, "Content-Type": "application/json"}})
            r = c.getresponse(); raw = r.read()
            if r.getheader("Set-Cookie"):
                open({str(jar)!r}, "w").write(r.getheader("Set-Cookie").split(";")[0])
            out = {{"s": r.status, "j": json.loads(raw or b"null")}}
        print("noise line")
        print("PERSONA_LOGIN_RESULT " + json.dumps(out), file=sys.stderr)
    '''))
    origin = f"http://127.0.0.1:{site.server_port}"
    driver = tool.EgoDriver("persona-chat-sample", origin, command=[sys.executable, str(fake)])
    key_file = tmp_path / "k.key"
    key_file.write_text(KEY_A + "\n")
    (tmp_path / "k.key.id").write_text(ID_A + "\n")
    args = dict(key=KEY_A, key_file=str(key_file), origin=origin, site=tool.SITES["chat"])
    assert tool.login(driver, **args) == tool.LOGGED_IN
    assert tool.login(driver, **args) == tool.ALREADY
    argv = argv_log.read_text()
    assert "nodejs" in argv and KEY_A not in argv and "persona-chat-sample" not in argv
    assert site.seen == [{"key": KEY_A}]


def test_ego_script_touches_only_the_named_space_and_keeps_it_unless_told(tmp_path):
    js = tool.ego_script("persona-chat-sample", "https://chat.example.test",
                         {"method": "GET", "path": "/api/auth/status", "body": None}, '"all"')
    assert js.count("persona-chat-sample") == 1 and 'keep: "all"' in js
    assert "keep: []" in tool.ego_script("s", "https://x.test", None, "[]")


def test_ego_is_found_on_path_first_then_newest_default_install(tmp_path, monkeypatch):
    app = tmp_path / "Citro Labs" / "ego lite" / "Application"
    for version in ("0.6.4.9", "0.6.4.28", "0.6.10.1"):
        (app / version).mkdir(parents=True)
        (app / version / tool.EGO_EXE).write_text("")
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.setattr(tool.shutil, "which", lambda name: None)
    assert Path(tool.find_ego()).parent.name == "0.6.10.1"
    monkeypatch.setattr(tool.shutil, "which", lambda name: "/on/path/ego-browser")
    assert tool.find_ego() == "/on/path/ego-browser"
    monkeypatch.setattr(tool.shutil, "which", lambda name: None)
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "nowhere"))
    assert tool.find_ego() is None


def test_page_script_carries_the_key_as_data_not_markup():
    js = tool.fetch_script("POST", "/api/auth/persona-key", {"key": KEY_A})
    assert "same-origin" in js and "persona-key" in js
    assert tool.fetch_script("GET", "/api/auth/status", None).count("body:") == 0


@pytest.mark.skipif(not os.environ.get("PERSONA_LOGIN_REAL_EGO"), reason="실제 ego 확인용(선택)")
def test_real_ego_logs_in_is_already_and_refused(site, tmp_path, capsys):
    """실제 ego 로 시험용 Space 하나만 쓰고 끝에 닫는다. persona-* Space 는 건드리지 않는다."""
    space = "test-persona-login-a"
    url = f"http://127.0.0.1:{site.server_port}"

    def go(key, **extra):
        key_file = tmp_path / "real.key"
        key_file.write_text(key + "\n")
        (tmp_path / "real.key.id").write_text(KEYS.get(key, ID_A) + "\n")
        argv = ["--key-file", str(key_file), "--site-url", url, "--space", space, "--driver", "ego"]
        code = tool.main(argv + extra.get("flags", []))
        return code, capsys.readouterr().out

    cleaner = tool.EgoDriver(space, url, close_space=True)
    try:
        cleaner.fetch("GET", "/logout")                    # 앞선 시험이 남긴 쿠키를 지운다
        assert go(KEY_A) == (0, "persona-login: 로그인됨\n")
        assert go(KEY_A) == (0, "persona-login: 이미 로그인\n")
        assert go(KEY_B) == (4, "persona-login: 다른 계정(멈춤)\n")   # 표식이 B 인 키로는 A 세션을 덮지 않는다
        # (같은 상태에서 B 키 파일의 .id 는 B, 사이트가 들고 있는 것은 A)
        cleaner.fetch("GET", "/logout")
        assert go(BAD) == (1, "persona-login: 키 거절(401)\n")
    finally:
        cleaner.fetch("GET", "/logout")
        cleaner.close()



def test_storage_state_mode_exports_working_session_without_key(site, tmp_path, capsys):
    import json
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

    key_file = tmp_path / "persona.key"
    key_file.write_text(KEY_A)
    target = tmp_path / "state.json"
    origin = f"http://127.0.0.1:{site.server_port}"
    assert tool.main(["--key-file", str(key_file), "--origin", origin, "--out", str(target)]) == 0
    assert KEY_A not in target.read_text()
    assert KEY_A not in capsys.readouterr().out
    state = json.loads(target.read_text())
    assert state["cookies"] and state["origins"] == []
    with sync_playwright() as pw:
        ctx = pw.request.new_context(base_url=origin, storage_state=str(target))
        try:
            assert ctx.get("/api/auth/status").json()["authenticated"] is True
        finally:
            ctx.dispose()


def test_storage_state_failure_does_not_overwrite_existing_output(site, tmp_path, capsys):
    pytest.importorskip("playwright.sync_api")
    key_file = tmp_path / "persona.key"
    key_file.write_text(BAD)
    target = tmp_path / "state.json"
    target.write_text("previous")
    origin = f"http://127.0.0.1:{site.server_port}"
    assert tool.main(["--key-file", str(key_file), "--origin", origin, "--out", str(target)]) == 1
    assert target.read_text() == "previous"
    assert BAD not in capsys.readouterr().out
    assert tool.main(["--key-file", str(key_file), "--origin", origin, "--out", str(key_file)]) == 64
    assert key_file.read_text() == BAD


class BookAIDriver:
    """#9374: 북AI 의 모양 — 세션 확인은 /auth/session, 키 세션만 persona_key_id 를 알려 준다."""

    def __init__(self, *, central=False):
        self.session = {"authenticated": True, "account_id": "sub_central_fixture"} if central else None
        self.posts = []

    def open(self, url):
        pass

    def fetch(self, method, path, body=None):
        if (method, path) == ("GET", "/auth/session"):
            return 200, self.session or {"authenticated": False, "account_id": None}
        assert (method, path) == ("POST", "/api/auth/persona-key"), (method, path)
        self.posts.append(body)
        if body != {"key": KEY_A}:
            return 401, {"error": {"code": "persona_key_invalid"}}
        self.session = {"authenticated": True, "account_id": "sub_persona_fixture", "persona_key_id": ID_A}
        return 200, {"ok": True}

    def close(self):
        pass


def test_bookai_site_logs_in_then_is_already_logged_in_and_stops_on_another_login(tmp_path):
    assert tool.SITES["bookai"]["status_path"] == "/auth/session"
    key_file = tmp_path / "k.key"
    key_file.write_text(KEY_A + "\n")
    (tmp_path / "k.key.id").write_text(ID_A + "\n")
    args = dict(key=KEY_A, key_file=str(key_file), origin="https://bookai.example.test",
                site=tool.SITES["bookai"])
    driver = BookAIDriver()
    assert tool.login(driver, **args) == tool.LOGGED_IN
    assert tool.login(driver, **args) == tool.ALREADY and driver.posts == [{"key": KEY_A}]
    central = BookAIDriver(central=True)
    assert tool.login(central, **args) == tool.OTHER_ACCOUNT and central.posts == []
    assert tool.login(BookAIDriver(), **{**args, "key": BAD}) == tool.REFUSED
