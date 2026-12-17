"""Contract for the hosted post-deploy check (.github/workflows/hosted-post-deploy-check.yml).

- the workflow starts only on workflow_dispatch and runs on a GitHub-hosted image;
- the request plan names no admin, billing, PC command or settings path, and
  the transport refuses such a request before sending anything;
- requests are paced and capped, the first FAIL stops the checks, cleanup of
  the conversations the run made still happens;
- secret values are never echoed by the workflow nor printed by the script.
The network is never reached: every response below is a local fake.
"""
from __future__ import annotations

import io
import json
import re
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "hosted-post-deploy-check.yml"
CONTRACT_LANE = ROOT / ".github" / "workflows" / "ci-contract-tests.yml"
SCRIPTS = ROOT / ".github" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import hosted_post_deploy_check as check  # noqa: E402

CHAT = check.CHAT_ORIGIN
SHA = "0123456789abcdef0123456789abcdef01234567"
USERNAME = "qa-postdeploy@example.test"
PASSWORD = "S3cret-Pass-For-Test-Only!"
SESSION = "session-cookie-value-for-test-only"
INDEX = (
    '<html><head><link rel="stylesheet" href="./styles.css?v=01234567">'
    '<link rel="preconnect" href="https://fonts.example.test/a.css?v=9">'
    '<script src="app.js?v=01234567"></script></head></html>'
)


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _triggers(document: dict) -> dict:
    # PyYAML reads the bare on: key as boolean True (YAML 1.1).
    return document.get("on", document.get(True))


# --- workflow shape -------------------------------------------------------------

def test_trigger_is_workflow_dispatch_only() -> None:
    triggers = _triggers(_workflow())
    assert set(triggers) == {"workflow_dispatch"}
    inputs = triggers["workflow_dispatch"]["inputs"]
    assert inputs["sha"]["required"] is True
    assert set(inputs) == {"sha", "screen_sha", "tiers"}


def test_every_job_runs_on_a_github_hosted_image() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "self-hosted" not in text
    assert "padiem-com2-ci" not in text
    for name, job in _workflow()["jobs"].items():
        assert job["runs-on"] == "ubuntu-24.04", name


def test_workflow_declares_read_only_permissions_and_a_serial_group() -> None:
    document = _workflow()
    assert document["permissions"] == {"contents": "read"}
    assert document["concurrency"]["group"] == "hosted-post-deploy-check"
    assert document["concurrency"]["cancel-in-progress"] is False


def test_secret_values_are_never_echoed() -> None:
    document = _workflow()
    steps = document["jobs"]["check"]["steps"]
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "set -x" not in text
    with_secrets = []
    for step in steps:
        run = str(step.get("run", ""))
        assert "secrets." not in run, step["name"]
        assert "QA_POSTDEPLOY" not in run, step["name"]
        for key, value in (step.get("env") or {}).items():
            if "secrets." in str(value):
                with_secrets.append((step["name"], key, value))
        assert "secrets." not in json.dumps(step.get("with") or {}), step["name"]
    assert with_secrets == [
        ("Run the public origin checks", "QA_POSTDEPLOY_USERNAME", "${{ secrets.QA_POSTDEPLOY_USERNAME }}"),
        ("Run the public origin checks", "QA_POSTDEPLOY_PASSWORD", "${{ secrets.QA_POSTDEPLOY_PASSWORD }}"),
    ]
    assert "env" not in document["jobs"]["check"]
    assert "env" not in document


def test_inputs_reach_the_shell_only_through_env() -> None:
    for step in _workflow()["jobs"]["check"]["steps"]:
        assert "${{" not in str(step.get("run", "")), step["name"]


def test_the_contract_lane_runs_this_test() -> None:
    lane = yaml.safe_load(CONTRACT_LANE.read_text(encoding="utf-8"))
    runs = "\n".join(str(step.get("run", "")) for step in lane["jobs"]["ci-contract-tests"]["steps"])
    assert ".github/tests/test_hosted_post_deploy_check.py" in runs


# --- request plan and guard -------------------------------------------------------

def _sample(pattern: str) -> str:
    sample = pattern.replace(r"chat_[0-9a-f]{32}", "chat_" + "0" * 32)
    return sample.replace("\\", "")


def test_request_plan_names_no_forbidden_path() -> None:
    forbidden_words = re.compile(r"admin|billing|pay|checkout|subscri|/api/pc|claw|settings|account|byok|custom")
    assert {origin for _, origin, _ in check.REQUEST_PLAN} == {check.CHAT_ORIGIN, check.FILES_ORIGIN}
    for method, origin, pattern in check.REQUEST_PLAN:
        assert method in {"GET", "POST", "DELETE", "OPTIONS"}, pattern
        assert not forbidden_words.search(pattern), pattern
        path = _sample(pattern)
        assert not check.is_forbidden(path), path
        assert check.plan_allows(method, origin + path), (method, path)


