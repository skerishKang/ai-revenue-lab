"""Maintenance must distinguish final link refusal from uncertain writes."""
import asyncio

import pytest

from app import oracle_mesh_dispatch as dispatch
from app import pc_helper_maintenance_host as host
from _support.maintenance_host_fixture import ENV, rig


@pytest.mark.parametrize("failure", ["refused", "error"])
def test_final_link_failure_before_queue_is_precontact(rig, monkeypatch, failure):
    app, queue, history, flags, store, db = rig

    async def final_link(*args, **kwargs):
        if failure == "error":
            raise RuntimeError("link store unavailable")
        return (403, "oracle_mesh_command_unverified")

    monkeypatch.setattr(dispatch, "final_link_denial", final_link)
    asyncio.run(host.maintenance_round(app, ENV, store))
    assert not history.rows
    row = db.execute("SELECT status, outcome, proof FROM pc_helper_maintenance_jobs").fetchone()
    assert (row["status"], row["outcome"], row["proof"]) == (
        "terminal", "precontact_refused", "no_dispatch_row")
