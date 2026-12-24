"""배포 점검과 일일 점검이 채팅 길의 흐르는 답을 끝까지 읽고 판정하는지 본다.

길을 바꾸면서 점검이 약해지지 않았다는 증거다. 끝 신호가 왔다는 것만으로는 통과가
아니다. 빈 답, 오류, 잘린 답, 끊긴 연결, 아직 도는 PC 일은 모두 실패여야 한다.
네트워크는 쓰지 않는다. 서버가 보내는 줄을 그대로 흉내 낸 응답을 실제 읽는 코드에 넣는다.
"""
from __future__ import annotations

import http.client
import importlib.util
import json
import sys
import unittest.mock as mock
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
WORKFLOWS = Path(__file__).resolve().parents[1] / "workflows"
sys.path.insert(0, str(SCRIPTS))


def _load(name: str):
    """다른 시험이 바꿔 놓은 전역을 물려받지 않도록 새로 읽는다."""
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


CONVERSATION_ID = "chat_" + "d" * 32
SAID = ("delta", {"delta": "정상 작동 중입니다"})
DROPPED = object()


class Response:
    """흐르는 응답 하나. DROPPED 자리에서 연결이 끊긴다."""

    status = 200

    def __init__(self, frames):
        self.frames = (("meta", {"stream": True}), *frames)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def __iter__(self):
        for frame in self.frames:
            if frame is DROPPED:
                raise http.client.IncompleteRead(b"")
            name, payload = frame
            yield f"event: {name}\n".encode()
            yield f"data: {json.dumps(payload)}\n".encode()
            yield b"\n"


class Opener:
    def __init__(self, frames):
        self.frames, self.requests, self.addheaders = frames, [], []

    def open(self, request, timeout=None):
        self.requests.append(request)
        return Response(self.frames)


def done(**fields):
    return ("done", {"done": True, "conversation_id": CONVERSATION_ID, **fields})


BROKEN = {
    "빈 답": ((done(),), "empty_answer"),
    "공백뿐인 답": ((("delta", {"delta": " \n\n "}), done()), "empty_answer"),
    "오류로 끝남": ((SAID, ("error", {"error": {"code": "stream_error"}})), "stream_error"),
    "끝 신호 없이 끝남": ((SAID,), "stream_ended_without_done"),
    "연결이 끊김": ((SAID, DROPPED), "stream_interrupted"),
    "잘린 답": ((SAID, done(answer_incomplete=True, turn_status="incomplete")), "answer_cut_short"),
    "PC 일이 아직 돎": ((SAID, done(pc_pending=True, turn_status="in_progress")), "turn_still_running"),
    "PC 일이 실패함": ((SAID, done(turn_status="failed")), "turn_failed"),
    "승인을 기다림": ((SAID, ("orchestration_pause", {"orchestration": {}})), "stream_ended_without_done"),
}
broken = pytest.mark.parametrize(("frames", "code"), BROKEN.values(), ids=BROKEN)


def _smoke(monkeypatch, frames):
    smoke = _load("post_deploy_real_chat_smoke")
    monkeypatch.setattr(smoke, "sign_in", lambda opener, base_url=None: None)
    monkeypatch.setattr(smoke, "build_opener", lambda *_handlers: Opener(frames))
    cleaned = []
    monkeypatch.setattr(smoke, "bounded_call", lambda _o, path, **_k: cleaned.append(path))
    return smoke.main(["--lane", "stream"]), cleaned


def _signed_in(monkeypatch, frames):
    _load("post_deploy_real_chat_smoke")
    walk = _load("post_deploy_signed_in_smoke")
    opener = Opener(frames)
    monkeypatch.setattr(walk, "build_opener", lambda *_handlers: opener)
    monkeypatch.setattr(walk, "login_session_cookie", lambda *_args: "synthetic")
    monkeypatch.setattr(walk.time, "sleep", lambda _s: pytest.fail("끊긴 답은 다시 묻지 않는다"))
    monkeypatch.setattr(walk, "_call", lambda _o, path, **_k: (
        200, {"authenticated": True} if path == walk.STATUS else {"conversations": []}))
    monkeypatch.setenv(walk.QA_USERNAME_ENV, "synthetic")
    monkeypatch.setenv(walk.QA_PASSWORD_ENV, "synthetic")
    return walk.main(["--chat-route", "stream"]), opener


def _daily(monkeypatch, frames):
    _load("post_deploy_real_chat_smoke")
    daily = _load("daily_real_usage_check")
    monkeypatch.setattr(daily, "_login", lambda _opener: "synthetic-cookie")
    flow, opener = daily.Flow("chat_turn"), Opener(frames)
    try:
        saved = daily.flow_chat_turn(flow, opener)
    except daily.CanaryError as exc:  # main() 이 잡아 이 흐름만 실패로 적는 예외
        flow.fail(exc.public_code)
        saved = None
    return flow, opener, saved


@broken
def test_the_deploy_smoke_fails(monkeypatch, capsys, frames, code):
    assert _smoke(monkeypatch, frames)[0] == 1
    output = capsys.readouterr().out
    assert f"REAL_CHAT=FAIL lane=stream code={code}" in output
    assert SAID[1]["delta"] not in output


@broken
def test_the_signed_in_walk_fails(monkeypatch, capsys, frames, code):
    assert _signed_in(monkeypatch, frames)[0] == 1
    captured = capsys.readouterr()
    assert code in captured.out + captured.err
    assert SAID[1]["delta"] not in captured.out + captured.err


