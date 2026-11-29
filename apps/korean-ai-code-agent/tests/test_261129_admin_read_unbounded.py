"""2026-11-29: the poll may name the administrator's whole-file read.

Chat sends ``read_unbounded: true`` and no ``max_bytes`` for one administrator
read. The executor accepts exactly that shape on a read dispatch and refuses
any other combination, so an older server or a malformed row keeps the
historical 6 MB envelope.
"""
from __future__ import annotations

from unittest import mock

import pytest

from kagent.local_agent_oracle_mesh_executor import (
    MAX_READ_BYTES,
    UNBOUNDED_READ_BYTES,
    OracleMeshChannelRefused,
    OracleMeshDispatch,
    OracleMeshExecutor,
    _effective_read_bound,
)

OURS = "dsp_" + "a" * 32


def _executor():
    executor = OracleMeshExecutor.__new__(OracleMeshExecutor)
    executor._carried_pairing_tags = []
    executor._reported_pairing_tags = {}
    return executor


def _poll(executor, row):
    with mock.patch.object(executor, "_poll_payload", return_value=None), \
            mock.patch.object(executor, "_post", return_value=(200, {"ok": True, "dispatch": row})), \
            mock.patch.object(executor, "_leg_for", return_value="chat"):
        return executor.poll_once()


def _read_row(**extra):
    row = {
        "dispatch_id": OURS, "nonce": "n" * 16, "node_ref": "node//X",
        "file_path": "C:/x", "command_id": "cmd_x",
        "run_id": "chat_pcq_" + "a" * 20, "kind": "read",
    }
    row.update(extra)
    return row


def _dispatch(**extra):
    values = {
        "dispatch_id": OURS, "nonce": "n" * 16, "node_ref": "node//X",
        "file_path": "C:/x", "command_id": "cmd_x",
        "run_id": "chat_pcq_" + "a" * 20, "kind": "read",
    }
    values.update(extra)
    return OracleMeshDispatch(**values)


def test_the_transport_bound_ignores_the_6mb_default_only_for_the_admin_lane():
    assert _effective_read_bound(_dispatch()) == MAX_READ_BYTES
    assert _effective_read_bound(_dispatch(max_bytes=20_000_000)) == 20_000_000
    assert _effective_read_bound(_dispatch(read_unbounded=True)) == UNBOUNDED_READ_BYTES
    assert UNBOUNDED_READ_BYTES > MAX_READ_BYTES


def test_an_unbounded_read_is_accepted_without_a_byte_bound():
    dispatch = _poll(_executor(), _read_row(read_unbounded=True))
    assert dispatch is not None
    assert dispatch.read_unbounded is True
    assert dispatch.max_bytes is None


def test_a_bounded_read_keeps_its_bound_and_is_not_unbounded():
    dispatch = _poll(_executor(), _read_row(max_bytes=20_000_000))
    assert dispatch.read_unbounded is False
    assert dispatch.max_bytes == 20_000_000


def test_a_row_naming_both_bounds_is_refused():
    with pytest.raises(OracleMeshChannelRefused):
        _poll(_executor(), _read_row(max_bytes=1, read_unbounded=True))


def test_the_flag_on_a_non_read_dispatch_is_refused():
    row = _read_row(read_unbounded=True)
    row["kind"] = "command"
    row["command_text"] = "Get-ChildItem"
    with pytest.raises(OracleMeshChannelRefused):
        _poll(_executor(), row)


def test_a_non_boolean_flag_is_refused():
    with pytest.raises(OracleMeshChannelRefused):
        _poll(_executor(), _read_row(read_unbounded="yes"))
