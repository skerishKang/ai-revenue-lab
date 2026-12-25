"""The helper reports its own state at its own signed door (#9124).

Real Chat route, real direct door, real queue RPC, a real SQLite file. What is stored is read back
through the calls every reader already uses.
"""
from __future__ import annotations

import hashlib
import json
import secrets

import pytest
from starlette.applications import Starlette

from test_9124_helper_door import (  # noqa: F401  (make_gate is the fixture)
    DOOR_HOST, DOOR_PORT, NODE, OTHER, OWNER, SECOND_NODE, SWITCH_ON, _run, make_gate,
)

from app.direct_door import DirectDoorMiddleware
from app.pc_device_key_wire import CONNECT_PATH, JOBS_TAKE_PATH, connect_message, jobs_message, status_message
from app.pc_helper_status import HELPER_STATUS_ENV, PC_HELPER_STATUS_PATH, install_pc_helper_status
from app.queue_store_proxy import QueueBackedDriveStore
from padiem_ai_core.pc_helper_ready import (
    HELPER_FAILED_STEPS, HELPER_READY_KEYS, HelperReadyError, validate_helper_own_report, validate_helper_ready,
)
from pc_helper_door_store import CONNECTS_PER_WINDOW
from pc_helper_status_store import PcHelperStatusStore

SHA, TARGET = "a" * 64, "b" * 64
UNKNOWN = dict.fromkeys(HELPER_READY_KEYS)
HELPER = {**UNKNOWN, "pipe_open": True, "interactive_session": True, "install_dir_present": True,
          "helper_status_present": True, "helper_build": SHA[:12], "helper_sha256": SHA,
          "helper_version": "0.3.0-rc15", "auto_update": True}
DRIVES = [{"path": "C:/", "name": "", "kind": "fixed", "free_bytes": 5, "total_bytes": 9}]


async def opened(make_gate, **flags):
    """The gate with the status door on in both hosts, and one PC's key."""
    gate = make_gate(queue_jobs=True, chat_jobs=True, **flags)
    state = gate.queue.state
    state.pc_helper_status_store = PcHelperStatusStore(
        gate.door_store, state.mesh_device_drive_store, state.pc_device_pairing_store)
    assert install_pc_helper_status(gate.chat, {HELPER_STATUS_ENV: "on"}) is True
    gate.door = DirectDoorMiddleware(gate.chat, port=DOOR_PORT, doors={
        DOOR_HOST: {CONNECT_PATH, JOBS_TAKE_PATH, PC_HELPER_STATUS_PATH}})
    return gate, await gate.enrolled()


async def tell(gate, key, said, *, node=NODE, raw=None, message=status_message, path=PC_HELPER_STATUS_PATH, **options):
    body = raw if raw is not None else json.dumps({"node": node, **said}).encode("utf-8")
    headers = gate.headers(
        key, body, message=lambda at, nonce, text: message(at, nonce, hashlib.sha256(text).hexdigest()), **options)
    return await gate.post_door(headers, body, path=path)


async def stored(gate, node=NODE):
    store = QueueBackedDriveStore(gate.client)
    return (await store.load_helper_ready(device_id=node, include_versions=True),
            await store.load_drives(device_id=node))


def scenario(body):
    def test(make_gate):
        async def run():
            gate, key = await opened(make_gate)
            try:
                await body(gate, key)
            finally:
                await gate.client.aclose()
        _run(run())
    return test


@scenario
async def test_a_signed_report_is_stored_under_the_servers_pc_and_time(gate, key):
    answer = await tell(gate, key, {"helper": HELPER, "drives": DRIVES})
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"ok": True, "server_time": int(gate.now.timestamp())}
    row, drives = await stored(gate)
    assert row["device_id"] == NODE and row["helper_version"] == "0.3.0-rc15"
    assert row["received_at"] == drives["received_at"] == gate.now.isoformat().replace("+00:00", "Z")
    assert row["state"]["reported_by"] == "helper" and drives["drives"] == DRIVES


@scenario
async def test_an_update_that_failed_reaches_the_rollout_count_with_its_stage(gate, key):
    report = {**HELPER, "update_result": "run_failed", "update_target_sha256": TARGET, "update_failed_step": "replace"}
    assert (await tell(gate, key, {"helper": report})).status_code == 200
    outcomes = await QueueBackedDriveStore(gate.client).load_rollout_outcomes(sha256=TARGET)
    assert outcomes == {NODE: "failed"}
    assert (await stored(gate))[0]["state"]["update_failed_step"] == "replace"


