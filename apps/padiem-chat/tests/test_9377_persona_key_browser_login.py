"""#9377 키 파일로 브라우저 프로필에 로그인시키는 도구.

가짜 사이트(로컬 서버: 키 로그인 경로가 쿠키를 준다)로 로그인됨 / 이미 로그인 / 다른 계정이면 멈춤 /
401 / 429 / 사이트 오류를 보고, 키가 명령줄 인자·출력·로그·임시 파일 어디에도 남지 않음을 본다.
"""
import http.client
import json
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
ACCOUNTS = {KEY_A: "a@example.test", KEY_B: "b@example.test"}
SECRETS = ("a@example.test", "b@example.test")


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
        if self.server.mode == "broken":
            return self._send(500, {})
        who = self._who()
        user = {"email": who, "name": "n", "picture": ""} if who else None
        self._send(200, {"ready": True, "authenticated": bool(who), "user": user})

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        data = json.loads(self.rfile.read(size) or b"{}")
        self.server.seen.append(data)
        if self.server.mode == "limited":
            return self._send(429, {"error": {"code": "persona_key_rate_limited"}})
        if self.server.mode == "broken":
            return self._send(502, {})
        email = ACCOUNTS.get(data.get("key"))
        if email is None:
            return self._send(401, {"error": {"code": "persona_key_invalid"}})
        self._send(200, {"ok": True}, cookie="sess=" + email + "; Path=/; HttpOnly")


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


def _run(site, key, tmp_path, driver=None, marker=None):
    key_file = tmp_path / "k.key"
    key_file.write_text(key + "\n")
    if marker:
        tool.write_marker(str(key_file), marker)
    origin = f"http://127.0.0.1:{site.server_port}"
    driver = driver or HttpDriver(site.server_port)
    result = tool.login(driver, key=key, key_file=str(key_file), origin=origin, site=tool.SITES["chat"])
    return result, driver, key_file, origin


def test_logs_in_and_browser_receives_the_cookie(site, tmp_path):
    result, driver, key_file, origin = _run(site, KEY_A, tmp_path)
    assert result == tool.LOGGED_IN
    assert driver.cookie == "sess=a@example.test"       # 쿠키는 서버 응답으로만 생겼다
    assert site.seen == [{"key": KEY_A}]
    # 표식에는 이메일이 아니라 해시만 있다
    mark = tool.read_marker(str(key_file))
    assert mark and "@" not in mark and len(mark) == 64


def test_second_run_is_already_logged_in_and_sends_no_key(site, tmp_path):
    first, driver, key_file, origin = _run(site, KEY_A, tmp_path)
    assert first == tool.LOGGED_IN
    site.seen.clear()
    again = tool.login(driver, key=KEY_A, key_file=str(key_file), origin=origin,
                       site=tool.SITES["chat"])
    assert again == tool.ALREADY
    assert site.seen == []


def test_other_account_stops_without_overwriting(site, tmp_path):
    first, driver, key_file, origin = _run(site, KEY_A, tmp_path)
    key_b = tmp_path / "b.key"
    key_b.write_text(KEY_B + "\n")
    tool.write_marker(str(key_b), "0" * 64)               # B 의 표식은 다른 계정
    site.seen.clear()
    result = tool.login(driver, key=KEY_B, key_file=str(key_b), origin=origin,
                        site=tool.SITES["chat"])
    assert result == tool.OTHER_ACCOUNT
    assert driver.cookie == "sess=a@example.test"         # 덮어쓰지 않았다
    assert site.seen == []


def test_logged_in_without_marker_is_treated_as_other_account(site, tmp_path):
    result, *_ = _run(site, KEY_A, tmp_path, driver=HttpDriver(site.server_port, "sess=a@example.test"))
    assert result == tool.OTHER_ACCOUNT


def test_refused_blocked_and_site_error(site, tmp_path):
    assert _run(site, BAD, tmp_path)[0] == tool.REFUSED
    site.mode = "limited"
    assert _run(site, KEY_A, tmp_path)[0] == tool.BLOCKED
    site.mode = "broken"
    assert _run(site, KEY_A, tmp_path)[0] == tool.SITE_ERROR
    assert tool.EXIT[tool.REFUSED] == 1 and tool.EXIT[tool.BLOCKED] == 2