@broken
def test_the_daily_turn_fails(monkeypatch, frames, code):
    flow, _opener, saved = _daily(monkeypatch, frames)
    assert flow.verdict == "FAIL" and flow.code.endswith(code)
    assert (flow.head, saved) == ("", None)


GOOD = (("delta", {"delta": "정상 작동"}), ("delta", {"delta": " 중입니다"}), done(turn_status="complete"))


def test_a_whole_answer_passes_everywhere_and_is_cleaned_up(monkeypatch, capsys):
    code, cleaned = _smoke(monkeypatch, GOOD)
    assert (code, cleaned) == (0, ["/api/conversations/" + CONVERSATION_ID])
    code, opener = _signed_in(monkeypatch, GOOD)
    assert code == 0
    assert [request.full_url for request in opener.requests] == ["https://chat.padiem.net/api/chat/stream"]
    flow, opener, saved = _daily(monkeypatch, GOOD)
    assert (flow.verdict, flow.head, saved) == ("PASS", "정상 작동 중입니다", CONVERSATION_ID)
    assert opener.requests[0].full_url == "https://chat.padiem.net/api/chat/stream"
    assert opener.requests[0].get_header("Cookie") == "padiem_session=synthetic-cookie"
    assert "synthetic-cookie" not in capsys.readouterr().out


def test_a_failed_turn_that_was_saved_is_cleaned_up_too(monkeypatch):
    failed = (SAID, ("error", {"error": {"code": "stream_error"}, "conversation_id": CONVERSATION_ID}))
    assert _smoke(monkeypatch, failed) == (1, ["/api/conversations/" + CONVERSATION_ID])


def test_the_deploy_smoke_can_ask_another_origin(monkeypatch):
    smoke = _load("post_deploy_real_chat_smoke")
    asked = []
    monkeypatch.setattr(smoke, "sign_in", lambda _o, base_url=None: asked.append(base_url))
    opener = Opener(GOOD)
    smoke.stream_lane(opener, base_url="http://127.0.0.1:1")
    request = opener.requests[0]
    assert asked == ["http://127.0.0.1:1"]
    assert (request.full_url, request.get_header("Origin")) == (
        "http://127.0.0.1:1/api/chat/stream", "http://127.0.0.1:1")


def test_the_pc_check_does_not_believe_a_done_while_the_run_is_unfinished(capsys):
    """흐름은 끝났다고 하지만 실행 기록이 아직 도는 중이면 PC 점검은 실패다."""
    canary = _load("pc_connector_canary")

    def call(_opener, path, **_kwargs):
        if path == canary.PAIRINGS:
            return 200, {"ok": True, "links": [
                {"state": "active", "roots": [{"state": "active", "path": "C:\\"}]}]}
        if path == canary.DEVICES:
            return 200, {"ok": True, "available": True, "selectedDeviceId": "pc_test",
                         "devices": [{"deviceId": "pc_test", "usable": True, "state": "CONNECTED"}]}
        if path.startswith("/api/claw/runs/"):
            return 200, {"ok": True, "result": {"status": "running"}}
        return 200, {}

    waited = canary.wait_for_result
    ticks = iter(range(0, 10**6, 300))
    opener = Opener((SAID, done(turn_status="complete")))
    with mock.patch.multiple(
        canary, sign_in=lambda *_a: None, bounded_call=call, build_opener=lambda *_h: opener,
        wait_for_result=lambda o, run_id, started: waited(
            o, run_id, started=0.0, clock=lambda: float(next(ticks)), sleep=lambda _s: None),
    ):
        assert canary.main(["--chat-route", "stream"]) == 1
    assert opener.requests[0].full_url.endswith("/api/chat/stream")
    assert "CANARY=FAIL" in (output := capsys.readouterr().out)
    assert "code=pc_result_wait_ceiling" in output


CONFLICT = "Failed to load resource: the server responded with a status of 409 (Conflict)"
LANE = "https://chat.padiem.net/api/orchestration"


def test_only_the_handover_409_is_let_through_the_console_rule():
    checks = _load("daily_usage_browser_checks")
    assert checks.console_ok([("console", CONFLICT, LANE)]) == (True, "none")
    still_errors = [
        ("console", CONFLICT, LANE + "/resume"),
        ("console", CONFLICT, LANE + "/cancel"),
        ("console", CONFLICT, LANE + "/status"),
        ("console", CONFLICT, "https://chat.padiem.net/api/chat/stream"),
        ("console", CONFLICT, "https://other.example/api/orchestration"),
        ("console", CONFLICT, ""),
        *[("console", CONFLICT.replace("409", status), LANE)
          for status in ("401", "403", "404", "429", "500", "503")],
        ("console", "boom", LANE),
        ("pageerror", "status of 409", ""),
    ]
    for event in still_errors:
        assert checks.console_ok([event])[0] is False, event
        # 409 하나가 함께 온 다른 오류를 덮지 않는다.
        assert len(checks._error_codes([("console", CONFLICT, LANE), event])) == 1, event


def test_every_gate_names_the_lane_that_stays():
    expected = {
        "b54-engine-production-deploy-gate.yml": ("post_deploy_real_chat_smoke.py --lane stream", 1),
        "b62-production-code-deploy-gate.yml": ("post_deploy_signed_in_smoke.py --chat-route stream", 2),
        "pc-connector-canary.yml": ("pc_connector_canary.py --chat-route stream", 1),
    }
    for name, (command, count) in expected.items():
        text = (WORKFLOWS / name).read_text(encoding="utf-8")
        assert text.count(command) == count, name
    for path in WORKFLOWS.glob("*.yml"):
        text = path.read_text(encoding="utf-8")
        assert "--lane engine" not in text and "--chat-route orchestration" not in text, path.name
