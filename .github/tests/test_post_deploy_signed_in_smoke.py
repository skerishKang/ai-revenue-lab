"""#5895 follow-up: the deploy gate must answer as a signed-in owner, not only as a visitor.

On 2026-10-28 a released Chat build served every anonymous path correctly while
each path that reads a session answered 500, and the gate's existing free-composer
proof went green on it. These checks are about the judgement and the placement of
the new proof - not the network:

  * a walk whose session reads all answer 200 passes;
  * the incident itself - a session read that answers 500 - fails, and the step
    that failed is named, because that is the whole difference between a red gate
    and a two-hour outage nobody was told about;
  * a session that does not report itself authenticated fails even when every
    status line was 200;
  * only the model-side lane keeps its 429/503 excuse, and only as a marked pass;
  * a step that returns NO answer at all is asked once more three seconds later,
    while any HTTP answer - 5xx included - is judged immediately, and two missing
    answers is still red;
  * the step runs after the auto-rollback step and carries no ``if:`` of its own,
    so a failed proof is read by a person and never rolls a release by itself;
  * the QA identity is consumed by NAME only, as the existing proofs do.
"""
from __future__ import annotations
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / ".github/scripts"
WORKFLOW = ROOT / ".github/workflows/b62-production-code-deploy-gate.yml"
STEP_NAME = "Post-deploy signed-in session check"
ROLLBACK_STEP = "Auto-rollback to recorded version on any failed step"
EXISTING_STEP = "Post-deploy real chat"

sys.path.insert(0, str(SCRIPTS))

from post_deploy_signed_in_smoke import (  # noqa: E402
    STEP_ORDER,
    decide_path,
)

SIGNED_IN_WALK = [
    ("login", 200, {"ok": True}),
    ("auth_status", 200, {"authenticated": True, "user": {"email": "qa@example.test"}}),
    ("conversations", 200, {"conversations": []}),
    ("chat", 200, {"answer": "네, 정상입니다.", "conversation_id": "chat_" + "a" * 32}),
]


def _steps() -> list[dict]:
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    return jobs["deploy-production-code"]["steps"]


def _names(steps: list[dict]) -> list[str]:
    return [str(step.get("name", "")) for step in steps]


def test_a_signed_in_walk_that_answers_is_a_pass() -> None:
    assert [step for step, _, _ in SIGNED_IN_WALK] == list(STEP_ORDER)
    assert decide_path(SIGNED_IN_WALK) == ("PASS", "none")


def test_the_incident_shape_fails_and_names_the_session_read_that_broke() -> None:
    """Every session path answered 500 while the free composer kept working."""
    incident = [
        ("login", 200, {"ok": True}),
        ("auth_status", 500, None),
        ("conversations", 500, None),
        ("chat", 500, None),
    ]
    verdict, code = decide_path(incident)
    assert verdict == "FAIL"
    assert code == "auth_status:http_500", code

    # The walk stops at the first broken step, and a missing step is itself a
    # failure: a proof that never reached the conversation list proved nothing.
    assert decide_path(SIGNED_IN_WALK[:2]) == ("FAIL", "missing_step_conversations")
    # A 200 that says "not signed in" is a failure too - the session cookie is
    # the thing under test, not the HTTP layer.
    guest = list(SIGNED_IN_WALK)
    guest[1] = ("auth_status", 200, {"authenticated": False, "session_state": "guest"})
    assert decide_path(guest) == ("FAIL", "auth_status:session_not_authenticated")
    # A history read shaped like nothing the browser can list is a failure even
    # at 200, and a provider-side limit excuses only the model turn.
    unshape = list(SIGNED_IN_WALK)
    unshape[2] = ("conversations", 200, {"detail": "not found"})
    assert decide_path(unshape) == ("FAIL", "conversations:conversations_list_unreadable")
    limited = list(SIGNED_IN_WALK)
    limited[3] = ("chat", 503, {"error": {"code": "provider_rate_limited"}})
    assert decide_path(limited) == ("PASS_PROVIDER_LIMIT", "provider_rate_limited")


def test_the_proof_runs_after_the_rollback_and_is_never_conditional() -> None:
    steps = _steps()
    names = _names(steps)
    assert STEP_NAME in names, names
    # The old anonymous proof stays exactly where it was: this is an added
    # reading, not a replacement of the lane that already existed.
    assert EXISTING_STEP in names and names.index(EXISTING_STEP) < names.index(STEP_NAME)
    assert names.index(ROLLBACK_STEP) < names.index(STEP_NAME)
    step = next(item for item in steps if item.get("name") == STEP_NAME)
    assert "if" not in step, step
    body = str(step.get("run", ""))
    assert "post_deploy_signed_in_smoke.py --chat-route stream" in body
    # The QA identity is named, never valued: the gate carries no credential text.
    env = step.get("env") or {}
    assert env["QA_SMOKE_USERNAME"].startswith("${{ secrets."), env
    assert env["QA_SMOKE_PASSWORD"].startswith("${{ secrets."), env
    assert "${{" not in body


