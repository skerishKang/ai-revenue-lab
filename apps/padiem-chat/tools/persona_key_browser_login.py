#!/usr/bin/env python3
"""Log an AI-customer browser profile in with a persona key file (#9377, #9374).

Run by the persona round runner once at the start of a round. It opens the site in the
persona's browser profile and sends `POST <login_path>` {"key"} from inside a page of
that origin, so the browser itself receives the ordinary session cookie. No cookie is ever
built outside the browser.

    python tools/persona_key_browser_login.py --key-file <file> --site-url https://chat.padiem.net \
        --space persona-<product>-<name>                 # ego browser (default when installed)
    python tools/persona_key_browser_login.py --key-file <file> --site-url <url> \
        --profile-dir <dir> --driver playwright          # persistent Playwright profile

The key is read from the file only (never from argv: the process list would show it) and is
handed to the browser through stdin / the automation channel, never through a temp file.
The only output is one line: `persona-login: <result>`. Nothing else is printed or logged:
no key, cookie value or e-mail. Exit code: 0 logged in / already logged in, 1 key refused,
2 temporarily blocked, 3 site error, 4 another account is logged in (stopped, nothing
overwritten), 64 bad input.

Per-site differences are one line in SITES (paths and where the account shows in the status
reply); another site adds a line and passes --site <name>.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

# One line per site. login_path: POST {"key"}; status_path: GET, tells who is logged in;
# who_field: dotted path of the field in the status reply that identifies the account.
SITES = {
    "chat": {"login_path": "/api/auth/persona-key", "status_path": "/api/auth/status",
             "who_field": "user.email"},
}

LOGGED_IN = "로그인됨"
ALREADY = "이미 로그인"
REFUSED = "키 거절(401)"
BLOCKED = "잠시 막힘(429)"
SITE_ERROR = "사이트 오류"
OTHER_ACCOUNT = "다른 계정(멈춤)"
EXIT = {LOGGED_IN: 0, ALREADY: 0, REFUSED: 1, BLOCKED: 2, SITE_ERROR: 3, OTHER_ACCOUNT: 4}

_SPACE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_KEY_RE = re.compile(r"^[!-~]{8,256}$")          # one printable token, no whitespace

# The ego browser command. Kept in one place: only these two argument lists name its CLI.
EGO_COMMAND = "ego-browser"
EGO_OPEN = ("--space", "{space}", "open", "{url}")
EGO_EVAL = ("--space", "{space}", "eval", "-")    # script on stdin, JSON on stdout


class InputError(Exception):
    pass


def read_key(path: str) -> str:
    try:
        text = Path(path).read_text(encoding="ascii")
    except Exception:
        raise InputError("키 파일을 읽을 수 없다") from None
    key = text.strip()
    if _KEY_RE.fullmatch(key) is None:
        raise InputError("키 파일 모양이 틀리다")
    return key


def check_site_url(url: str) -> str:
    parts = urlsplit(url)
    local = parts.hostname in ("127.0.0.1", "localhost")
    if parts.scheme not in ("https", "http") or not parts.hostname or parts.username \
            or (parts.scheme == "http" and not local):
        raise InputError("사이트 주소는 https 주소여야 한다")
    return f"{parts.scheme}://{parts.netloc}"


def _dig(data, dotted: str):
    for name in dotted.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(name)
    return data


def who(site: dict, origin: str, status_json) -> str | None:
    """Fingerprint of the logged-in account (hash, so no e-mail is ever stored or shown)."""
    if not isinstance(status_json, dict) or status_json.get("authenticated") is not True:
        return None
    value = _dig(status_json, site["who_field"])
    if not isinstance(value, str) or not value:
        return None
    return hashlib.sha256((origin + "|" + value).encode("utf-8")).hexdigest()


def fetch_script(method: str, path: str, body) -> str:
    """Page-side JS: one same-origin fetch; returns JSON {s: status, j: body}."""
    return (
        "(async()=>{try{const r=await fetch(" + json.dumps(path) + ",{method:" + json.dumps(method)
        + ",credentials:'same-origin',headers:{'content-type':'application/json',"
        "'accept':'application/json'}"
        + (",body:" + json.dumps(json.dumps(body)) if body is not None else "")
        + "});let j=null;try{j=await r.json()}catch(e){}"
        "return JSON.stringify({s:r.status,j:j})}catch(e){return JSON.stringify({s:0,j:null})}})()"
    )


class EgoDriver:
    def __init__(self, space: str, command: str = EGO_COMMAND):
        if _SPACE_RE.fullmatch(space or "") is None:
            raise InputError("Space 이름이 틀리다")
        self.space = space
        self.command = [command] if isinstance(command, str) else list(command)

    def _argv(self, template) -> list[str]:
        return [*self.command, *(a.replace("{space}", self.space) for a in template)]

    def _run(self, template, *, url=None, stdin=None) -> str:
        argv = [a.replace("{url}", url) if url else a for a in self._argv(template)]
        done = subprocess.run(argv, input=stdin, text=True, encoding="utf-8",
                              capture_output=True, timeout=60)  # tier-limit-keep: 3 ego 명령이 응답하지 않을 때 회차가 멈추지 않게 하는 상한
        if done.returncode != 0:
            raise RuntimeError("driver")
        return done.stdout

    def open(self, url: str) -> None:
        self._run(EGO_OPEN, url=url)

    def fetch(self, method: str, path: str, body=None):
        out = self._run(EGO_EVAL, stdin=fetch_script(method, path, body))
        parsed = json.loads(out.strip().splitlines()[-1])
        if isinstance(parsed, str):               # the CLI may hand back the JSON as a string
            parsed = json.loads(parsed)
        return parsed["s"], parsed["j"]

    def close(self) -> None:
        pass


class PlaywrightDriver:
    def __init__(self, profile_dir: str, headed: bool = False):
        if not profile_dir:
            raise InputError("--profile-dir 가 필요하다")
        from playwright.sync_api import sync_playwright   # imported only when used
        self._pw = sync_playwright().start()
        self._ctx = self._pw.chromium.launch_persistent_context(profile_dir, headless=not headed)
        self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()

    def open(self, url: str) -> None:
        self._page.goto(url, wait_until="domcontentloaded", timeout=60000)  # tier-limit-keep: 3 브라우저 페이지 로딩 상한

    def fetch(self, method: str, path: str, body=None):
        out = self._page.evaluate(fetch_script(method, path, body))
        parsed = json.loads(out)
        return parsed["s"], parsed["j"]

    def close(self) -> None:
        try:
            self._ctx.close()
            self._pw.stop()
        except Exception:
            pass


def marker_path(key_file: str) -> Path:
    return Path(key_file + ".account")


def read_marker(key_file: str) -> str | None:
    try:
        return marker_path(key_file).read_text(encoding="ascii").strip() or None
    except Exception:
        return None


def write_marker(key_file: str, fingerprint: str) -> None:
    fd = os.open(str(marker_path(key_file)), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(fingerprint + "\n")


def login(driver, *, key: str, key_file: str, origin: str, site: dict) -> str:
    """Returns one of the result labels. Never raises, never prints."""
    try:
        driver.open(origin + "/")
        status, body = driver.fetch("GET", site["status_path"])
        if status != 200:
            return SITE_ERROR
        current = who(site, origin, body)
        if current is not None:
            return ALREADY if current == read_marker(key_file) else OTHER_ACCOUNT
        status, _ = driver.fetch("POST", site["login_path"], {"key": key})
        if status == 401:
            return REFUSED
        if status == 429:
            return BLOCKED
        if status != 200:
            return SITE_ERROR
        status, body = driver.fetch("GET", site["status_path"])
        current = who(site, origin, body) if status == 200 else None
        if current is None:
            return SITE_ERROR
        write_marker(key_file, current)
        return LOGGED_IN
    except Exception:
        return SITE_ERROR


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--key-file", required=True)
    parser.add_argument("--site-url", required=True)
    parser.add_argument("--site", default="chat", choices=sorted(SITES))
    parser.add_argument("--space", default="")
    parser.add_argument("--profile-dir", default="")
    parser.add_argument("--driver", default="auto", choices=("auto", "ego", "playwright"))
    parser.add_argument("--headed", action="store_true")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return 64
    driver = None
    try:
        key = read_key(args.key_file)
        origin = check_site_url(args.site_url)
        kind = args.driver
        if kind == "auto":
            kind = "ego" if args.space and shutil.which(EGO_COMMAND) else "playwright"
        driver = EgoDriver(args.space) if kind == "ego" else PlaywrightDriver(
            args.profile_dir, args.headed)
    except InputError as exc:
        print("persona-login: 입력 오류 - " + str(exc))
        return 64
    except Exception:
        print("persona-login: " + SITE_ERROR)
        return EXIT[SITE_ERROR]
    try:
        result = login(driver, key=key, key_file=args.key_file, origin=origin,
                       site=SITES[args.site])
    finally:
        driver.close()
    print("persona-login: " + result)
    return EXIT[result]


if __name__ == "__main__":
    raise SystemExit(main())
