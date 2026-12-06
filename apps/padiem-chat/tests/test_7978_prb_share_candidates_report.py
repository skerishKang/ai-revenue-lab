"""#7978 PR-B — a PC reports share units as candidates; only an owner approves one.

The report carries share names only: no credential, folder listing or local path
has a shape on this wire. Recording a candidate grants nothing, the share address
is the authority (a mapped letter is a hint), and an unapproved share stays
outside the registered roots exactly as it did before this lane existed.
"""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from _support.migrated_db_template import apply_copied_migrations as apply_migrations
from app import mcp_gateway_execution as execution
from app.d1_sqlite import SqliteD1
from app.mesh_device_helper_ready_routes import _seed_reported_shares
from app.pc_device_pairing_store import D1PcPairingStore
from padiem_ai_core.pc_helper_ready import (
    HelperReadyError, validate_helper_ready, validate_share_candidates,
)

OWNER = "usr_" + "a" * 32
NODE = "node//mesh-share-pc"
SHARE = "//fileserver/sharename"
OTHER_SHARE = "//fileserver/other"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp() -> str:
    return _now().isoformat().replace("+00:00", "Z")


def _pairing_store(tmp_path):
    connection = sqlite3.connect(str(tmp_path / "pairing.sqlite3"), isolation_level=None)
    connection.row_factory = sqlite3.Row
    apply_migrations(connection)
    connection.execute(
        "INSERT INTO users (id, auth_provider, provider_subject, email, display_name, "
        "picture_url, created_at, updated_at) VALUES (?, 'google', 'sub_7978b', "
        "'owner@example.test', '', '', '2026-12-05T00:00:00Z', '2026-12-05T00:00:00Z')",
        (OWNER,),
    )
    return D1PcPairingStore(SqliteD1(connection)), connection


def _claim(store, agent_name):
    issued = asyncio.run(store.issue_code(user_id=OWNER, issued_at=_now() - timedelta(minutes=1)))
    return asyncio.run(store.complete_claim_from_observation(
        agent_name=agent_name.replace("{tag}", issued["install_tag"]),
        mesh_node_id=NODE, now=_now(),
    ))


def _public_link(store, link_id):
    return next(row for row in asyncio.run(store.list_links(user_id=OWNER))
                if row["link_id"] == link_id)


def test_the_wire_keeps_share_names_and_refuses_everything_else():
    assert validate_share_candidates(["Z:=\\\\fileserver\\sharename", "\\\\fileserver\\other"]) == [
        {"path": SHARE, "mapped_drive": "Z:", "label": "sharename"},
        {"path": OTHER_SHARE, "mapped_drive": None, "label": "other"},
    ]
    # One share under two letters is one candidate, and the first letter is the hint.
    assert validate_share_candidates(["Z:=\\\\fileserver\\sharename", "Y:=\\\\fileserver\\sharename"]) == [
        {"path": SHARE, "mapped_drive": "Z:", "label": "sharename"},
    ]
    # A mapping that points inside a share names the share: that whole share is the unit.
    assert validate_share_candidates(["W:=\\\\fileserver\\sharename\\team\\docs"]) == [
        {"path": SHARE, "mapped_drive": "W:", "label": "sharename"},
    ]
    # No credential, no local path, no bare server, no traversal, no free text.
    for bad in (
        ["C:/work"], ["Z:=C:/work"], ["\\\\fileserver"], ["//user:pass@fileserver/share"],
        ["//fileserver/share/../x"], ["//fileserver/sha\nre"], ["x" * 201], [""],
        ["Z:=//fileserver/sharename"] * 9, "not a list", None, [1],
    ):
        with pytest.raises(HelperReadyError):
            validate_share_candidates(bad)