def test_writes_are_only_login_chat_and_own_conversation_trash() -> None:
    writes = sorted((method, pattern) for method, _, pattern in check.REQUEST_PLAN
                    if method not in {"GET", "OPTIONS"})
    assert writes == sorted([
        ("POST", r"/api/auth/password/login"),
        ("POST", r"/api/chat"),
        ("DELETE", r"/api/conversations/chat_[0-9a-f]{32}"),
        ("POST", r"/api/conversations/chat_[0-9a-f]{32}/restore"),
        ("DELETE", r"/api/conversations/chat_[0-9a-f]{32}/permanent"),
    ])


def test_forbidden_prefixes_cover_admin_billing_pc_and_settings() -> None:
    for prefix in ("/api/admin", "/admin", "/api/b66/admin", "/api/ops", "/api/billing", "/api/payments",
                   "/api/checkout", "/api/pc", "/api/claw", "/api/account", "/api/settings", "/api/byok",
                   "/api/chat/custom"):
        assert prefix in check.FORBIDDEN_PATH_PREFIXES, prefix


def test_sign_in_helpers_name_no_forbidden_path() -> None:
    for name in ("post_deploy_real_chat_smoke.py", "b62_live_long_context_canary.py", "shared_login_client.py",
                 "hosted_post_deploy_check.py"):
        source = (SCRIPTS / name).read_text(encoding="utf-8")
        literals = re.findall(r"[\"'](/[A-Za-z0-9_./{}-]*)[\"']", source)
        offenders = [value for value in literals
                     if check.is_forbidden(value) and value not in check.FORBIDDEN_PATH_PREFIXES]
        assert not offenders, (name, offenders)


class _Recorder:
    def __init__(self):
        self.calls = []
        self.addheaders = []

    def open(self, request, timeout=None):
        self.calls.append(request.full_url)
        raise AssertionError("the guard let a refused request through")


@pytest.mark.parametrize("method,url", [
    ("GET", CHAT + "/api/admin/roles"),
    ("GET", CHAT + "/admin"),
    ("POST", CHAT + "/api/pc/find"),
    ("POST", CHAT + "/api/claw/runs"),
    ("POST", CHAT + "/api/ops/pc/self-heal"),
    ("PUT", CHAT + "/api/account/model-selection"),
    ("PUT", CHAT + "/api/settings"),
    ("POST", CHAT + "/api/billing/checkout"),
    ("POST", CHAT + "/api/byok/register"),
    ("PUT", CHAT + "/api/chat/custom/credential"),
    ("GET", CHAT + "/api/projects"),
    ("DELETE", CHAT + "/api/conversations"),
    ("GET", CHAT + "/health?debug=1"),
    ("GET", "https://example.test/health"),
    ("GET", "http://chat.padiem.net/health"),
    ("POST", CHAT + "/api/mcp/postdeploy"),
])
def test_guard_refuses_before_sending(method, url) -> None:
    recorder = _Recorder()
    opener = check.GuardedOpener(inner=recorder, sleep=lambda _: None)
    with pytest.raises(check.PlanViolation):
        opener.open(Request(url, method=method))
    assert recorder.calls == []
    assert opener.sent == []


def test_guard_paces_requests_and_stops_at_the_cap() -> None:
    now = [100.0]
    slept = []

    class Inner:
        addheaders = []

        def open(self, request, timeout=None):
            return "ok"

    def sleep(seconds):
        slept.append(round(seconds, 3))
        now[0] += seconds

    opener = check.GuardedOpener(inner=Inner(), clock=lambda: now[0], sleep=sleep)
    for _ in range(check.MAX_REQUESTS):
        opener.open(Request(CHAT + "/health"))
        now[0] += 0.25
    assert slept == [0.75] * (check.MAX_REQUESTS - 1)
    with pytest.raises(check.PlanViolation, match="request_cap_reached"):
        opener.open(Request(CHAT + "/health"))
    assert len(opener.sent) == check.MAX_REQUESTS
    assert check.MAX_REQUESTS <= 40 and check.MIN_INTERVAL_SECONDS >= 1.0


# --- full runs against a local fake ----------------------------------------------

