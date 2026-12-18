"""#10034: oracle mesh busy read must not present a failed read as success.

The busy read still answers ``working: true`` so the executor never clears a
console line it cannot prove idle. A store exception now also sets ``ok: false``
and leaves one warning with the exception kind and place. The only consumer in
the repository (the executor line guard) clears a line only for status 200,
``ok: true`` and ``working: false``, so the degraded ``ok: false`` answer stays
safe and is visibly not a normal successful read.
"""
from __future__ import annotations

import json
import logging

from _support.oracle_mesh_read_return_state import (
    NODE,
    SECRET,
    History,
    Request,
    call,
    state,
)
from app import oracle_mesh_poll
from app import oracle_mesh_read_return_routes as routes


def _records(caplog, logger):
    return [record for record in caplog.records if record.name == logger.name]


def _busy_with_secret(history):
    return call(
        routes.oracle_mesh_read_busy_check,
        Request(
            {"node_ref": NODE, "dispatch_id": "dsp_" + "a" * 32},
            state(history=history),
            secret=SECRET,
        ),
    )


def test_busy_read_failure_is_marked_not_ok_and_logged(caplog):
    history = History()
    history.live_claims_raises = True
    with caplog.at_level(logging.WARNING, logger=oracle_mesh_poll._LOG.name):
        status, body, _ = _busy_with_secret(history)
    assert status == 200
    assert body == {"ok": False, "working": True, "live_claims": 1}
    records = _records(caplog, oracle_mesh_poll._LOG)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    entry = json.loads(records[0].getMessage())
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        "oracle_mesh_poll", "oracle_mesh_read_busy_check", "HistoryError")
    assert entry["at"].startswith("oracle_mesh_read_return_state.py:")
    assert entry["at"].endswith(":oracle_mesh_node_live_claims")
    assert "store will not answer" not in records[0].getMessage()


def test_busy_read_normal_paths_keep_shape_and_log_nothing(caplog):
    history = History()
    history.live_claims = 0
    with caplog.at_level(logging.WARNING, logger=oracle_mesh_poll._LOG.name):
        status, body, _ = _busy_with_secret(history)
        assert status == 200
        assert body == {"ok": True, "working": False, "live_claims": 0}

        history.live_claims = 2
        status, body, _ = _busy_with_secret(history)
        assert status == 200
        assert body == {"ok": True, "working": True, "live_claims": 2}
    assert _records(caplog, oracle_mesh_poll._LOG) == []
