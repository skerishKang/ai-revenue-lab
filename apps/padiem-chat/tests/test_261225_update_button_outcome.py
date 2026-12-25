"""The update buttons tell what the PC did, and the server's setting follows the PC's.

A queued command is not a done one: the answer waits for the row the PC itself finished.
"""
import asyncio
import json

import pytest

from app import pc_helper_update_routes as routes
from _support.update_routes_fixture import DEVICE, RAN, History, body, setup  # noqa: F401

PENDING = {"state": "pending", "exit_code": None}
#: The PC refused it, the PC ran it and it failed, nobody knows how it ended.
NOT_RUN = ({"state": "failed", "exit_code": None, "termination": "not_executed"},
           {"state": "done", "exit_code": None, "termination": "not_executed"},
           {"state": "done", "exit_code": 1, "termination": "exited"}, None)


def press(req, payload):
    req.payload = payload
    return asyncio.run(routes.change_update(req))


@pytest.mark.parametrize("row", NOT_RUN)
@pytest.mark.parametrize("payload", [{"action": "update"}, {"action": "auto", "enabled": False}])
def test_a_command_the_pc_did_not_run_is_a_failure_and_changes_nothing(setup, row, payload):  # noqa: F811
    req, store, sent = setup
    req.app.state.history_store = History(PENDING, row)
    answer = press(req, payload)
    assert (answer.status_code, body(answer)["error"]["code"]) == (502, "pc_update_not_run")
    assert len(sent) == 1 and store.writes == [] and store.row["auto_helper_update"] == 1


def test_the_setting_is_written_only_after_the_pc_took_it(setup):  # noqa: F811
    req, store, _ = setup
    req.app.state.history_store = history = History(PENDING, ConnectionError("queue"), PENDING, RAN)
    answer = press(req, {"action": "auto", "enabled": False})
    assert answer.status_code == 200 and body(answer) == {"ok": True, "state": "applied"}
    assert history.reads == 4 and set(history.readers) == {"alice"} and store.writes == [{"auto": False}]


def test_a_pc_that_never_takes_it_ends_with_the_commands_own_time(setup):  # noqa: F811
    req, store, _ = setup
    req.seconds = -1
    req.app.state.history_store = History(PENDING)
    assert body(press(req, {"action": "auto", "enabled": False}))["error"]["code"] == "pc_update_not_run"
    assert store.writes == []


def test_a_slow_pc_is_told_as_waiting_and_its_setting_still_arrives(setup, monkeypatch):  # noqa: F811
    req, store, _ = setup
    req.app.state.history_store = history = History(PENDING)
    monkeypatch.setattr(routes, "HELPER_WAIT_SECONDS", 0.05)
    req.payload = {"action": "auto", "enabled": False}

    async def run():
        answer = await routes.change_update(req)
        assert answer.status_code == 200 and body(answer) == {"ok": True, "state": "working"}
        assert store.writes == []
        history.rows = [RAN]
        for _ in range(200):
            if store.writes:
                break
            await asyncio.sleep(0.01)
        assert store.writes == [{"auto": False}]

    asyncio.run(run())


def test_a_slow_update_is_told_as_waiting_and_is_not_watched_any_longer(setup, monkeypatch):  # noqa: F811
    req, store, _ = setup
    req.app.state.history_store = history = History(PENDING)
    monkeypatch.setattr(routes, "HELPER_WAIT_SECONDS", 0.05)
    req.payload = {"action": "update"}

    async def run():
        answer = await routes.change_update(req)
        assert answer.status_code == 200 and body(answer) == {"ok": True, "state": "working"}
        seen = history.reads
        await asyncio.sleep(0.2)
        assert history.reads == seen and store.writes == []

    asyncio.run(run())


def test_every_account_with_a_link_may_update_a_shared_pc_but_not_set_it(setup):  # noqa: F811
    req, store, sent = setup
    store.owners = ["alice", "bob"]
    assert body(asyncio.run(routes.list_updates(req)))["devices"][0]["shared"] is True
    assert press(req, {"action": "update"}).status_code == 200
    assert sent[-1]["wire"]["device_id"] == DEVICE
    assert body(press(req, {"action": "auto", "enabled": False}))["error"]["code"] == "pc_update_shared"
    assert len(sent) == 1 and store.writes == []
    store.owners = ["alice"]
    assert body(asyncio.run(routes.list_updates(req)))["devices"][0]["shared"] is False


def test_a_failed_look_at_the_accounts_does_not_hide_the_list(setup, monkeypatch):  # noqa: F811
    req, store, _ = setup

    async def broken(*, device_id):
        raise ConnectionError("queue")

    monkeypatch.setattr(store, "device_scope", broken)
    assert body(asyncio.run(routes.list_updates(req)))["devices"][0]["shared"] is False
    assert press(req, {"action": "auto", "enabled": False}).status_code == 503 and store.writes == []


def test_only_the_exact_envelope_opens_the_exception():
    good = routes.control_command(version="0.4.0")
    assert routes.is_control_command(good)
    frame = json.loads(good)
    text = frame["command"]
    near = [text, good + " ", " " + good, json.dumps(frame), json.dumps([good]), "{}", "null", "[" * 5000, None, b"x"]
    near += [routes._material(changed) for changed in (
        "whoami", text + ";whoami", "whoami;" + text, text.replace("0.4.0", "0.4.0';whoami;'"),
        text.replace("0.4.0", "latest"), text.replace("PadiemUserHelperUpdater", "OtherTask"))]
    near += [json.dumps({**frame, **change}, separators=(",", ":")) for change in (
        {"shell": "cmd"}, {"cwd": "C:\\"}, {"timeout_seconds": 5}, {"distro": "x"}, {"session_input": "x"})]
    assert [value for value in near if routes.is_control_command(value)] == []