def test_a_missing_answer_is_asked_once_more_three_seconds_later(monkeypatch) -> None:
    """The edge blinked for a second at a time on 2026-10-28 while traffic was healthy.

    One retry tells a missing answer apart from a bad one. The second missing answer
    is still a failure - this widens nothing, it only refuses to call a blink a
    broken release.
    """
    import post_deploy_signed_in_smoke as smoke

    calls: list[tuple[str, str]] = []
    sleeps: list[int] = []

    def fake_call(opener, path, *, method="GET", payload=None):
        calls.append((path, method))
        if len(calls) == 1:
            raise smoke.CanaryError("http_transport_unavailable")
        return 200, {"ok": True}

    monkeypatch.setattr(smoke, "_call", fake_call)
    status, body = smoke._call_once_more_without_an_answer(
        object(), "/api/auth/login", method="POST", payload={"a": 1},
        sleeper=sleeps.append,
    )

    assert (status, body) == (200, {"ok": True})
    assert calls == [("/api/auth/login", "POST"), ("/api/auth/login", "POST")]
    assert sleeps == [smoke.TRANSPORT_RETRY_WAIT_SECONDS]


def test_two_missing_answers_are_still_red(monkeypatch) -> None:
    import pytest

    import post_deploy_signed_in_smoke as smoke

    calls: list[str] = []

    def never_answers(opener, path, *, method="GET", payload=None):
        calls.append(path)
        raise smoke.CanaryError("http_transport_unavailable")

    monkeypatch.setattr(smoke, "_call", never_answers)
    with pytest.raises(smoke.CanaryError):
        smoke._call_once_more_without_an_answer(object(), "/api/auth/status", sleeper=lambda _s: None)
    assert calls == ["/api/auth/status", "/api/auth/status"]


def test_an_http_answer_is_judged_immediately_with_no_second_try(monkeypatch) -> None:
    """5xx means Chat answered. Retrying it would hide the incident shape."""
    import post_deploy_signed_in_smoke as smoke

    calls: list[str] = []
    sleeps: list[int] = []

    def five_hundred(opener, path, *, method="GET", payload=None):
        calls.append(path)
        return 500, None

    monkeypatch.setattr(smoke, "_call", five_hundred)
    assert smoke._call_once_more_without_an_answer(
        object(), "/api/auth/status", sleeper=sleeps.append,
    ) == (500, None)
    assert calls == ["/api/auth/status"] and sleeps == []

    incident = [
        ("login", 200, {"ok": True}),
        ("auth_status", 500, None),
        ("conversations", 200, {"conversations": []}),
        ("chat", 200, {"answer": "ok", "conversation_id": "chat_" + "b" * 32}),
    ]
    assert smoke.decide_path(incident) == ("FAIL", "auth_status:http_500")


def test_a_refusal_that_is_not_a_missing_answer_is_never_retried(monkeypatch) -> None:
    """Only the transport case gets the second try; any other refusal is the answer."""
    import pytest

    import post_deploy_signed_in_smoke as smoke

    calls: list[str] = []

    def refuse(opener, path, *, method="GET", payload=None):
        calls.append(path)
        raise smoke.CanaryError("qa_credential_missing")

    monkeypatch.setattr(smoke, "_call", refuse)
    with pytest.raises(smoke.CanaryError):
        smoke._call_once_more_without_an_answer(object(), "/api/auth/status", sleeper=lambda _s: None)
    assert calls == ["/api/auth/status"]


# ---------------------------------------------------------------------------
# #7078 common-login contract for the login step (2026-12-05 gate run
# 47473528130: the direct email entrance answers 409 email_login_moved, and
# the smoke must get its session through the bounded login helper like every
# other live proof does - never by calling a 409 a pass and never by blaming
# the account).

import shared_login_client  # noqa: E402

CHAT_ANSWER = {"answer": "ok", "conversation_id": "chat_" + "c" * 32}


def _wire_common_login(monkeypatch, *, cookie="s" * 64):
    import post_deploy_signed_in_smoke as smoke

    calls: list[tuple[str, str]] = []
    seen: dict[str, object] = {}

    real_build_opener = smoke.build_opener

    def recorded_call(opener, path, *, method="GET", payload=None):
        calls.append((path, method))
        if path == smoke.STATUS:
            return 200, {"authenticated": True, "user": {"email": "qa@example.test"}}
        if path.startswith(smoke.CONVERSATION.rstrip("/")) and method == "GET":
            return 200, {"conversations": []}
        if method == "POST":
            return 200, dict(CHAT_ANSWER)
        if method == "DELETE":
            return 200, {"ok": True}
        raise AssertionError(f"unexpected read {path} {method}")

    def fake_login(origin, username, password, *, timeout=25):
        seen["origin"] = origin
        seen["username"] = username
        seen["password"] = password
        seen["timeout"] = timeout
        if cookie is None:
            raise shared_login_client.SharedLoginError(
                "login_refused_http_401_invalid_credentials")
        return cookie

    def captured_build_opener(*handlers):
        opener = real_build_opener(*handlers)
        seen["opener"] = opener
        return opener

    monkeypatch.setattr(smoke, "login_session_cookie", fake_login)
    monkeypatch.setattr(smoke, "_call", recorded_call)
    monkeypatch.setattr(smoke, "build_opener", captured_build_opener)
    monkeypatch.setenv(smoke.QA_USERNAME_ENV, "qa@example.test")
    monkeypatch.setenv(smoke.QA_PASSWORD_ENV, "not-a-password")
    return smoke, calls, seen