class _Response:
    def __init__(self, status, body, headers):
        self.status = status
        self.headers = headers
        self._body = body

    def read(self, limit=-1):
        return self._body if limit is None or limit < 0 else self._body[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeProduction:
    """Answers the planned requests the way the deployed origin does."""

    def __init__(self, *, index=INDEX, restore_status=200):
        self.addheaders = []
        self.requests = []
        self.index = index
        self.restore_status = restore_status
        self.logged_in = False
        self.conversations = {}
        self.turns = 0

    def open(self, request, timeout=None):
        parts = urlsplit(request.full_url)
        method = request.get_method()
        body = json.loads(request.data.decode("utf-8")) if request.data else None
        self.requests.append((method, parts.netloc, parts.path, body))
        status, payload, headers = self._answer(method, parts.netloc, parts.path, body)
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        if status >= 400:
            raise HTTPError(request.full_url, status, "fake", headers, io.BytesIO(raw))
        return _Response(status, raw, headers)

    def _answer(self, method, host, path, body):
        if host == "files.padiem.net" and path == "/health":
            return 200, {"status": "ok"}, {}
        if (method, path) == ("GET", "/"):
            return 200, self.index.encode("utf-8"), {"Content-Type": "text/html"}
        if (method, path) == ("GET", "/health"):
            return 200, {"status": "ok", "app": "padiem-chat"}, {}
        if (method, path) == ("GET", "/privacy"):
            return 200, b"<html></html>", {}
        if (method, path) == ("GET", "/api/auth/status"):
            return 200, {"authenticated": self.logged_in}, {}
        if (method, path) == ("GET", "/api/conversations"):
            return 401, {"error": {"code": "unauthorized", "message": "로그인이 필요합니다."}}, {}
        if (method, path) == ("GET", check.MCP_METADATA_PATH):
            return 200, {"resource": CHAT + check.MCP_ALIAS_PATH, "authorization_servers": [CHAT]}, {}
        if (method, path) == ("GET", check.MCP_ALIAS_PATH):
            challenge = ('Bearer realm="padiem-mcp", resource_metadata="' + CHAT + check.MCP_METADATA_PATH
                         + '", scope="mcp:pc"')
            return 401, {"jsonrpc": "2.0", "error": {"code": -32600, "message": "Bearer token required"}}, {
                "WWW-Authenticate": challenge}
        if (method, path) == ("GET", check.MCP_NESTED_PATH):
            return 404, {"detail": "Not Found"}, {}
        if (method, path) == ("OPTIONS", check.TUS_PATH):
            return 204, b"", {"Tus-Version": "1.0.0", "Tus-Max-Size": "104857600", "Tus-Extension": "creation"}
        if (method, path) == ("POST", "/api/auth/password/login"):
            assert body == {"identifier": USERNAME, "password": PASSWORD}
            self.logged_in = True
            return 200, {"ok": True}, {"Set-Cookie": "padiem_session=" + SESSION}
        if (method, path) == ("POST", "/api/chat"):
            assert self.logged_in
            self.turns += 1
            cid = "chat_" + format(self.turns, "032x")
            self.conversations[cid] = "live"
            return 200, {"answer": "확인했습니다.", "conversation_id": cid}, {}
        match = re.fullmatch(r"/api/conversations/(chat_[0-9a-f]{32})(/restore|/permanent)?", path)
        if match:
            return self._conversation(method, match.group(1), match.group(2) or "", body)
        raise AssertionError(f"unplanned fake request {method} {path}")

    def _conversation(self, method, cid, tail, body):
        state = self.conversations.get(cid)
        record = {"id": cid, "title": "배포 뒤 정상 작동 확인입니다."}
        if (method, tail) == ("GET", ""):
            if state == "live":
                return 200, {"conversation": record}, {}
            return 404, {"error": {"code": "not_found"}}, {}
        if (method, tail) == ("DELETE", ""):
            if state != "live":
                return 404, {"error": {"code": "not_found"}}, {}
            self.conversations[cid] = "trash"
            return 200, {"deleted": True, "conversation_id": cid, "trashed": True}, {}
        if (method, tail) == ("POST", "/restore"):
            if self.restore_status != 200:
                return self.restore_status, {"error": {"code": "history_unavailable"}}, {}
            if state != "trash":
                return 404, {"error": {"code": "not_found"}}, {}
            self.conversations[cid] = "live"
            return 200, {"restored": True, "conversation_id": cid, "conversation": record}, {}
        if (method, tail) == ("DELETE", "/permanent"):
            if state != "trash" or body != {"title": record["title"]}:
                return 400, {"error": {"code": "conversation_title_confirmation_failed"}}, {}
            self.conversations[cid] = "purged"
            return 200, {"purged": True, "conversation_id": cid}, {}
        raise AssertionError(f"unplanned conversation request {method} {tail}")


def _run(fake, tmp_path, monkeypatch, *, tiers="free", secrets=True, extra=()):
    # The shared sign-in reads the process environment, as it does in the workflow.
    for name, value in (("QA_POSTDEPLOY_USERNAME", USERNAME), ("QA_POSTDEPLOY_PASSWORD", PASSWORD)):
        if secrets:
            monkeypatch.setenv(name, value)
        else:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    summary = tmp_path / "summary.md"
    opener = check.GuardedOpener(inner=fake, sleep=lambda _: None)
    code = check.main(["--sha", SHA, "--tiers", tiers, "--summary", str(summary), *extra], opener=opener)
    return code, summary.read_text(encoding="utf-8"), opener


def _rows(summary: str) -> dict:
    rows = {}
    for line in summary.splitlines():
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) == 3 and cells[1] in {"PASS", "FAIL", "SKIP"}:
            rows[cells[0]] = (cells[1], cells[2])
    return rows


