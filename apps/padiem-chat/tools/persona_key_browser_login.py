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
Which key a logged-in browser holds is known from the site (the status reply names the key
id on a key session); the key id of this key file is the one `persona_key_issue.py` wrote
next to it (<file>.id). The only output is one line: `persona-login: <result>`. Nothing
else is printed or logged: no key, cookie value or e-mail. Exit code: 0 logged in / already
logged in, 1 key refused, 2 temporarily blocked, 3 site error, 4 another login is present
(stopped, nothing overwritten), 64 bad input.

    python tools/persona_key_browser_login.py --key-file <file> --origin <url> --out <storage-state.json>
        # fresh Playwright session; output outside repository

Per-site differences are one line in SITES; another site adds a line and passes --site <name>.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

# One line per site. login_path: POST {"key"}; status_path: GET, tells whether the browser is
# logged in; key_id_field: field of the status reply that names the key of a key session.
SITES = {
    "chat": {"login_path": "/api/auth/persona-key", "status_path": "/api/auth/status",
             "key_id_field": "persona_key_id"},
    # #9374: BookAI answers the same login and names the key of a key session on its session check.
    "bookai": {"login_path": "/api/auth/persona-key", "status_path": "/auth/session",
               "key_id_field": "persona_key_id"},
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
_KEY_ID_RE = re.compile(r"^pkey_[0-9a-f]{32}$")
_RESULT_PREFIX = "PERSONA_LOGIN_RESULT "

EGO_EXE = "ego-browser.exe" if os.name == "nt" else "ego-browser"


class InputError(Exception):
    pass


def find_ego() -> str | None:
    """PATH first, then the default install folder (newest version folder)."""
    found = shutil.which("ego-browser")
    if found:
        return found
    base = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Citro Labs" / "ego lite" / "Application"
    try:
        versions = [p for p in base.iterdir() if (p / EGO_EXE).is_file()]
    except OSError:
        return None

    def order(path: Path):
        return tuple(int(n) if n.isdigit() else 0 for n in re.split(r"[.\-]", path.name))
    return str(max(versions, key=order) / EGO_EXE) if versions else None


def read_key(path: str) -> str:
    try:
        text = Path(path).read_text(encoding="ascii")
    except Exception:
        raise InputError("키 파일을 읽을 수 없다") from None
    key = text.strip()
    if _KEY_RE.fullmatch(key) is None:
        raise InputError("키 파일 모양이 틀리다")
    return key


def read_key_id(key_file: str) -> str | None:
    """Key id written next to the key file by the issue tool; None when absent."""
    try:
        text = Path(key_file + ".id").read_text(encoding="ascii").strip()
    except Exception:
        return None
    return text if _KEY_ID_RE.fullmatch(text) else None


def check_site_url(url: str) -> str:
    parts = urlsplit(url)
    local = parts.hostname in ("127.0.0.1", "localhost")
    if parts.scheme not in ("https", "http") or not parts.hostname or parts.username \
            or (parts.scheme == "http" and not local):
        raise InputError("사이트 주소는 https 주소여야 한다")
    return f"{parts.scheme}://{parts.netloc}"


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


def ego_script(space: str, origin: str, request, finish: str) -> str:
    """Script for `ego-browser nodejs` (read from stdin). Touches only the named space."""
    req = json.dumps(request) if request is not None else "null"
    return f"""
const NAME = {json.dumps(space)}, ORIGIN = {json.dumps(origin)}, REQ = {req};
const entry = (await listTaskSpaces()).find((s) => s.name === NAME);
const task = !entry ? await taskSpace(NAME)
  : entry.ownership === "user" ? await claimTaskSpace(entry.id)
  : entry.ownership === "agentDelegatedToUser" ? await takeOverTaskSpace(entry.id)
  : await taskSpace(entry.id);
let result = {{ s: 0, j: null }};
try {{
  if (REQ) {{
    const page = (await task.pages())[0] ?? (await task.adopt((await task.tabs())[0].page));
    if (!(await page.url()).startsWith(ORIGIN + "/")) await page.goto(ORIGIN + "/");
    const r = await page.fetch(REQ.path, {{ method: REQ.method, credentials: "same-origin",
      headers: {{ "content-type": "application/json", accept: "application/json" }},
      body: REQ.body === null ? undefined : JSON.stringify(REQ.body) }});
    let j = null;
    try {{ j = JSON.parse(r.body); }} catch (e) {{}}
    result = {{ s: r.status, j }};
  }}
}} finally {{
  await task.finish({{ keep: {finish} }});
}}
console.log({json.dumps(_RESULT_PREFIX)} + JSON.stringify(result));
"""


class EgoDriver:
    """Drives one named ego Space through `ego-browser nodejs` (script on stdin)."""

    def __init__(self, space: str, origin: str, command=None, close_space: bool = False):
        if _SPACE_RE.fullmatch(space or "") is None:
            raise InputError("Space 이름이 틀리다")
        exe = command or find_ego()
        if not exe:
            raise InputError("ego 를 찾을 수 없다")
        self.space, self.origin, self.close_space = space, origin, close_space
        self.command = [exe] if isinstance(exe, str) else list(exe)

    def _run(self, script: str):
        done = subprocess.run([*self.command, "nodejs"], input=script, text=True, encoding="utf-8",
                              capture_output=True, timeout=120)  # tier-limit-keep: 3 ego 명령이 응답하지 않을 때 회차가 멈추지 않게 하는 상한
        if done.returncode != 0:
            raise RuntimeError("driver")
        for line in reversed((done.stdout + "\n" + done.stderr).splitlines()):   # ego prints on stderr when piped
            if line.startswith(_RESULT_PREFIX):
                parsed = json.loads(line[len(_RESULT_PREFIX):])
                return parsed["s"], parsed["j"]
        raise RuntimeError("driver")

    def open(self, url: str) -> None:
        pass                                  # the page is opened by the first fetch

    def fetch(self, method: str, path: str, body=None):
        request = {"method": method, "path": path, "body": body}
        return self._run(ego_script(self.space, self.origin, request, '"all"'))

    def close(self) -> None:
        if self.close_space:
            try:
                self._run(ego_script(self.space, self.origin, None, "[]"))
            except Exception:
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


def login(driver, *, key: str, key_file: str, origin: str, site: dict) -> str:
    """Returns one of the result labels. Never raises, never prints."""
    try:
        driver.open(origin + "/")
        status, body = driver.fetch("GET", site["status_path"])
        if status != 200 or not isinstance(body, dict):
            return SITE_ERROR
        if body.get("authenticated") is True:
            held = body.get(site["key_id_field"])
            mine = read_key_id(key_file)
            # Same key → nothing to do. A password login, another key, or a key whose id
            # file is missing is not provably this account: stop, overwrite nothing.
            return ALREADY if mine is not None and held == mine else OTHER_ACCOUNT
        status, _ = driver.fetch("POST", site["login_path"], {"key": key})
        if status == 401:
            return REFUSED
        if status == 429:
            return BLOCKED
        if status != 200:
            return SITE_ERROR
        status, body = driver.fetch("GET", site["status_path"])
        if status != 200 or not isinstance(body, dict) or body.get("authenticated") is not True:
            return SITE_ERROR
        return LOGGED_IN
    except Exception:
        return SITE_ERROR


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--key-file", required=True)
    parser.add_argument("--site-url", "--origin", dest="site_url", required=True)
    parser.add_argument("--out", help="Write a fresh Playwright storageState outside the repository")
    parser.add_argument("--site", default="chat", choices=sorted(SITES))
    parser.add_argument("--space", default="")
    parser.add_argument("--profile-dir", default="")
    parser.add_argument("--driver", default="auto", choices=("auto", "ego", "playwright"))
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--close-space", action="store_true",
                        help="close the ego Space at the end (test spaces only)")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return 64
    driver = None
    state_path = None
    try:
        key = read_key(args.key_file)
        origin = check_site_url(args.site_url)
        if args.out:
            from persona_key_storage_state import StorageStateDriver, output_path
            if args.space or args.profile_dir or args.headed or args.close_space or args.driver == "ego":
                raise InputError("storage state and persistent profile options cannot be combined")
            state_path = output_path(args.key_file, args.out)
            if state_path is None:
                raise InputError("storage state must be outside the repository and distinct from key files")
            driver = StorageStateDriver(origin)
        else:
            kind = args.driver
            if kind == "auto":
                kind = "ego" if args.space and find_ego() else "playwright"
            driver = EgoDriver(args.space, origin, close_space=args.close_space) if kind == "ego" \
                else PlaywrightDriver(args.profile_dir, args.headed)
    except InputError as exc:
        print("persona-login: 입력 오류 - " + str(exc))
        return 64
    except Exception:
        print("persona-login: " + SITE_ERROR)
        return EXIT[SITE_ERROR]
    try:
        result = login(driver, key=key, key_file=args.key_file, origin=origin,
                       site=SITES[args.site])
        if state_path is not None and result in (LOGGED_IN, ALREADY):
            driver.save(state_path)
    except Exception:
        result = SITE_ERROR
    finally:
        driver.close()
    print("persona-login: " + result)
    return EXIT[result]


if __name__ == "__main__":
    raise SystemExit(main())
