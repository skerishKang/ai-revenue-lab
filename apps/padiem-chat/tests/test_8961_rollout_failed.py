"""#8961 - a run that stopped at a named stage counts as a failed rollout outcome.

The reported PC's helper stayed on an old release while the rollout count showed no failure, because the run
ended before any result word reached the install record. The record now carries `run_failed` with the release
it was installing, and the existing observation path (install record -> helper readiness -> rollout outcomes ->
summarize) must count it as `failed`. The stage word stays local to the PC and never travels on the wire.
"""
import asyncio
from datetime import datetime, timezone

import pytest

from app.d1_sqlite import SqliteD1
from app.mesh_device_drive_store import D1MeshDeviceDriveStore
from app.pc_helper_rollout import summarize
from padiem_ai_core.pc_helper_ready import HelperReadyError, validate_helper_ready
from _support.ops_audit_helpers import database

NOW = datetime(2026, 12, 4, 20, 48, tzinfo=timezone.utc)
STABLE = "a" * 64
TARGET = "b" * 64
DEVICE = "node//rollout-0"
READY = {"task_present": True, "install_dir_present": True, "pipe_open": True,
         "interactive_session": True, "helper_build": STABLE[:12],
         "helper_sha256": STABLE, "helper_version": "0.3.0-rc2"}
FAILED = {**READY, "update_result": "run_failed", "update_target_sha256": TARGET}


def test_the_wire_accepts_the_run_failed_word_and_drops_the_local_stage():
    assert validate_helper_ready(FAILED)["update_result"] == "run_failed"
    # The stage and its error stay in the install record; the closed wire rejects them rather than carry free text.
    with pytest.raises(HelperReadyError):
        validate_helper_ready({**FAILED, "update_failed_step": "replace"})
    with pytest.raises(HelperReadyError):
        validate_helper_ready({**FAILED, "update_failed_error": "replace_failed"})


def test_the_store_records_a_run_failure_against_that_release():
    db, _ = database(full=True)
    drive = D1MeshDeviceDriveStore(SqliteD1(db))

    async def run():
        assert await drive.upsert_helper_ready(device_id=DEVICE, state=FAILED, received_at=NOW)
        assert await drive.load_rollout_outcomes(sha256=TARGET) == {DEVICE: "failed"}
        # A later healthy receipt of the same release keeps the failure it recorded.
        assert await drive.upsert_helper_ready(device_id=DEVICE, state=READY, received_at=NOW)
        assert await drive.load_rollout_outcomes(sha256=TARGET) == {DEVICE: "failed"}

    try:
        asyncio.run(run())
    finally:
        db.close()


def test_the_rollout_summary_counts_it_as_failed_not_updated():
    plan = {"initialized": True, "percent": 100, "target": {"sha256": TARGET}}
    groups = summarize(plan, [DEVICE], {DEVICE}, {}, {DEVICE: "failed"})
    assert groups["internal"] == {"total": 1, "updated": 0, "failed": 1, "rollback": 0}
