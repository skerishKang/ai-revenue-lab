#!/usr/bin/env python3
"""Post-deploy check of the public Chat origin, run from a GitHub-hosted runner.

The operational canaries run on a self-hosted runner. While that host is off,
this check covers what the public https origin can prove on its own, plus the
signed-in steps of one QA account when the repository secrets name one.

Rules kept here (pinned by .github/tests/test_hosted_post_deploy_check.py):

- Every request on the check's own transport goes through GuardedOpener. The
  (method, origin, path) must match REQUEST_PLAN, a FORBIDDEN_PATH_PREFIXES
  path (admin, billing, PC commands, settings and keys) is refused before any
  byte is sent, requests are paced MIN_INTERVAL_SECONDS apart and capped at
  MAX_REQUESTS. Sign-in reuses post_deploy_real_chat_smoke.sign_in on the same
  guarded transport; only its fallback to the shared login form opens its own
  connection, and that helper calls login paths only.
- Signed-in requests touch only the QA account's own conversations made by
  this run: one Chat turn per requested tier, a trash move and its restore,
  then trash and permanent delete of every conversation the run made.
- The first FAIL stops the remaining checks. Cleanup of the conversations the
  run made still runs after a FAIL.
- Output is fixed text, HTTP statuses, safe error codes, counts and asset
  stamp prefixes. No response body, cookie, token or credential is printed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parent))

import post_deploy_real_chat_smoke as smoke  # noqa: E402  (sibling script import)
from b62_live_long_context_canary import CanaryError  # noqa: E402

CHAT_ORIGIN = "https://chat.padiem.net"
FILES_ORIGIN = "https://files.padiem.net"
USERNAME_ENV = "QA_POSTDEPLOY_USERNAME"
PASSWORD_ENV = "QA_POSTDEPLOY_PASSWORD"
TIERS = ("free", "plus", "pro", "max")
MCP_ALIAS = "postdeploy"
MCP_METADATA_PATH = "/.well-known/oauth-protected-resource/api/mcp/" + MCP_ALIAS
MCP_ALIAS_PATH = "/api/mcp/" + MCP_ALIAS
MCP_NESTED_PATH = MCP_ALIAS_PATH + "/not-an-alias"
TUS_PATH = "/api/chat/attachments/tus"
CHAT_PATH = "/api/chat"
CONVERSATIONS_PATH = "/api/conversations"
PROMPT = "배포 뒤 정상 작동 확인입니다. 한 문장으로 답해 주세요."
USER_AGENT = "PADIEM-hosted-post-deploy-check/1.0"
MIN_INTERVAL_SECONDS = 1.0
MAX_REQUESTS = 40
REQUEST_TIMEOUT_SECONDS = 25
CHAT_TIMEOUT_SECONDS = smoke.CHAT_TIMEOUT_SECONDS
BODY_CAP_BYTES = 2_000_000

PASS = "PASS"
FAIL = "FAIL"
SKIP = "SKIP"

_CID = r"chat_[0-9a-f]{32}"

#: Every request the guarded transport may send: (method, origin, path regex).
REQUEST_PLAN = (
    ("GET", CHAT_ORIGIN, r"/"),
    ("GET", CHAT_ORIGIN, r"/health"),
    ("GET", CHAT_ORIGIN, r"/privacy"),
    ("GET", CHAT_ORIGIN, r"/api/auth/status"),
    ("GET", CHAT_ORIGIN, r"/api/conversations"),
    ("GET", CHAT_ORIGIN, re.escape(MCP_METADATA_PATH)),
    ("GET", CHAT_ORIGIN, re.escape(MCP_ALIAS_PATH)),
    ("GET", CHAT_ORIGIN, re.escape(MCP_NESTED_PATH)),
    ("OPTIONS", CHAT_ORIGIN, re.escape(TUS_PATH)),
    ("GET", FILES_ORIGIN, r"/health"),
    ("POST", CHAT_ORIGIN, r"/api/auth/password/login"),
    ("POST", CHAT_ORIGIN, r"/api/chat"),
    ("GET", CHAT_ORIGIN, r"/api/conversations/" + _CID),
    ("DELETE", CHAT_ORIGIN, r"/api/conversations/" + _CID),
    ("POST", CHAT_ORIGIN, r"/api/conversations/" + _CID + r"/restore"),
    ("DELETE", CHAT_ORIGIN, r"/api/conversations/" + _CID + r"/permanent"),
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
        self._inner = inner if inner is not None else build_opener(
            HTTPCookieProcessor(CookieJar()), _NoRedirect())
        self._clock = clock
        self._sleep = sleep
        self._min_interval = min_interval
        self._max_requests = max_requests
        self._last = None
        self.sent: list[tuple[str, str]] = []

    @property
    def addheaders(self):
        return self._inner.addheaders

    @addheaders.setter
    def addheaders(self, value):
        self._inner.addheaders = value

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


def send(opener, method: str, url: str, *, payload=None, timeout=REQUEST_TIMEOUT_SECONDS) -> Reply:
    headers = {
        "Accept": "application/json, text/html;q=0.9, */*;q=0.1",
        "User-Agent": USER_AGENT,
        "Cache-Control": "no-store",
    }
    if method in {"POST", "PUT", "PATCH", "DELETE"}:
        headers.update({"Origin": CHAT_ORIGIN, "Referer": CHAT_ORIGIN + "/"})
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = Request(url, method=method, data=data, headers=headers)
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


# --- public checks (no login) -------------------------------------------------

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


def check_api_stamp():
    # The public /health body is {"status","app"} only; the deployed SHA of the
    # API host is visible only inside that host (its deploy record and the
    # loopback/admin health detail). Nothing public to compare yet.
    return SKIP, "공개 응답에 API 버전 도장 없음 — 호스트 안에서만 확인"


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


PUBLIC_CHECKS = (
    ("화면 버전 도장", "screen"),
    ("API 버전 도장", "api"),
    ("Chat /health", check_health),
    ("Chat /privacy", check_privacy),
    ("로그인 상태(게스트)", check_guest_auth_status),
    ("대화 목록 로그인 요구", check_guest_conversations),
    ("MCP 별칭 문서", check_mcp_metadata),
    ("MCP 별칭 주소 인증 없이", check_mcp_alias_unauthenticated),
    ("MCP 별칭 아래 다른 경로", check_mcp_nested_path),
    ("첨부 업로드 OPTIONS", check_tus_options),
    ("files /health", check_files_health),
)


# --- signed-in checks (QA account's own data only) ---------------------------

class Session:
    def __init__(self, opener):
        self.opener = opener
        self.created: list[str] = []
        self.titles: dict[str, str] = {}

    def detail(self, cid: str) -> Reply:
        reply = send(self.opener, "GET", f"{CHAT_ORIGIN}{CONVERSATIONS_PATH}/{cid}")
        conversation = (reply.json() or {}).get("conversation")
        if reply.status == 200 and isinstance(conversation, dict) and isinstance(conversation.get("title"), str):
            self.titles[cid] = conversation["title"]
        return reply

    def trash(self, cid: str) -> Reply:
        return send(self.opener, "DELETE", f"{CHAT_ORIGIN}{CONVERSATIONS_PATH}/{cid}")


def sign_in(session: Session):
    # The shared sign-in reads its credential variable names from module
    # globals; point them at this check's pair for the call only.
    saved = smoke.QA_USERNAME_ENV, smoke.QA_PASSWORD_ENV
    smoke.QA_USERNAME_ENV, smoke.QA_PASSWORD_ENV = USERNAME_ENV, PASSWORD_ENV
    try:
        smoke.sign_in(session.opener, base_url=CHAT_ORIGIN)
    finally:
        smoke.QA_USERNAME_ENV, smoke.QA_PASSWORD_ENV = saved
    return PASS, "-"


def chat_turn(session: Session, tier: str):
    payload = {"tier": tier, "messages": [{"role": "user", "content": PROMPT}]}
    reply = send(session.opener, "POST", CHAT_ORIGIN + CHAT_PATH, payload=payload,
                 timeout=CHAT_TIMEOUT_SECONDS)
    data = reply.json()
    cid = smoke.conversation_id(data)
    if cid and cid not in session.created:
        session.created.append(cid)
    verdict, code = smoke.decide(reply.status, data if data is not None else "not_json")
    code = code if _SAFE_CODE.fullmatch(code) else "no_safe_error_code"
    if verdict == "PASS":
        return PASS, "답변 있음"
    if verdict == "PASS_PROVIDER_LIMIT":
        return PASS, f"제공자 지연 {code}"
    return FAIL, f"http_{reply.status} {code}"


def trash_round_trip(session: Session):
    if not session.created:
        return FAIL, "이번 실행이 만든 대화 없음"
    cid = session.created[0]
    reply = session.detail(cid)
    if reply.status != 200 or cid not in session.titles:
        return FAIL, f"상세 http_{reply.status}"
    reply = session.trash(cid)
    if reply.status != 200 or (reply.json() or {}).get("trashed") is not True:
        return FAIL, f"휴지통 http_{reply.status} {safe_code(reply.json())}"
    reply = send(session.opener, "GET", f"{CHAT_ORIGIN}{CONVERSATIONS_PATH}/{cid}")
    if reply.status != 404:
        return FAIL, f"휴지통 뒤 상세 http_{reply.status}"
    reply = send(session.opener, "POST", f"{CHAT_ORIGIN}{CONVERSATIONS_PATH}/{cid}/restore")
    data = reply.json() or {}
    restored = data.get("conversation")
    if (reply.status != 200 or data.get("restored") is not True
            or not isinstance(restored, dict) or restored.get("id") != cid):
        return FAIL, f"되돌리기 http_{reply.status} {safe_code(data)}"
    return PASS, "휴지통 → 되돌리기"


def purge(session: Session, cid: str) -> bool:
    if cid not in session.titles:
        session.detail(cid)
    if cid not in session.titles:
        return False
    reply = session.trash(cid)
    if reply.status not in (200, 404):
        return False
    reply = send(session.opener, "DELETE", f"{CHAT_ORIGIN}{CONVERSATIONS_PATH}/{cid}/permanent",
                 payload={"title": session.titles[cid]})
    return reply.status == 200 and (reply.json() or {}).get("purged") is True


# --- runner -------------------------------------------------------------------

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
        except CanaryError as exc:
            code = exc.public_code
            result, reason = FAIL, code if _SAFE_CODE.fullmatch(code) else "no_safe_error_code"
        self.add(name, result, reason)


def run_checks(opener, *, sha: str, screen_sha: str, tiers, environ) -> Report:
    report = Report()
    for name, check in PUBLIC_CHECKS:
        if check == "screen":
            report.run(name, lambda: check_screen_stamp(opener, screen_sha))
        elif check == "api":
            report.run(name, check_api_stamp)
        else:
            report.run(name, lambda check=check: check(opener))

    account_steps = ["시험 계정 로그인", *(f"Chat 한 턴 ({tier})" for tier in tiers),
                     "대화 휴지통 넣기·되돌리기", "정리 (휴지통 → 완전 삭제)"]
    if not environ.get(USERNAME_ENV) or not environ.get(PASSWORD_ENV):
        for name in account_steps:
            report.add(name, SKIP, "secret 없음")
        return report

    session = Session(opener)
    report.run("시험 계정 로그인", lambda: sign_in(session))
    for tier in tiers:
        report.run(f"Chat 한 턴 ({tier})", lambda tier=tier: chat_turn(session, tier))
    report.run("대화 휴지통 넣기·되돌리기", lambda: trash_round_trip(session))

    # Cleanup runs after a FAIL too: what this run made does not stay behind.
    name = "정리 (휴지통 → 완전 삭제)"
    if not session.created:
        report.add(name, SKIP, "이번 실행이 만든 대화 없음")
        return report
    left = 0
    for cid in session.created:
        try:
            done = purge(session, cid)
        except (PlanViolation, CheckFailure, CanaryError):
            done = False
        left += 0 if done else 1
    if left:
        report.add(name, FAIL, f"{left}개 남음 — 시험 계정 휴지통 수동 확인")
    else:
        report.add(name, PASS, f"{len(session.created)}개 완전 삭제")
    return report


def _cell(text: str) -> str:
    return " ".join(str(text).replace("|", "/").split())[:160]


def render(report: Report, *, sha: str, screen_sha: str, request_count: int, secrets=()) -> str:
    counts = {key: sum(1 for row in report.rows if row.result == key) for key in (PASS, FAIL, SKIP)}
    lines = [
        "## 배포 뒤 공개 주소 점검",
        "",
        f"- 배포 SHA: `{sha}`",
        f"- 화면 도장 기대값: `{screen_sha[:8]}`",
        f"- 보낸 요청 수: {request_count} (상한 {MAX_REQUESTS}, 간격 {MIN_INTERVAL_SECONDS:g}초)",
        f"- 결과: PASS {counts[PASS]} / FAIL {counts[FAIL]} / SKIP {counts[SKIP]}",
        "",
        "| 단계 | 결과 | 이유 |",
        "|---|---|---|",
    ]
    lines += [f"| {_cell(row.name)} | {row.result} | {_cell(row.reason)} |" for row in report.rows]
    text = "\n".join(lines) + "\n"
    for value in secrets:
        if value:
            text = text.replace(value, "***")
    return text


def _tiers(value: str) -> tuple[str, ...]:
    parts = tuple(value.split(","))
    if not parts or len(set(parts)) != len(parts) or any(part not in TIERS for part in parts):
        raise argparse.ArgumentTypeError("tiers must be a comma list of " + ",".join(TIERS))
    return parts


def _sha(value: str) -> str:
    if not _SHA.fullmatch(value):
        raise argparse.ArgumentTypeError("expected 40 lowercase hex")
    return value


def main(argv=None, *, opener=None, environ=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sha", required=True, type=_sha)
    parser.add_argument("--screen-sha", type=_sha, default=None)
    parser.add_argument("--tiers", type=_tiers, default=("free",))
    parser.add_argument("--summary", default=None)
    args = parser.parse_args(argv)
    environ = os.environ if environ is None else environ
    opener = opener if opener is not None else GuardedOpener()
    screen_sha = args.screen_sha or args.sha
    report = run_checks(opener, sha=args.sha, screen_sha=screen_sha, tiers=args.tiers, environ=environ)
    secrets = (environ.get(USERNAME_ENV, ""), environ.get(PASSWORD_ENV, ""))
    text = render(report, sha=args.sha, screen_sha=screen_sha,
                  request_count=len(getattr(opener, "sent", ())), secrets=secrets)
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
