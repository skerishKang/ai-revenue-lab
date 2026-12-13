"""Cancellation capability wiring at the direct helper's HTTP boundary."""
import json
import threading
from types import SimpleNamespace

from claw_connect import helper_direct_jobs as direct
from claw_connect import user_helper_service
from claw_connect.helper_device_key import DeviceKey
from claw_connect.helper_door_client import DoorAnswer, HelperDoorClient


DISPATCH = "dsp_" + "a" * 32  # tier-limit-keep: 3 wire-format dispatch identifier
TOKEN = "a" * 64  # tier-limit-keep: 3 wire-format cancellation capability


def test_take_opt_in_and_legacy_and_capability_shapes():
    key = DeviceKey(node="node//test", seed=bytes(range(3, 35)))
    calls = []
    legacy = {"dispatch_id": DISPATCH, "attempt": 1, "lease_until": 1234,
              "kind": "command", "command_text": "{}", "operation": None,
              "read_only": False, "expires_at": "x"}
    current = {**legacy, "cancel_poll_url": "https://chat.invalid/cancel", "cancel_token": TOKEN}
    replies = [legacy, current]

    def post(path, headers, body):
        calls.append((path, headers, body))
        return DoorAnswer(200, {}, json.dumps({"ok": True, "job": replies.pop(0)}).encode())

    door = HelperDoorClient(key=key, post=post, spread=lambda: 0.0)
    jobs = direct.JobsDoor(door=door, key=key, take_post=post, report_post=post, cancel_host="chat.invalid")
    assert jobs.take() == ("job", legacy, None)
    assert jobs.take() == ("job", current, None)
    assert all(headers["X-Padiem-Device-Cancel"] == "1" for _, headers, _ in calls)


def test_cancel_posts_only_to_the_configured_https_host_and_fails_open():
    sent = []

    def post(path, headers, body):
        sent.append((path, headers, json.loads(body)))
        return DoorAnswer(200, {}, b'{"ok":true,"cancelled":true}')

    key = DeviceKey(node="node//test", seed=bytes(range(3, 35)))
    door = HelperDoorClient(key=key, post=post, spread=lambda: 0.0)
    jobs = direct.JobsDoor(door=door, key=key, take_post=post, report_post=post, cancel_host="chat.invalid")
    job = {"dispatch_id": DISPATCH, "cancel_token": TOKEN, "cancel_poll_url": "https://chat.invalid/cancel"}
    assert jobs.cancel(job) is True
    assert sent == [("/cancel", {"Content-Type": "application/json"}, {"dispatch_id": DISPATCH, "token": TOKEN})]
    for url in ("https://other.invalid/cancel", "http://chat.invalid/cancel",
                "https://chat.invalid/cancel?x=y", "https://user@chat.invalid/cancel",
                "https://chat.invalid:444/cancel"):
        assert jobs.cancel({**job, "cancel_poll_url": url}) is False
    assert jobs.cancel({**job, "cancel_token": "bad"}) is False
    assert len(sent) == 1


def test_stop_between_request_preparation_and_spawn_reports_without_popen(monkeypatch):
    frames = []
    finished = []
    attachment = SimpleNamespace(stop=threading.Event(), send=lambda frame: frames.append(frame) or True)

    def build(_request):
        attachment.stop.set()
        return ["not-started"]

    def must_not_spawn(*_args, **_kwargs):
        raise AssertionError("Popen must not run after cancellation")

    monkeypatch.setattr(user_helper_service, "build_argv", build)
    monkeypatch.setattr(user_helper_service.subprocess, "Popen", must_not_spawn)
    request = SimpleNamespace(request_id="req_test", cwd=None)
    assert user_helper_service._serve_streaming(
        None, request, attachment=attachment,
        on_finished=lambda status, code: finished.append((status, code)),
    ) == "refused"
    assert [frame["status"] for frame in frames] == ["started", "cancelled"]
    assert finished == [("cancelled", None)]
