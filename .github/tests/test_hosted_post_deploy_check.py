"""Contract for the hosted post-deploy check (.github/workflows/hosted-post-deploy-check.yml).

- the workflow starts only on workflow_dispatch, runs on a GitHub-hosted image
  and uses no secret and no sign-in;
- the request plan is GET/OPTIONS only and names no admin, billing, PC command
  or settings path, and the transport refuses such a request before sending;
- requests are paced and capped, and the first FAIL stops the checks;
- nothing from the environment (tokens, secrets) is echoed or printed.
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
SCRIPT = ROOT / ".github" / "scripts" / "hosted_post_deploy_check.py"
sys.path.insert(0, str(SCRIPT.parent))

import hosted_post_deploy_check as check  # noqa: E402

CHAT = check.CHAT_ORIGIN
SHA = "0123456789abcdef0123456789abcdef01234567"
FAKE_TOKEN = "ghs_fake-token-value-for-test-only"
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
    assert set(inputs) == {"sha", "screen_sha", "api_sha"}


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


def test_no_secret_is_referenced_or_echoed() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "secrets." not in text
    assert "github.token" not in text
    assert "GITHUB_TOKEN" not in text
    assert "set -x" not in text
    for step in _workflow()["jobs"]["check"]["steps"]:
        assert "env" not in step or all("secrets" not in str(v) for v in step["env"].values()), step["name"]


def test_inputs_reach_the_shell_only_through_env() -> None:
    for step in _workflow()["jobs"]["check"]["steps"]:
        assert "${{" not in str(step.get("run", "")), step["name"]


def test_the_contract_lane_runs_this_test() -> None:
    lane = yaml.safe_load(CONTRACT_LANE.read_text(encoding="utf-8"))
    runs = "\n".join(str(step.get("run", "")) for step in lane["jobs"]["ci-contract-tests"]["steps"])
    assert ".github/tests/test_hosted_post_deploy_check.py" in runs


def test_the_script_does_no_sign_in() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    for needle in ("QA_", "PASSWORD", "sign_in", "/api/auth/password", "Cookie", "Authorization", "secrets"):
        assert needle not in source, needle


# --- request plan and guard -------------------------------------------------------

def test_request_plan_is_read_only_and_names_no_forbidden_path() -> None:
    forbidden_words = re.compile(r"admin|billing|pay|checkout|subscri|/api/pc|claw|settings|account|byok|custom")
    assert {origin for _, origin, _ in check.REQUEST_PLAN} == {check.CHAT_ORIGIN, check.FILES_ORIGIN}
    for method, origin, pattern in check.REQUEST_PLAN:
        assert method in {"GET", "OPTIONS"}, pattern
        assert not forbidden_words.search(pattern), pattern
        path = pattern.replace("\\", "")
        assert not check.is_forbidden(path), path
        assert check.plan_allows(method, origin + path), (method, path)


def test_forbidden_prefixes_cover_admin_billing_pc_and_settings() -> None:
    for prefix in ("/api/admin", "/admin", "/api/b66/admin", "/api/ops", "/api/billing", "/api/payments",
                   "/api/checkout", "/api/pc", "/api/claw", "/api/account", "/api/settings", "/api/byok",
                   "/api/chat/custom"):
        assert prefix in check.FORBIDDEN_PATH_PREFIXES, prefix


class _Recorder:
    def __init__(self):
        self.calls = []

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
    ("POST", CHAT + "/api/auth/password/login"),
    ("POST", CHAT + "/api/chat"),
    ("DELETE", CHAT + "/api/conversations/chat_" + "0" * 32),
    ("POST", CHAT + "/api/mcp/postdeploy"),
    ("POST", CHAT + "/api/chat/attachments/tus"),
    ("GET", CHAT + "/api/projects"),
    ("GET", CHAT + "/health?debug=1"),
    ("GET", "https://example.test/health"),
    ("GET", "http://chat.padiem.net/health"),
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

    def __init__(self, *, index=INDEX, health=None):
        self.requests = []
        self.index = index
        self.health = health if health is not None else {"status": "ok", "app": "padiem-chat", "sha": SHA}

    def open(self, request, timeout=None):
        parts = urlsplit(request.full_url)
        method = request.get_method()
        assert request.data is None
        self.requests.append((method, parts.netloc, parts.path))
        status, payload, headers = self._answer(method, parts.netloc, parts.path)
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        if status >= 400:
            raise HTTPError(request.full_url, status, "fake", headers, io.BytesIO(raw))
        return _Response(status, raw, headers)

    def _answer(self, method, host, path):
        if host == "files.padiem.net" and path == "/health":
            return 200, {"status": "ok"}, {}
        if (method, path) == ("GET", "/"):
            return 200, self.index.encode("utf-8"), {"Content-Type": "text/html"}
        if (method, path) == ("GET", "/health"):
            return 200, self.health, {}
        if (method, path) == ("GET", "/privacy"):
            return 200, b"<html></html>", {}
        if (method, path) == ("GET", "/api/auth/status"):
            return 200, {"authenticated": False}, {}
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
        raise AssertionError(f"unplanned fake request {method} {path}")


def _run(fake, tmp_path, *, extra=()):
    summary = tmp_path / "summary.md"
    opener = check.GuardedOpener(inner=fake, sleep=lambda _: None)
    environ = {"GITHUB_TOKEN": FAKE_TOKEN, "ACTIONS_RUNTIME_TOKEN": FAKE_TOKEN}
    code = check.main(["--sha", SHA, "--summary", str(summary), *extra], opener=opener, environ=environ)
    return code, summary.read_text(encoding="utf-8"), opener


def _rows(summary: str) -> dict:
    rows = {}
    for line in summary.splitlines():
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) == 3 and cells[1] in {"PASS", "FAIL", "SKIP"}:
            rows[cells[0]] = (cells[1], cells[2])
    return rows


def test_full_run_passes_and_prints_nothing_from_the_environment(tmp_path, capsys, monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", FAKE_TOKEN)
    fake = FakeProduction()
    code, summary, opener = _run(fake, tmp_path)
    out = capsys.readouterr().out
    rows = _rows(summary)
    assert code == 0, summary
    assert [name for name, (result, _) in rows.items() if result != "PASS"] == []
    assert rows["화면 버전 도장"] == ("PASS", "?v=01234567")
    assert rows["API 버전 도장"] == ("PASS", "sha=" + SHA[:12])
    for text in (out, summary):
        assert FAKE_TOKEN not in text
    assert "HOSTED_POST_DEPLOY_CHECK=PASS" in out
    assert {method for method, _ in opener.sent} <= {"GET", "OPTIONS"}
    assert all(not check.is_forbidden(path) for _, path in opener.sent)
    assert len(opener.sent) == len(fake.requests) <= check.MAX_REQUESTS


def test_a_failure_stops_the_remaining_checks(tmp_path) -> None:
    fake = FakeProduction(index=INDEX.replace("01234567", "deadbeef"))
    code, summary, _ = _run(fake, tmp_path)
    rows = _rows(summary)
    assert code == 1
    assert rows["화면 버전 도장"] == ("FAIL", "도장 deadbeef ≠ 01234567")
    assert rows["Chat /health"] == ("SKIP", "앞 단계 실패로 멈춤")
    assert rows["files /health"] == ("SKIP", "앞 단계 실패로 멈춤")
    assert len(fake.requests) == 1


def test_screen_stamp_can_name_the_previous_front_release(tmp_path) -> None:
    previous = "01234567" + "f" * 32
    code, summary, _ = _run(FakeProduction(), tmp_path, extra=("--screen-sha", previous))
    assert code == 0
    assert _rows(summary)["화면 버전 도장"] == ("PASS", "?v=01234567")


@pytest.mark.parametrize("health,reason", [
    ({"status": "ok", "app": "padiem-chat", "sha": "unknown"}, "sha=unknown"),
    ({"status": "ok", "app": "padiem-chat"}, "공개 /health에 sha 없음"),
    ({"status": "ok", "app": "padiem-chat", "sha": "f" * 40}, "sha ffffffffffff ≠ 0123456789ab"),
    ({"status": "ok", "app": "padiem-chat", "sha": "/srv/release"}, "sha 모양 다름"),
])
def test_the_api_stamp_must_name_the_expected_release(tmp_path, health, reason) -> None:
    fake = FakeProduction(health=health)
    code, summary, _ = _run(fake, tmp_path)
    rows = _rows(summary)
    assert code == 1
    assert rows["API 버전 도장"] == ("FAIL", reason)
    assert rows["Chat /health"] == ("SKIP", "앞 단계 실패로 멈춤")


def test_the_api_stamp_can_name_the_release_a_skipped_chat_kept(tmp_path) -> None:
    previous = "f" * 40
    fake = FakeProduction(health={"status": "ok", "app": "padiem-chat", "sha": previous})
    code, summary, _ = _run(fake, tmp_path, extra=("--api-sha", previous))
    assert code == 0
    assert _rows(summary)["API 버전 도장"] == ("PASS", "sha=" + previous[:12])


@pytest.mark.parametrize("argv", [
    ["--sha", "ABC"],
    ["--sha", SHA, "--screen-sha", "123"],
    ["--sha", SHA, "--api-sha", "unknown"],
    ["--sha", SHA, "--tiers", "free"],
])
def test_invalid_inputs_stop_before_any_request(argv) -> None:
    recorder = _Recorder()
    with pytest.raises(SystemExit):
        check.main(argv, opener=check.GuardedOpener(inner=recorder), environ={})
    assert recorder.calls == []
