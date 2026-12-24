"""#9124 files: a member's file that a read brought to the queue leaves its disk, however the read ends."""
from __future__ import annotations

import base64
import hashlib
import sys
from datetime import timedelta
from pathlib import Path

import pytest

QUEUE = Path(__file__).resolve().parents[1]
for _path in (QUEUE, QUEUE.with_name("padiem-chat"), QUEUE.parents[1] / "packages" / "padiem-ai-core",
              Path(__file__).resolve().parent / "_support"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from queue_helper_file_rig import FOLDER, Rig, run  # noqa: E402

from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402
from pc_helper_report_store import PcHelperReportStore  # noqa: E402

SOURCE = b"%PDF the member's own file"
DOCUMENT = wire.file_op_header({"v": 1, "op": "read_document", "root": FOLDER, "relative": "글.pdf", "max_bytes": 1000,
                                "select": {"mode": "extract", "offset": 0, "length": 5}}) + "x"
LISTING = wire.file_op_header({"v": 1, "op": "list", "root": FOLDER, "relative": "", "offset": 0, "page_size": 5}) + "x"


class Desk:
    """One read a helper took and has reported the file of."""

    def __init__(self, tmp_path):
        self.rig = Rig(tmp_path)
        self.reports = self.rig.app.state.pc_helper_report_store
        self.reports._now = lambda: self.rig.now
        self.rig.asked(self.rig.link(), files=6)

    async def taken(self, command=DOCUMENT):
        job = await self.rig.stage(command)
        assert (await self.rig.take(level=6))["job"]["dispatch_id"] == job
        return job

    async def report(self, job, seq, kind, data=None, final=None):
        piece = b"" if data is None else data
        return await self.reports._accept(job, seq, hashlib.sha256(piece + bytes([seq])).hexdigest(), kind, piece, final, 1)

    async def brought(self, command=DOCUMENT, *, whole=True):
        job = await self.taken(command)
        assert (await self.report(job, 1, "stdout", SOURCE))["outcome"] == "accepted"
        if whole:
            final = {"status": "ok", "exit_code": 0, "stdout_bytes": len(SOURCE), "stderr_bytes": 0,
                     "stdout_sha256": hashlib.sha256(SOURCE).hexdigest(), "stderr_sha256": hashlib.sha256(b"").hexdigest()}
            assert (await self.report(job, 2, "final", final=final))["outcome"] == "accepted"
        assert self.held(job)
        return job

    def held(self, job):
        return (self.reports.directory / (job + ".stdout")).exists()

    def later(self, **time):
        self.rig.now += timedelta(**time)

    def ends_at(self, job, moment):
        self.rig.db.execute("UPDATE oracle_mesh_dispatch SET expires_at=? WHERE dispatch_id=?", (moment, job))


@pytest.fixture()
def desk(tmp_path):
    return Desk(tmp_path)


@pytest.mark.parametrize("whole", [True, False], ids=["whole", "half"])
@pytest.mark.parametrize("ending", ["expired", "done", "failed"])
def test_a_file_whose_read_is_over_is_gone_at_the_next_cleanup(desk, whole, ending):
    """The helper left in the middle, the result was never fetched, or the member stopped it."""
    async def go():
        job = await desk.brought(whole=whole)
        await desk.reports.prune(force=True)
        assert desk.held(job)                                    # still wanted: nothing is taken early
        if ending == "expired":
            desk.ends_at(job, "2020-01-01T00:00:00.000Z")
        else:
            desk.rig.db.execute("UPDATE oracle_mesh_dispatch SET state=? WHERE dispatch_id=?", (ending, job))
        await desk.reports.prune(force=True)
        assert not desk.held(job) and await desk.reports._row(job) is None
        assert await desk.rig.commands.next_final() is None
        # A helper that comes back is told to drop its copy, and nothing lands again.
        assert await desk.report(job, 1, "stdout", SOURCE) == {"outcome": "released"} and not desk.held(job)
    run(go())


def test_after_a_restart_a_file_without_its_row_is_found_too(desk):
    async def go():
        job = await desk.brought()
        desk.rig.db.execute("DELETE FROM queue_helper_report_inbox")             # stopped between the file and its row
        again = PcHelperReportStore(desk.reports.directory, db=desk.reports.db, enabled=True, now=lambda: desk.rig.now)
        await again.prune()
        assert desk.held(job)
        desk.ends_at(job, "2020-01-01T00:00:00.000Z")
        await again.prune(force=True)
        assert not desk.held(job)
    run(go())


def test_a_whole_file_read_goes_the_same_way_and_a_listing_keeps_the_day_it_had(desk):
    async def go():
        listing = await desk.brought(LISTING)
        desk.ends_at(listing, "2020-01-01T00:00:00.000Z")
        await desk.reports.prune(force=True)
        assert desk.held(listing)
        desk.later(days=1, minutes=1)
        await desk.reports.prune(force=True)
        assert not desk.held(listing)
        from pc_helper_source_files import brings_a_file

        assert brings_a_file({"kind": "read", "command_text": None, "user_mode": 0})
        assert not brings_a_file({"kind": "command", "command_text": DOCUMENT, "user_mode": 1})
    run(go())


def test_a_recorded_result_takes_the_file_with_it_at_once(desk, monkeypatch):
    async def go():
        job = await desk.brought()
        await desk.reports.settled(job)
        assert desk.held(job)                                    # not recorded yet
        monkeypatch.setattr("pc_helper_report_store._RECORDED", "(1 OR %s IS NULL)")
        await desk.reports.settled(job)
        assert not desk.held(job)
    run(go())


def test_the_file_never_enters_the_database(desk):
    async def go():
        await desk.brought()
        told = "\n".join(desk.rig.db.iterdump())
        assert SOURCE.decode() not in told and base64.b64encode(SOURCE).decode() not in told
    run(go())