def test_the_stored_shape_passes_the_wire_again_unchanged():
    """The door validates the wire once and the store re-validates what that
    produced; the canonical dict must be accepted exactly as the string was."""
    canonical = validate_share_candidates(["Z:=\\\\fileserver\\\\sharename",
                                           "\\\\fileserver\\\\other"])
    assert validate_share_candidates(canonical) == canonical
    state = validate_helper_ready({
        "task_present": True, "install_dir_present": True, "pipe_open": True,
        "interactive_session": True, "helper_build": None,
        "share_candidates": ["Z:=\\\\fileserver\\\\sharename"],
    })
    again = validate_helper_ready({
        "task_present": True, "install_dir_present": True, "pipe_open": True,
        "interactive_session": True, "helper_build": None,
        "share_candidates": state["share_candidates"],
    })
    assert again == state
    # A dict that is not the canonical shape, or whose label names another share,
    # is still refused.
    for bad in ({"path": SHARE, "mapped_drive": "Z:"},
                {"path": SHARE, "mapped_drive": "Z:", "label": "other"},
                {"path": "C:/work", "mapped_drive": None, "label": "work"},
                {"path": SHARE, "mapped_drive": 5, "label": "sharename"}):
        with pytest.raises(HelperReadyError):
            validate_share_candidates([bad])


def test_a_readiness_report_carries_share_units_without_free_text():
    state = validate_helper_ready({
        "task_present": True, "install_dir_present": True, "pipe_open": True,
        "interactive_session": True, "helper_build": None,
        "share_candidates": ["Z:=\\\\fileserver\\sharename"],
    })
    assert state["share_candidates"] == [
        {"path": SHARE, "mapped_drive": "Z:", "label": "sharename"}]
    # A report with no share is unchanged, and a broken share list refuses the report.
    quiet = validate_helper_ready({
        "task_present": None, "install_dir_present": None, "pipe_open": None,
        "interactive_session": None, "helper_build": None,
    })
    assert "share_candidates" not in quiet
    with pytest.raises(HelperReadyError):
        validate_helper_ready({
            "task_present": None, "install_dir_present": None, "pipe_open": None,
            "interactive_session": None, "helper_build": None,
            "share_candidates": ["not a share"],
        })


def test_a_reported_share_is_a_candidate_until_the_owner_approves_it(tmp_path):
    store, db = _pairing_store(tmp_path)
    try:
        link = _claim(store, "{tag} [C] MACHINE")
        candidates = validate_share_candidates(["Z:=\\\\fileserver\\sharename", "\\\\fileserver\\other"])
        assert asyncio.run(store.seed_reported_share_candidates(
            device_id=NODE, candidates=candidates, moment=_stamp())) == 1
        public = _public_link(store, link["link_id"])
        assert sorted(row["path"] for row in public["share_candidates"]) == sorted([SHARE, OTHER_SHARE])
        # A candidate is listed by its reference and never as an approved root.
        assert all(row["root_ref"].startswith("pcroot_") for row in public["share_candidates"])
        # A repeat report adds no duplicate.
        asyncio.run(store.seed_reported_share_candidates(
            device_id=NODE, candidates=candidates, moment=_stamp()))
        assert len(_public_link(store, link["link_id"])["share_candidates"]) == 2
        # Nothing is granted: the live scope is still the drive the PC declared.
        live = asyncio.run(store.link_for(user_id=OWNER, mesh_node_id=NODE))
        assert [root["path"] for root in live["roots"]] == ["C:"]
        folders = execution._registered_folder_rows(live["roots"])
        assert execution._pc_relative_inside_roots(SHARE + "/x.txt", folders) == (None, "outside")
        assert execution._pc_relative_inside_roots("Z:/sub/x.txt", folders) == (None, "outside")
        # The owner's approval makes exactly that share the scope, judged on the share.
        ref = next(row["root_ref"] for row in public["share_candidates"] if row["path"] == SHARE)
        approved = asyncio.run(store.approve_share_candidate(
            user_id=OWNER, link_id=link["link_id"], root_ref=ref, now=_now()))
        assert approved["state"] == "active" and approved["mapped_drive"] == "Z:"
        live = asyncio.run(store.link_for(user_id=OWNER, mesh_node_id=NODE))
        folders = execution._registered_folder_rows(live["roots"])
        assert execution._pc_relative_inside_roots("Z:/sub/x.txt", folders) == (
            "sharename/sub/x.txt", "inside")
        assert execution._pc_relative_inside_roots(SHARE + "/x.txt", folders) == (
            "sharename/x.txt", "inside")
        assert execution._pc_relative_inside_roots(OTHER_SHARE + "/x.txt", folders) == (
            None, "outside")
        # A local drive keeps the behaviour it had before this lane: still inside,
        # and its label is the one the claim gave it.
        drive_relative, where = execution._pc_relative_inside_roots("C:/work/report.txt", folders)
        assert where == "inside" and drive_relative.endswith("/work/report.txt")
    finally:
        db.close()


