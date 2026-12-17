"""#10021 — the alias proof still denies, and an unexpected error leaves its kind and place.

KeyError and ValueError are a stored row of the wrong shape and deny silently. A TypeError
or AttributeError is a code fault (a call whose arguments no longer match) and is logged.
"""
import json
import logging
from types import SimpleNamespace

import pytest

from app.pc_command_scope_recovery import _verified_alias, final_link_denial

LOGGER = "app.pc_command_scope_recovery"
SECRET = "acct-secret-9"
SID = "S-1-5-21-9999999999-8888888888-7777777777-1001"


def _source(*, raises):
    def node_for(*, device_id):
        return "mesh.node"

    def device_scope(*, device_id):
        return {"account_ref": SECRET, "device_id": "device.one"}

    def target_for(*, account_ref, device_id):
        raise raises

    return SimpleNamespace(
        mesh_node_ref_for_device=node_for, device_scope=device_scope, command_target=target_for)


def _call(source):
    return _verified_alias(source, owner_id="owner-one", account_ref=SECRET,
                           device_id="device.one", node_id="mesh.node")


def test_unexpected_error_denies_and_logs_kind_and_place_only(caplog):
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert _call(_source(raises=RuntimeError(f"{SECRET} {SID}"))) is False
    assert len(caplog.records) == 1
    record = caplog.records[0]
    message = record.getMessage()
    entry = json.loads(message)
    assert entry["event"] == "pc_command_scope_recovery"
    assert entry["stage"] == "verified_alias"
    assert entry["exception"] == "RuntimeError"
    assert entry["at"].endswith(":target_for")
    for leaked in (SECRET, SID, "owner-one", "device.one", "mesh.node", "RuntimeError "):
        assert leaked not in message


@pytest.mark.parametrize("error", [KeyError("row"), ValueError("row")])
def test_expected_shape_error_denies_without_a_log(caplog, error):
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert _call(_source(raises=error)) is False
    assert caplog.records == []


@pytest.mark.parametrize("error", [TypeError(SECRET), AttributeError(SECRET)])
def test_code_fault_error_denies_and_logs_kind_and_place_only(caplog, error):
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert _call(_source(raises=error)) is False
    assert len(caplog.records) == 1
    message = caplog.records[0].getMessage()
    entry = json.loads(message)
    assert entry == {"event": "pc_command_scope_recovery", "stage": "verified_alias",
                     "exception": type(error).__name__, "at": entry["at"]}
    assert entry["at"].startswith("test_10021_verified_alias_logging.py:")
    assert entry["at"].endswith(":target_for")
    assert SECRET not in message


def test_an_argument_mismatch_type_error_is_logged_and_denied(caplog):
    # The case that was hidden as 409: a source method that no longer takes the keyword
    # the proof passes. The TypeError is raised by the call itself, inside the proof.
    source = SimpleNamespace(
        mesh_node_ref_for_device=lambda *, device_id: "mesh.node",
        device_scope=lambda *, device_id: {"account_ref": SECRET, "device_id": "device.one"},
        command_target=lambda *, device_id: {"device_id": device_id},
    )
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert _call(source) is False
    assert len(caplog.records) == 1
    message = caplog.records[0].getMessage()
    entry = json.loads(message)
    assert entry["exception"] == "TypeError"
    filename, line, function = entry["at"].split(":")
    assert filename == "pc_command_scope_recovery.py"
    assert line.isdigit()
    assert function == "_verified_alias"
    for leaked in (SECRET, "owner-one", "device.one", "mesh.node", "account_ref", "keyword"):
        assert leaked not in message


def test_a_plain_mismatch_denies_without_a_log(caplog):
    source = SimpleNamespace(
        mesh_node_ref_for_device=lambda *, device_id: "mesh.other",
        device_scope=lambda *, device_id: None,
        command_target=lambda *, account_ref, device_id: None,
    )
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert _call(source) is False
    assert caplog.records == []


@pytest.mark.asyncio
async def test_final_link_denial_still_denies_when_the_proof_raises(caplog):
    async def links(*, user_id):
        return [{"link_id": "link-a", "mesh_node_id": "mesh.node"}]

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(list_helper_update_preferences=links))))
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        denial = await final_link_denial(
            request, owner_id="owner-one", required=True,
            source=_source(raises=RuntimeError(SECRET)), account_ref=SECRET,
            target={"device_id": "device.one", "node_ref": "mesh.node"})
    assert denial == (409, "pc_connection_required")
    assert [json.loads(r.getMessage())["exception"] for r in caplog.records] == ["RuntimeError"]
    assert all(SECRET not in r.getMessage() for r in caplog.records)