@scenario
async def test_the_drives_alone_leave_the_helper_row_as_it_was(gate, key):
    assert (await tell(gate, key, {"drives": DRIVES})).status_code == 200
    row, drives = await stored(gate)
    assert row is None and drives["drives"] == DRIVES


@scenario
async def test_the_agent_version_the_executor_saw_is_kept(gate, key):
    agent = "2026-01-02T03:04:05.006Z"
    await QueueBackedDriveStore(gate.client).upsert_helper_ready(
        device_id=NODE, state={**HELPER, "mesh_agent_version": agent}, received_at=gate.now)
    assert (await tell(gate, key, {"helper": HELPER})).status_code == 200
    assert (await stored(gate))[0]["mesh_agent_version"] == agent


@scenario
async def test_a_reported_share_is_a_candidate_and_never_an_approval(gate, key):
    assert (await tell(gate, key, {"helper": {**HELPER, "share_candidates": ["Z:=\\\\nas\\team"]}})).status_code == 200
    kept = json.loads(gate.db.execute(
        "SELECT roots_json FROM pc_device_links WHERE mesh_node_id=?", (NODE,)).fetchone()[0])
    assert [(root["path"], root["state"]) for root in kept] == [("//nas/team", "candidate")]
    link = await gate.pairing.link_for(user_id=OWNER, mesh_node_id=NODE)
    assert link["roots"] == []


@scenario
async def test_the_key_of_another_pc_is_refused(gate, key):
    other = await gate.enrolled(owner=OTHER, node=SECOND_NODE)
    assert (await tell(gate, other, {"helper": HELPER}, node=NODE)).status_code == 404
    assert (await tell(gate, key, {"helper": HELPER}, node=SECOND_NODE)).status_code == 404
    assert await stored(gate) == (None, None) and await stored(gate, SECOND_NODE) == (None, None)


@scenario
async def test_a_number_used_once_is_refused_the_second_time(gate, key):
    nonce = secrets.token_hex(16)
    assert (await tell(gate, key, {"drives": DRIVES}, nonce=nonce)).status_code == 200
    assert (await tell(gate, key, {"drives": []}, nonce=nonce)).status_code == 404
    assert (await stored(gate))[1]["drives"] == DRIVES


@scenario
async def test_no_other_doors_signature_opens_this_one_and_this_one_opens_no_other(gate, key):
    for message in (connect_message, jobs_message):
        assert (await tell(gate, key, {"drives": DRIVES}, message=message)).status_code == 404
    bare = json.dumps({"node": NODE}).encode("utf-8")
    for path in (CONNECT_PATH, JOBS_TAKE_PATH):
        assert (await tell(gate, key, {}, raw=bare, path=path)).status_code == 404
    assert await stored(gate) == (None, None)


@scenario
async def test_an_old_signature_and_a_changed_body_are_refused(gate, key):
    assert (await tell(gate, key, {"drives": DRIVES}, offset=-121)).status_code == 404
    body = json.dumps({"node": NODE, "drives": DRIVES}).encode("utf-8")
    headers = gate.headers(
        key, body, message=lambda at, nonce, raw: status_message(at, nonce, hashlib.sha256(raw).hexdigest()))
    changed = body.replace(b'"fixed"', b'"cdrom"')
    assert (await gate.post_door(headers, changed, path=PC_HELPER_STATUS_PATH)).status_code == 404
    assert await stored(gate) == (None, None)


@pytest.mark.parametrize("change", ["state='revoked'", "paused_at='2026-12-01T00:00:00Z'", "device_keys_disabled=1"])
def test_a_disconnected_a_paused_and_a_forbidden_pc_are_refused(make_gate, change):
    async def run():
        gate, key = await opened(make_gate)
        gate.db.execute("UPDATE pc_device_links SET %s WHERE mesh_node_id=?" % change, (NODE,))
        assert (await tell(gate, key, {"helper": HELPER, "drives": DRIVES})).status_code == 404
        assert gate.count("mesh_device_helper_ready") == gate.count("mesh_device_drives") == 0
        await gate.client.aclose()
    _run(run())


@scenario
async def test_a_body_that_is_too_large_is_refused_before_the_queue_is_asked(gate, key):
    many = [{**DRIVES[0], "path": "/mount/%d" % n} for n in range(200)]
    before = gate.count("pc_device_key_nonces")
    assert (await tell(gate, key, {"drives": many})).status_code == 413
    assert gate.count("pc_device_key_nonces") == before


def _changed(**change):
    return {"helper": {**HELPER, **change}}