def test_an_approved_share_is_never_removed_or_duplicated_by_a_later_report(tmp_path):
    store, db = _pairing_store(tmp_path)
    try:
        link = _claim(store, "{tag} [C] MACHINE")
        both = validate_share_candidates(["Z:=\\\\fileserver\\sharename", "\\\\fileserver\\other"])
        assert asyncio.run(store.seed_reported_share_candidates(
            device_id=NODE, candidates=both, moment=_stamp())) == 1
        public = _public_link(store, link["link_id"])
        ref = next(row["root_ref"] for row in public["share_candidates"] if row["path"] == SHARE)
        asyncio.run(store.approve_share_candidate(
            user_id=OWNER, link_id=link["link_id"], root_ref=ref, now=_now()))
        live = asyncio.run(store.link_for(user_id=OWNER, mesh_node_id=NODE))
        assert SHARE in {root["path"] for root in live["roots"] if root["state"] == "active"}

        # A later report that omits the approved share adds nothing and removes nothing.
        assert asyncio.run(store.seed_reported_share_candidates(
            device_id=NODE, candidates=validate_share_candidates([OTHER_SHARE]),
            moment=_stamp())) == 0
        live = asyncio.run(store.link_for(user_id=OWNER, mesh_node_id=NODE))
        assert SHARE in {root["path"] for root in live["roots"] if root["state"] == "active"}
        # The same report again is a duplicate, not a second share record.
        asyncio.run(store.seed_reported_share_candidates(
            device_id=NODE, candidates=both, moment=_stamp()))
        live = asyncio.run(store.link_for(user_id=OWNER, mesh_node_id=NODE))
        assert [root["path"] for root in live["roots"]].count(SHARE) == 1
        assert SHARE in {root["path"] for root in live["roots"] if root["state"] == "active"}
    finally:
        db.close()


def test_a_paused_link_takes_no_new_candidates(tmp_path):
    store, db = _pairing_store(tmp_path)
    try:
        link = _claim(store, "{tag} [C] MACHINE")
        asyncio.run(store.pause_link(user_id=OWNER, link_id=link["link_id"], now=_now()))
        assert asyncio.run(store.seed_reported_share_candidates(
            device_id=NODE,
            candidates=validate_share_candidates(["Z:=\\\\fileserver\\sharename"]),
            moment=_stamp())) == 0
        assert _public_link(store, link["link_id"])["share_candidates"] == []
    finally:
        db.close()


class _Pairing:
    def __init__(self, fail=False):
        self.seeded, self._fail = [], fail

    async def seed_reported_share_candidates(self, *, device_id, candidates, moment):
        if self._fail:
            raise RuntimeError("synthetic store failure")
        self.seeded.append((device_id, candidates, moment))


def test_the_report_seeds_only_the_candidates_it_carried():
    pairing = _Pairing()
    moment = datetime(2026, 12, 5, tzinfo=timezone.utc)
    candidates = validate_share_candidates(["Z:=\\\\fileserver\\sharename"])
    asyncio.run(_seed_reported_shares(pairing, {"device_id": NODE},
                                     {"share_candidates": candidates}, moment))
    assert pairing.seeded == [(NODE, candidates, "2026-12-05T00:00:00Z")]
    # No candidates, no store call; a failed seed never fails the readiness receipt.
    asyncio.run(_seed_reported_shares(pairing, {"device_id": NODE}, {}, moment))
    assert len(pairing.seeded) == 1
    asyncio.run(_seed_reported_shares(_Pairing(fail=True), {"device_id": NODE},
                                     {"share_candidates": candidates}, moment))