def test_full_run_passes_cleans_up_and_prints_no_secret(tmp_path, capsys, monkeypatch) -> None:
    fake = FakeProduction()
    code, summary, opener = _run(fake, tmp_path, monkeypatch, tiers="free,plus")
    out = capsys.readouterr().out
    rows = _rows(summary)
    assert code == 0, summary
    assert [name for name, (result, _) in rows.items() if result != "PASS"] == ["API 버전 도장"]
    assert rows["API 버전 도장"][0] == "SKIP"
    assert rows["화면 버전 도장"] == ("PASS", "?v=01234567")
    assert rows["정리 (휴지통 → 완전 삭제)"] == ("PASS", "2개 완전 삭제")
    assert set(fake.conversations.values()) == {"purged"}
    for text in (out, summary):
        for secret in (USERNAME, PASSWORD, SESSION):
            assert secret not in text
    assert "HOSTED_POST_DEPLOY_CHECK=PASS" in out
    assert all(not check.is_forbidden(path) for _, path in opener.sent)
    assert len(opener.sent) <= check.MAX_REQUESTS


def test_missing_secrets_skip_the_signed_in_steps(tmp_path, monkeypatch) -> None:
    fake = FakeProduction()
    code, summary, _ = _run(fake, tmp_path, monkeypatch, secrets=False)
    rows = _rows(summary)
    assert code == 0
    for name in ("시험 계정 로그인", "Chat 한 턴 (free)", "대화 휴지통 넣기·되돌리기", "정리 (휴지통 → 완전 삭제)"):
        assert rows[name] == ("SKIP", "secret 없음"), name
    assert [r for r in fake.requests if r[0] not in {"GET", "OPTIONS"}] == []


def test_first_failure_stops_the_checks_and_cleanup_still_runs(tmp_path, monkeypatch) -> None:
    fake = FakeProduction(restore_status=500)
    code, summary, _ = _run(fake, tmp_path, monkeypatch, tiers="free")
    rows = _rows(summary)
    assert code == 1
    assert rows["대화 휴지통 넣기·되돌리기"][0] == "FAIL"
    assert rows["정리 (휴지통 → 완전 삭제)"] == ("PASS", "1개 완전 삭제")
    assert set(fake.conversations.values()) == {"purged"}


def test_a_public_failure_stops_before_any_sign_in(tmp_path, monkeypatch) -> None:
    fake = FakeProduction(index=INDEX.replace("01234567", "deadbeef"))
    code, summary, _ = _run(fake, tmp_path, monkeypatch)
    rows = _rows(summary)
    assert code == 1
    assert rows["화면 버전 도장"] == ("FAIL", "도장 deadbeef ≠ 01234567")
    assert rows["Chat /health"] == ("SKIP", "앞 단계 실패로 멈춤")
    assert rows["시험 계정 로그인"] == ("SKIP", "앞 단계 실패로 멈춤")
    assert len(fake.requests) == 1


def test_screen_stamp_can_name_the_previous_front_release(tmp_path, monkeypatch) -> None:
    previous = "01234567" + "f" * 32
    fake = FakeProduction()
    code, summary, _ = _run(fake, tmp_path, monkeypatch, secrets=False, extra=("--screen-sha", previous))
    assert code == 0
    assert _rows(summary)["화면 버전 도장"] == ("PASS", "?v=01234567")


@pytest.mark.parametrize("argv", [
    ["--sha", "ABC"],
    ["--sha", SHA, "--tiers", "free,admin"],
    ["--sha", SHA, "--tiers", "free,free"],
    ["--sha", SHA, "--screen-sha", "123"],
])
def test_invalid_inputs_stop_before_any_request(argv) -> None:
    recorder = _Recorder()
    with pytest.raises(SystemExit):
        check.main(argv, opener=check.GuardedOpener(inner=recorder), environ={})
    assert recorder.calls == []