@pytest.mark.parametrize("said", [
    {}, {"helper": None}, {"extra": 1, "drives": DRIVES}, {"device_id": SECOND_NODE, "drives": DRIVES},
    {"received_at": "2026-01-01T00:00:00Z", "helper": HELPER},
    _changed(user_name="somebody"), _changed(mesh_agent_version="2026-01-02T03:04:05.006Z"),
    _changed(reported_by="executor"), _changed(reported_by="helper"), _changed(system_helper_present=True),
    _changed(helper_status_present=False), _changed(helper_sha256=None, helper_build=None, helper_version=None),
    _changed(pipe_open=False), _changed(interactive_session=False),
    _changed(update_result="something else"), _changed(update_failed_step="replace"),
    _changed(update_result="run_failed", update_failed_step="C:/Users/somebody"),
    {"drives": [{**DRIVES[0], "serial": "1"}]}, {"drives": [{**DRIVES[0], "path": "docs"}]}, {"drives": {}},
])
def test_an_unknown_field_or_value_is_refused_whole(make_gate, said):
    async def run():
        gate, key = await opened(make_gate)
        assert (await tell(gate, key, said)).status_code == 400
        assert await stored(gate) == (None, None)
        await gate.client.aclose()
    _run(run())


@scenario
async def test_a_pc_that_reports_too_often_is_told_to_wait(gate, key):
    for _ in range(CONNECTS_PER_WINDOW):
        assert (await tell(gate, key, {"drives": DRIVES})).status_code == 200
    refused = await tell(gate, key, {"drives": DRIVES})
    assert refused.status_code == 429 and int(refused.headers["Retry-After"]) > 0
    # The other doors keep their own turns.
    assert (await gate.connect(key)).status_code == 200


@scenario
async def test_the_audit_line_names_no_value_the_pc_sent(gate, key):
    import contextlib
    import io

    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        await tell(gate, key, {"helper": HELPER, "drives": [{**DRIVES[0], "name": "PRIVATE-LABEL"}]})
        await tell(gate, key, _changed(user_name="PRIVATE-NAME"))
    lines = [line for line in said.getvalue().splitlines() if line.startswith("pc_helper_status ")]
    assert len(lines) == 2 and "reason=helper+drives" in lines[0] and "reason=bad_status" in lines[1]
    assert "PRIVATE" not in said.getvalue() and SHA not in said.getvalue() and NODE not in said.getvalue()


def test_the_door_is_not_there_unless_both_switches_say_so(make_gate):
    async def run():
        for env in ({}, {HELPER_STATUS_ENV: "off"}, {HELPER_STATUS_ENV: "true"}):
            app = Starlette()
            app.state.pc_helper_door_enabled = True
            assert install_pc_helper_status(app, env) is False and app.router.routes == []
        assert install_pc_helper_status(Starlette(), {**SWITCH_ON, HELPER_STATUS_ENV: "on"}) is False
        # The queue's own switch is off: Chat's door says it is not available, and nothing is stored.
        gate, key = await opened(make_gate)
        gate.queue.state.pc_helper_status_store = None
        assert (await tell(gate, key, {"drives": DRIVES})).status_code == 503
        assert await stored(gate) == (None, None)
        await gate.client.aclose()
    _run(run())


def test_the_queue_opens_the_store_only_with_its_switch(tmp_path):
    from schema import open_queue
    from service import create_app

    for flags, there in (({}, False), ({"pc_helper_status": True}, False),
                         ({"pc_helper_status": True, "pc_device_keys": True, "pc_helper_door": True}, True)):
        connection, database = open_queue(str(tmp_path / ("queue-%d.sqlite3" % len(flags))))
        app = create_app(connection=database, legacy_map_lane=False, channel_secret="c" * 32,
                         output_directory=str(tmp_path / "out"), **flags)
        assert (app.state.pc_helper_status_store is not None) is there
        connection.close()


def test_the_stage_words_are_the_updaters_own():
    import re

    from app.pc_helper_update import _UPDATE_SCRIPT

    assert set(re.findall(r"\$script:Step = '([a-z_]+)'", _UPDATE_SCRIPT)) == HELPER_FAILED_STEPS


def test_an_old_report_keeps_its_shape_and_a_helper_with_nothing_readable_is_still_a_report():
    assert "reported_by" not in validate_helper_ready(UNKNOWN)
    assert validate_helper_own_report(UNKNOWN) == {**UNKNOWN, "reported_by": "helper"}
    with pytest.raises(HelperReadyError):
        validate_helper_ready({**UNKNOWN, "reported_by": "executor"})