def test_the_login_step_signs_in_through_the_common_login_helper(monkeypatch, capsys):
    """The helper returns the session cookie; the walk then proves it works."""
    import post_deploy_signed_in_smoke as smoke

    smoke, calls, seen = _wire_common_login(monkeypatch)
    code = smoke.run()
    out = capsys.readouterr()
    assert code == 0
    assert "SIGNED_IN_CHAT=PASS" in out.out
    # The helper got exactly the gate's QA identity and the production origin.
    assert seen["origin"] == smoke.ORIGIN
    assert seen["username"] == "qa@example.test"
    assert seen["password"] == "not-a-password"
    # The session cookie rides the gate's own opener, never a printed value.
    headers = dict(seen["opener"].addheaders)
    assert headers.get("Cookie") == f"{smoke.SESSION_COOKIE}={'s' * 64}"
    # The smoke itself never posts the retired direct login route.
    assert all(path != "/api/auth/password/login" for path, _ in calls), calls


def test_a_wrong_password_fails_the_gate_by_name(monkeypatch, capsys):
    """A real refusal is still a red gate - the helper's refusal code is kept."""
    import post_deploy_signed_in_smoke as smoke

    smoke, calls, _seen = _wire_common_login(monkeypatch, cookie=None)
    code = smoke.run()
    out = capsys.readouterr()
    assert code == 1
    assert out.err.strip() == (
        "SIGNED_IN_SMOKE_FAILED=qa_login_refused:"
        "login_refused_http_401_invalid_credentials"
    )
    assert "SIGNED_IN_CHAT=PASS" not in out.out
    # A refused sign-in never walks the session reads.
    assert calls == []


def test_the_retired_direct_409_is_handled_by_the_helper(monkeypatch, capsys):
    """The contrast group: even with the direct entrance answering 409
    email_login_moved in production, the helper returns a working session and
    the whole signed-in walk passes. The 409 is never read as a verdict."""
    import post_deploy_signed_in_smoke as smoke

    smoke, calls, seen = _wire_common_login(monkeypatch)
    code = smoke.run()
    out = capsys.readouterr()
    assert code == 0
    assert "SIGNED_IN_CHAT=PASS" in out.out
    # The direct route's 409 was absorbed inside the helper: the smoke's own
    # read walk contains no direct login POST at all.
    assert all(path != "/api/auth/password/login" for path, _ in calls)
    assert seen["opener"] is not None


def test_a_helper_transport_outage_is_red_too(monkeypatch, capsys):
    """No answer from the login flow is a failure, not a silent skip."""
    import post_deploy_signed_in_smoke as smoke

    smoke, _calls, _seen = _wire_common_login(monkeypatch, cookie=None)

    def unreachable(origin, username, password, *, timeout=25):
        raise shared_login_client.SharedLoginError("shared_login_unreachable")

    monkeypatch.setattr(smoke, "login_session_cookie", unreachable)
    code = smoke.run()
    out = capsys.readouterr()
    assert code == 1
    assert out.err.strip() == (
        "SIGNED_IN_SMOKE_FAILED=qa_login_refused:shared_login_unreachable"
    )


def test_the_default_walk_still_asks_the_orchestration_route(monkeypatch, capsys):
    smoke, calls, _seen = _wire_common_login(monkeypatch)
    monkeypatch.setattr(smoke, "bounded_stream_call", lambda *a, **k: pytest.fail("not asked for"))
    assert smoke.main([]) == 0
    assert (smoke.ORCHESTRATION, "POST") in calls


def test_the_stream_route_is_asked_only_by_name_and_retried_only_without_an_answer(monkeypatch, capsys):
    smoke, calls, _seen = _wire_common_login(monkeypatch)
    asked = []

    def streamed(opener, path, *, payload):
        asked.append(path)
        if len(asked) == 1:
            raise smoke.CanaryError(smoke.TRANSPORT_FAILURE)
        return {"status": 200, "answer_chars": 3, "done": True, "error_code": None,
                "conversation_id": "chat_" + "c" * 32}

    monkeypatch.setattr(smoke, "bounded_stream_call", streamed)
    monkeypatch.setattr(smoke.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(smoke, "_once_more", lambda ask, *_rest: _retry_now(smoke, ask))
    assert smoke.main(["--chat-route", "stream"]) == 0
    assert asked == ["/api/chat/stream"] * 2
    assert (smoke.ORCHESTRATION, "POST") not in calls
    assert "SIGNED_IN_CHAT=PASS" in capsys.readouterr().out


def _retry_now(smoke, ask):
    try:
        return ask()
    except smoke.CanaryError:
        return ask()
