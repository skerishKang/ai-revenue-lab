#!/usr/bin/env python3
"""Post-deploy check of the public Chat origin, run from a GitHub-hosted runner.

The operational canaries run on a self-hosted runner. While that host is off,
this check covers what the public https origin can prove on its own, without
signing in. The signed-in answer check stays with the deploy script's required
AI check and the daily persona use.

Rules kept here (pinned by .github/tests/test_hosted_post_deploy_check.py):

- Every request goes through GuardedOpener. The (method, origin, path) must
  match REQUEST_PLAN (GET and OPTIONS only), a FORBIDDEN_PATH_PREFIXES path
  (admin, billing, PC commands, settings and keys) is refused before any byte
  is sent, requests are paced MIN_INTERVAL_SECONDS apart and capped at
  MAX_REQUESTS, and a redirect is never followed.
- The first FAIL stops the remaining checks.
- Output is fixed text, HTTP statuses, safe error codes and asset stamp
  prefixes. No response body, cookie, token or credential is printed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

CHAT_ORIGIN = "https://chat.padiem.net"
FILES_ORIGIN = "https://files.padiem.net"
MCP_ALIAS = "postdeploy"
MCP_METADATA_PATH = "/.well-known/oauth-protected-resource/api/mcp/" + MCP_ALIAS
MCP_ALIAS_PATH = "/api/mcp/" + MCP_ALIAS
MCP_NESTED_PATH = MCP_ALIAS_PATH + "/not-an-alias"
TUS_PATH = "/api/chat/attachments/tus"
CONVERSATIONS_PATH = "/api/conversations"
USER_AGENT = "PADIEM-hosted-post-deploy-check/1.0"
MIN_INTERVAL_SECONDS = 1.0
MAX_REQUESTS = 40
REQUEST_TIMEOUT_SECONDS = 25
BODY_CAP_BYTES = 2_000_000

PASS = "PASS"
FAIL = "FAIL"
SKIP = "SKIP"

#: Every request the guarded transport may send: (method, origin, path regex).
REQUEST_PLAN = (
    ("GET", CHAT_ORIGIN, r"/"),
    ("GET", CHAT_ORIGIN, r"/health"),
    ("GET", CHAT_ORIGIN, r"/privacy"),
    ("GET", CHAT_ORIGIN, r"/api/auth/status"),
    ("GET", CHAT_ORIGIN, re.escape(CONVERSATIONS_PATH)),
    ("GET", CHAT_ORIGIN, re.escape(MCP_METADATA_PATH)),
    ("GET", CHAT_ORIGIN, re.escape(MCP_ALIAS_PATH)),
    ("GET", CHAT_ORIGIN, re.escape(MCP_NESTED_PATH)),
    ("OPTIONS", CHAT_ORIGIN, re.escape(TUS_PATH)),
    ("GET", FILES_ORIGIN, r"/health"),
)

#: Never requested, whatever the plan says: admin, billing, PC commands,
#: account settings and keys. A match is a path equal to the prefix or under it.
FORBIDDEN_PATH_PREFIXES = (
    "/admin",
    "/api/admin",
    "/api/b66/admin",
    "/api/ops",
    "/api/billing",
    "/api/payment",
    "/api/payments",
    "/api/checkout",
    "/api/subscription",
    "/api/pc",
    "/api/claw",
    "/api/b66/pc-quote",
    "/api/account",
    "/api/settings",
    "/api/byok",
    "/api/chat/custom",
)

_TAG_REFERENCE = re.compile(r"""<(?:script|link)\b[^>]*?\b(?:src|href)=(["'])([^"']+?)\1""", re.I)
_NON_LOCAL = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//|#)", re.I)
_STAMP_VALUE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_SHA = re.compile(r"[0-9a-f]{40}")
_SAFE_CODE = re.compile(r"[a-z][a-z0-9_]{0,80}")


class PlanViolation(RuntimeError):
    """A request outside REQUEST_PLAN, on a forbidden path, or past the cap."""


class CheckFailure(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def is_forbidden(path: str) -> bool:
    return any(path == prefix or path.startswith(prefix + "/") for prefix in FORBIDDEN_PATH_PREFIXES)


def plan_allows(method: str, url: str) -> bool:
    parts = urlsplit(url)
    if parts.username or parts.password or parts.query or parts.fragment:
        return False
    origin = f"{parts.scheme}://{parts.netloc}"
    path = parts.path or "/"
    if is_forbidden(path):
        return False
    return any(
        method == planned_method and origin == planned_origin and re.fullmatch(pattern, path)
        for planned_method, planned_origin, pattern in REQUEST_PLAN
    )


class _NoRedirect(HTTPRedirectHandler):
    """A 3xx is an answer to check, never a second request off the plan."""

    def redirect_request(self, *args, **kwargs):
        return None


class GuardedOpener:
    """The check's only network transport (an OpenerDirector stand-in)."""

    def __init__(self, inner=None, *, clock=time.monotonic, sleep=time.sleep,
                 min_interval=MIN_INTERVAL_SECONDS, max_requests=MAX_REQUESTS):
        self._inner = inner if inner is not None else build_opener(_NoRedirect())
        self._clock = clock
        self._sleep = sleep
        self._min_interval = min_interval
        self._max_requests = max_requests
        self._last = None
        self.sent: list[tuple[str, str]] = []

    def open(self, request, timeout=REQUEST_TIMEOUT_SECONDS):
        method = request.get_method().upper()
        url = request.full_url
        if not plan_allows(method, url):
            raise PlanViolation("request_outside_plan")
        if len(self.sent) >= self._max_requests:
            raise PlanViolation("request_cap_reached")
        if self._last is not None:
            wait = self._last + self._min_interval - self._clock()
            if wait > 0:
                self._sleep(wait)
        self._last = self._clock()
        self.sent.append((method, urlsplit(url).path or "/"))
        return self._inner.open(request, timeout=timeout)


@dataclass
class Reply:
    status: int
    headers: dict
    body: bytes

    def json(self):
        try:
            value = json.loads(self.body.decode("utf-8"))
        except (UnicodeError, ValueError):
            return None
        return value if isinstance(value, dict) else None


def _lower_headers(headers) -> dict:
    return {str(key).lower(): str(value) for key, value in (headers.items() if headers else [])}


def send(opener, method: str, url: str, *, timeout=REQUEST_TIMEOUT_SECONDS) -> Reply:
    headers = {
        "Accept": "application/json, text/html;q=0.9, */*;q=0.1",
        "User-Agent": USER_AGENT,
        "Cache-Control": "no-store",
    }
    request = Request(url, method=method, headers=headers)
    try:
        with opener.open(request, timeout=timeout) as response:
            return Reply(response.status, _lower_headers(response.headers),
                         response.read(BODY_CAP_BYTES + 1)[:BODY_CAP_BYTES])
    except HTTPError as err:
        try:
            body = err.read(BODY_CAP_BYTES + 1)[:BODY_CAP_BYTES]
        except Exception:
            body = b""
        return Reply(err.code, _lower_headers(err.headers), body)
    except (TimeoutError, URLError, OSError):
        raise CheckFailure("http_transport_unavailable") from None


def safe_code(payload) -> str:
    if not isinstance(payload, dict):
        return "no_json_body"
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    if isinstance(code, int):
        return str(code)
    return code if isinstance(code, str) and _SAFE_CODE.fullmatch(code) else "no_safe_error_code"


def local_stamps(html: str) -> set[str]:
    """The ?v= value of every local script/link reference (empty when unstamped)."""
    stamps = set()
    for _, value in _TAG_REFERENCE.findall(html):
        if _NON_LOCAL.match(value):
            continue
        query = value.partition("?")[2]
        found = [part[2:] for part in query.split("&") if part.startswith("v=")]
        stamps.update(found or [""])
    return stamps


def check_screen_stamp(opener, screen_sha: str):
    reply = send(opener, "GET", CHAT_ORIGIN + "/")
    if reply.status != 200:
        return FAIL, f"http_{reply.status}"
    stamps = local_stamps(reply.body.decode("utf-8", "replace"))
    expected = screen_sha[:8]
    if not stamps:
        return FAIL, "로컬 참조 없음"
    if stamps != {expected}:
        shown = sorted(s if _STAMP_VALUE.fullmatch(s) else "(없음)" for s in stamps)[:3]
        return FAIL, f"도장 {','.join(shown)} ≠ {expected}"
    return PASS, f"?v={expected}"


def check_api_stamp(opener, api_sha: str):
    # The public /health names the release the Chat process loaded ("sha": a
    # full commit or "unknown"). A deploy that leaves Chat unchanged keeps the
    # previous release running, so the expected value is an input (api_sha).
    reply = send(opener, "GET", CHAT_ORIGIN + "/health")
    sha = (reply.json() or {}).get("sha")
    if reply.status != 200:
        return FAIL, f"http_{reply.status}"
    if sha == api_sha:
        return PASS, f"sha={api_sha[:12]}"
    if sha is None:
        return FAIL, "공개 /health에 sha 없음"
    if sha == "unknown":
        return FAIL, "sha=unknown"
    if isinstance(sha, str) and _SHA.fullmatch(sha):
        return FAIL, f"sha {sha[:12]} ≠ {api_sha[:12]}"
    return FAIL, "sha 모양 다름"


def check_health(opener):
    reply = send(opener, "GET", CHAT_ORIGIN + "/health")
    data = reply.json() or {}
    if reply.status != 200 or data.get("status") != "ok":
        return FAIL, f"http_{reply.status}"
    return PASS, "status=ok"


def check_privacy(opener):
    reply = send(opener, "GET", CHAT_ORIGIN + "/privacy")
    return (PASS, "http_200") if reply.status == 200 else (FAIL, f"http_{reply.status}")


def check_guest_auth_status(opener):
    reply = send(opener, "GET", CHAT_ORIGIN + "/api/auth/status")
    data = reply.json()
    if reply.status != 200 or data is None or data.get("authenticated") is not False:
        return FAIL, f"http_{reply.status}"
    return PASS, "authenticated=false"


def check_guest_conversations(opener):
    reply = send(opener, "GET", CHAT_ORIGIN + CONVERSATIONS_PATH)
    code = safe_code(reply.json())
    if reply.status != 401 or code != "unauthorized":
        return FAIL, f"http_{reply.status} {code}"
    return PASS, "401 unauthorized"


def check_mcp_metadata(opener):
    reply = send(opener, "GET", CHAT_ORIGIN + MCP_METADATA_PATH)
    data = reply.json() or {}
    if reply.status != 200 or data.get("resource") != CHAT_ORIGIN + MCP_ALIAS_PATH:
        return FAIL, f"http_{reply.status}"
    return PASS, "resource=별칭 주소"


def check_mcp_alias_unauthenticated(opener):
    reply = send(opener, "GET", CHAT_ORIGIN + MCP_ALIAS_PATH)
    challenge = reply.headers.get("www-authenticate", "")
    expected = f'resource_metadata="{CHAT_ORIGIN}{MCP_METADATA_PATH}"'
    code = safe_code(reply.json())
    if reply.status != 401:
        return FAIL, f"http_{reply.status}"
    if not challenge.startswith("Bearer ") or expected not in challenge:
        return FAIL, "401 WWW-Authenticate 모양 다름"
    if code != "-32600":
        return FAIL, f"401 error.code={code}"
    return PASS, "401 Bearer + 별칭 resource_metadata"


def check_mcp_nested_path(opener):
    reply = send(opener, "GET", CHAT_ORIGIN + MCP_NESTED_PATH)
    return (PASS, "404") if reply.status == 404 else (FAIL, f"http_{reply.status}")


def check_tus_options(opener):
    reply = send(opener, "OPTIONS", CHAT_ORIGIN + TUS_PATH)
    maximum = reply.headers.get("tus-max-size", "")
    if reply.status != 204:
        return FAIL, f"http_{reply.status}"
    if reply.headers.get("tus-version") != "1.0.0":
        return FAIL, "Tus-Version 다름"
    if not maximum.isdigit() or int(maximum) < 1:
        return FAIL, "Tus-Max-Size 없음"
    if "creation" not in reply.headers.get("tus-extension", ""):
        return FAIL, "Tus-Extension 다름"
    return PASS, f"204 Tus-Max-Size={maximum}"


def check_files_health(opener):
    reply = send(opener, "GET", FILES_ORIGIN + "/health")
    return (PASS, "http_200") if reply.status == 200 else (FAIL, f"http_{reply.status}")


@dataclass
class Row:
    name: str
    result: str
    reason: str


class Report:
    def __init__(self):
        self.rows: list[Row] = []
        self.stopped = False

    def add(self, name: str, result: str, reason: str = "-"):
        self.rows.append(Row(name, result, reason))
        if result == FAIL:
            self.stopped = True

    def run(self, name: str, step):
        if self.stopped:
            self.add(name, SKIP, "앞 단계 실패로 멈춤")
            return
        try:
            result, reason = step()
        except PlanViolation as exc:
            result, reason = FAIL, str(exc)
        except CheckFailure as exc:
            result, reason = FAIL, exc.code
        self.add(name, result, reason)


def run_checks(opener, *, sha: str, screen_sha: str, api_sha: str) -> Report:
    report = Report()
    report.run("화면 버전 도장", lambda: check_screen_stamp(opener, screen_sha))
    report.run("API 버전 도장", lambda: check_api_stamp(opener, api_sha))
    for name, check in (
        ("Chat /health", check_health),
        ("Chat /privacy", check_privacy),
        ("로그인 상태(게스트)", check_guest_auth_status),
        ("대화 목록 로그인 요구", check_guest_conversations),
        ("MCP 별칭 문서", check_mcp_metadata),
        ("MCP 별칭 주소 인증 없이", check_mcp_alias_unauthenticated),
        ("MCP 별칭 아래 다른 경로", check_mcp_nested_path),
        ("첨부 업로드 OPTIONS", check_tus_options),
        ("files /health", check_files_health),
    ):
        report.run(name, lambda check=check: check(opener))
    return report


def _cell(text: str) -> str:
    return " ".join(str(text).replace("|", "/").split())[:160]


def render(report: Report, *, sha: str, screen_sha: str, api_sha: str, request_count: int) -> str:
    counts = {key: sum(1 for row in report.rows if row.result == key) for key in (PASS, FAIL, SKIP)}
    lines = [
        "## 배포 뒤 공개 주소 점검",
        "",
        f"- 배포 SHA: `{sha}`",
        f"- 화면 도장 기대값: `{screen_sha[:8]}`",
        f"- API 도장 기대값: `{api_sha[:12]}`",
        f"- 보낸 요청 수: {request_count} (상한 {MAX_REQUESTS}, 간격 {MIN_INTERVAL_SECONDS:g}초)",
        f"- 결과: PASS {counts[PASS]} / FAIL {counts[FAIL]} / SKIP {counts[SKIP]}",
        "",
        "| 단계 | 결과 | 이유 |",
        "|---|---|---|",
    ]
    lines += [f"| {_cell(row.name)} | {row.result} | {_cell(row.reason)} |" for row in report.rows]
    return "\n".join(lines) + "\n"


def _sha(value: str) -> str:
    if not _SHA.fullmatch(value):
        raise argparse.ArgumentTypeError("expected 40 lowercase hex")
    return value


def main(argv=None, *, opener=None, environ=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sha", required=True, type=_sha)
    parser.add_argument("--screen-sha", type=_sha, default=None)
    parser.add_argument("--api-sha", type=_sha, default=None)
    parser.add_argument("--summary", default=None)
    args = parser.parse_args(argv)
    environ = os.environ if environ is None else environ
    opener = opener if opener is not None else GuardedOpener()
    screen_sha = args.screen_sha or args.sha
    api_sha = args.api_sha or args.sha
    report = run_checks(opener, sha=args.sha, screen_sha=screen_sha, api_sha=api_sha)
    text = render(report, sha=args.sha, screen_sha=screen_sha, api_sha=api_sha,
                  request_count=len(getattr(opener, "sent", ())))
    print(text)
    summary = args.summary or environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(text)
    failed = any(row.result == FAIL for row in report.rows)
    print("HOSTED_POST_DEPLOY_CHECK=" + ("FAIL" if failed else "PASS"))
    print("PRODUCTION_SETTINGS_CHANGED=0")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
