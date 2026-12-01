"""#헝거8: cached drive inventory rides the owner's existing pairing response.

The pairing list already asks the Mesh store about each own link. It now also
projects that store's cached drive snapshot (#9301) so the screen can show a
second line without requesting anything else. A missing snapshot stays
``pending`` and a broken snapshot stays ``unavailable``; neither ever issues an
executor refresh or fails the list itself.
"""
from __future__ import annotations

from _support.pc_device_pairing import NODE, OTHER, OWNER, app_with, client, run, store

LINK_LABEL = "PADIEM-COMMAND"
SNAPSHOT = [
    {"path": "C:", "name": "Windows", "kind": "fixed",
     "free_bytes": 100, "total_bytes": 200},
    {"path": "D:", "name": "Data", "kind": "fixed",
     "free_bytes": None, "total_bytes": None},
]
STAMP = "2026-12-02T01:20:00Z"


class FakeDriveStore:
    def __init__(self, snapshot=None, *, broken=False):
        self.snapshot = snapshot
        self.broken = broken
        self.calls = []
        self.refresh_calls = 0

    async def load_drives(self, *, device_id):
        self.calls.append(device_id)
        if self.broken:
            raise RuntimeError("drive store down")
        if self.snapshot is None:
            return None
        return {"device_id": device_id, "drives": [dict(row) for row in self.snapshot],
                "received_at": STAMP}

    async def request_drive_refresh(self, *, device_id):
        self.refresh_calls += 1
        return False


def _app_with_link(drive_store):
    pairing = store()
    app = app_with(pairing)
    issued = run(pairing.issue_code(user_id=OWNER, issued_at=_now()))
    run(pairing.redeem_code(
        code=issued["code"], mesh_node_id=NODE, label=LINK_LABEL, now=_now()))
    app.state.mesh_device_drive_store = drive_store
    return app


def _now():
    from _support.pc_device_pairing import _now as now
    return now()


def _listed(app, *, user_id=OWNER):
    async def read():
        async with client(app, user_id=user_id) as session:
            return (await session.get("/api/pc/pairings")).json()
    return run(read())


def test_a_reported_drive_list_is_projected_on_that_own_row():
    drive_store = FakeDriveStore(SNAPSHOT)
    listed = _listed(_app_with_link(drive_store))
    assert listed["ok"] is True
    assert len(listed["links"]) == 1
    link = listed["links"][0]
    assert link["label"] == LINK_LABEL
    assert link["drivesStatus"] == "ready"
    assert [row["path"] for row in link["drives"]] == ["C:", "D:"]
    assert link["drives"][0] == SNAPSHOT[0]
    assert link["drivesUpdatedAt"] == STAMP
    assert drive_store.calls == [NODE]
    # The list is a read: it never asks the PC to re-read its inventory.
    assert drive_store.refresh_calls == 0


def test_an_unreported_drive_list_stays_pending():
    drive_store = FakeDriveStore(None)
    link = _listed(_app_with_link(drive_store))["links"][0]
    assert link["drivesStatus"] == "pending"
    assert "drives" not in link
    assert drive_store.refresh_calls == 0


def test_an_unreadable_drive_store_stays_optional_not_fatal():
    drive_store = FakeDriveStore(None, broken=True)
    listed = _listed(_app_with_link(drive_store))
    assert listed["ok"] is True
    assert listed["links"][0]["drivesStatus"] == "unavailable"
    assert "drives" not in listed["links"][0]


def test_the_projection_never_leaks_another_account():
    drive_store = FakeDriveStore(SNAPSHOT)
    app = _app_with_link(drive_store)
    other = _listed(app, user_id=OTHER)
    assert other["links"] == []
    # With no row of that account's own there is not even a drive read.
    assert drive_store.calls == []