def test_cli_output_is_one_line_with_no_key_or_email(site, tmp_path, capsys, monkeypatch):
    key_file = tmp_path / "k.key"
    key_file.write_text(KEY_A + "\n")
    drivers = []
    monkeypatch.setattr(tool, "EgoDriver", lambda space: drivers.append(HttpDriver(site.server_port)) or drivers[-1])
    code = tool.main(["--key-file", str(key_file), "--site-url", f"http://127.0.0.1:{site.server_port}",
                      "--space", "persona-chat-sample", "--driver", "ego"])
    out = capsys.readouterr()
    assert code == 0
    assert out.out == "persona-login: 로그인됨\n" and out.err == ""
    assert KEY_A not in out.out + out.err
    assert not any(s in out.out + out.err for s in SECRETS)
    assert [p.name for p in tmp_path.iterdir()] == ["k.key", "k.key.account"]


def test_driver_failure_prints_only_site_error(tmp_path, capsys):
    key_file = tmp_path / "k.key"
    key_file.write_text(KEY_A + "\n")
    code = tool.main(["--key-file", str(key_file), "--site-url", "http://127.0.0.1:9",
                      "--space", "persona-chat-sample", "--driver", "ego"])
    out = capsys.readouterr()
    assert code == 3 and out.out == "persona-login: 사이트 오류\n" and out.err == ""


def test_bad_input_is_refused_without_echoing_the_key(tmp_path, capsys):
    key_file = tmp_path / "k.key"
    key_file.write_text("two words\n")
    assert tool.main(["--key-file", str(key_file), "--site-url", "https://chat.example.test",
                      "--space", "persona-chat-sample", "--driver", "ego"]) == 64
    assert "two" not in capsys.readouterr().out
    key_file.write_text(KEY_A)
    assert tool.main(["--key-file", str(key_file), "--site-url", "http://chat.example.test",
                      "--space", "persona-chat-sample", "--driver", "ego"]) == 64
    assert tool.main(["--key-file", str(key_file), "--site-url", "https://chat.example.test",
                      "--space", "bad space;rm", "--driver", "ego"]) == 64
    assert tool.main(["--key-file", str(tmp_path / "missing"), "--site-url", "https://x.test",
                      "--space", "s", "--driver", "ego"]) == 64


def test_ego_driver_never_puts_the_key_on_the_command_line(site, tmp_path):
    """가짜 ego 명령: 받은 인자를 모두 기록하고, 표준입력의 스크립트로만 요청을 보낸다."""
    fake = tmp_path / "fake_ego.py"
    argv_log = tmp_path / "argv.log"
    jar = tmp_path / "jar.txt"
    fake.write_text(textwrap.dedent(f'''
        import http.client, json, re, sys
        open({str(argv_log)!r}, "a").write(" ".join(sys.argv[1:]) + "\\n")
        if "eval" in sys.argv:
            js = sys.stdin.read()
            path = json.loads(re.search(r'fetch\\(("[^"]*")', js).group(1))
            method = json.loads(re.search(r'method:("[^"]*")', js).group(1))
            m = re.search(r'body:("(?:[^"\\\\]|\\\\.)*")', js)
            body = json.loads(m.group(1)) if m else None
            try:
                cookie = open({str(jar)!r}).read()
            except OSError:
                cookie = ""
            c = http.client.HTTPConnection("127.0.0.1", {site.server_port})
            c.request(method, path, body, {{"Cookie": cookie, "Content-Type": "application/json"}})
            r = c.getresponse(); raw = r.read()
            sc = r.getheader("Set-Cookie")
            if sc:
                open({str(jar)!r}, "w").write(sc.split(";")[0])
            print(json.dumps(json.dumps({{"s": r.status, "j": json.loads(raw or b"null")}})))
    '''))
    driver = tool.EgoDriver("persona-chat-sample", command=[sys.executable, str(fake)])
    key_file = tmp_path / "k.key"
    key_file.write_text(KEY_A + "\n")
    origin = f"http://127.0.0.1:{site.server_port}"
    assert tool.login(driver, key=KEY_A, key_file=str(key_file), origin=origin,
                      site=tool.SITES["chat"]) == tool.LOGGED_IN
    assert tool.login(driver, key=KEY_A, key_file=str(key_file), origin=origin,
                      site=tool.SITES["chat"]) == tool.ALREADY
    argv = argv_log.read_text()
    assert "--space persona-chat-sample" in argv and KEY_A not in argv
    assert site.seen == [{"key": KEY_A}]


def test_page_script_carries_the_key_as_data_not_markup():
    js = tool.fetch_script("POST", "/api/auth/persona-key", {"key": KEY_A})
    assert "same-origin" in js and "persona-key" in js
    assert tool.fetch_script("GET", "/api/auth/status", None).count("body:") == 0
