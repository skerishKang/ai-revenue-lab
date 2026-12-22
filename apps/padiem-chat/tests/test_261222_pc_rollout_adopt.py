"""버전은 관리자가 정할 때 한 번 기록한다: 읽을 때 계산하지 않고, 낮은 버전은 주지 않는다."""
from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime, timezone

import httpx
import pytest

from app import pc_helper_version_routes as routes
from app.d1_sqlite import SqliteD1
from app.mesh_device_drive_store import D1MeshDeviceDriveStore
from app.ops_audit_store import OpsAuditStore
from app.pc_device_pairing_routes import _install_helper_pair
from app.pc_device_pairing_store import D1PcPairingStore
from app.pc_helper_rollout import DEVICE_HEADER, _snapshot
from _support.ops_audit_helpers import OTHER, OWNER, database, payload, request

NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)
STAMP = "2026-12-22T00:00:00Z"
MANAGED, CUSTOMER = "node//managed-fixture", "node//customer-fixture"
ROOT = "https://downloads.padiem.net/pc-helper/"


def release(rc, pair=True):
    version = f"0.3.0-rc{rc}"
    digest = lambda part: hashlib.sha256(f"{part}{rc}".encode()).hexdigest()
    root = ROOT + version + "/"
    out = {"version": version, "sha256": digest("helper"), "download_url": root + "padiem-user-helper.exe"}
    if pair:
        body = json.dumps({"schema": 1, "version": version, "artifacts": [
            {"filename": "padiem-user-helper.exe", "sha256": digest("helper"), "size_bytes": 10},
            {"filename": "padiem-document-parser.exe", "sha256": digest("parser"), "size_bytes": 20}]}).encode()
        out.update(parser_sha256=digest("parser"), parser_download_url=root + "padiem-document-parser.exe",
                   release_manifest_sha256=hashlib.sha256(body).hexdigest(),
                   release_manifest_url=root + "pc-helper-manifest.json")
        PUBLISHED[root] = body
    return out


PUBLISHED: dict[str, bytes] = {}
RC1, RC5, RC6, RC7 = (release(rc) for rc in (1, 5, 6, 7))


class World:
    def __init__(self, state, pairing, drive, feedback, db):
        self.state, self.pairing, self.drive, self.feedback, self.db = state, pairing, drive, feedback, db

    def candidate(self, item):
        self.state.pc_pairing_user_helper_url = item["download_url"]
        self.state.pc_pairing_user_helper_sha256 = item["sha256"]
        self.state.pc_pairing_user_parser_sha256 = item.get("parser_sha256", "")
        self.state.pc_pairing_user_manifest_sha256 = item.get("release_manifest_sha256", "")

    async def save(self, target, *, stable=None, stage="all", **extra):
        row = await self.pairing.load_helper_rollout()
        assert await self.pairing.save_helper_rollout(revision=row["revision"] if row else 0, now=NOW, plan={
            "stage": stage, "percent": 25, "stable": stable and _snapshot(stable),
            "target": _snapshot(target), **extra})

    def request(self, *, user=OTHER, device=None, body=None):
        made = request(self.feedback, user=user, method="POST" if body else "GET", body=body)
        made.scope["app"].state = self.state
        if device:
            made.scope["headers"].append((DEVICE_HEADER.lower().encode(), device.encode()))
        return made

    async def offered(self, device=None):
        reply = await routes.pc_helper_version(self.request(user=None, device=device))
        return payload(reply)["version"] if reply.status_code == 200 else reply.status_code

    async def view(self):
        return payload(await routes.admin_ops_pc_versions(self.request()))["rollout"]

    async def adopt(self, *, user=OTHER, **override):
        view = await self.view()
        body = {"action": "adopt", "revision": view["revision"],
                "candidate_sha256": view["candidate"]["sha256"],
                "candidate_manifest_sha256": view["candidate"]["release_manifest_sha256"], **override}
        return await routes.admin_change_rollout(self.request(user=user, body=body))

    async def act(self, action):
        view = await self.view()
        return await routes.admin_change_rollout(self.request(body={
            "action": action, "percent": 25, "revision": view["revision"],
            "target_sha256": view["target"]["sha256"]}))

    async def report(self, device, item):
        assert await self.drive.upsert_helper_ready(device_id=device, received_at=NOW, state={
            "task_present": True, "install_dir_present": True, "pipe_open": True, "interactive_session": True,
            "helper_build": item["sha256"][:12], "helper_sha256": item["sha256"], "helper_version": item["version"]})


@pytest.fixture
def world(monkeypatch):
    db, feedback = database(full=True)
    pairing, drive = D1PcPairingStore(SqliteD1(db)), D1MeshDeviceDriveStore(SqliteD1(db))
    for index, device in enumerate((MANAGED, CUSTOMER)):
        db.execute("INSERT INTO pc_device_links (link_id,user_id,mesh_node_id,state,created_at,updated_at,managed_at)"
                   " VALUES (?,?,?,'active',?,?,?)",
                   (str(index), OWNER, device, STAMP, STAMP, STAMP if device == MANAGED else None))
    monkeypatch.setattr(routes, "_now", lambda: NOW)
    state = request(feedback, user=OTHER).app.state
    state.pc_device_pairing_store, state.mesh_device_drive_store = pairing, drive
    state.ops_audit_store = OpsAuditStore(SqliteD1(db))
    made = World(state, pairing, drive, feedback, db)
    made.candidate(RC5)

    def serve(asked):
        root, name = str(asked.url).rsplit("/", 1)
        body = PUBLISHED.get(root + "/")
        if body is None:
            return httpx.Response(404)
        if name == "pc-helper-manifest.json":
            return httpx.Response(200, content=body)
        size = 10 if name == "padiem-user-helper.exe" else 20
        return httpx.Response(200, headers={"Content-Length": str(size)})

    made.serve = serve
    state.pc_helper_candidate_transport = httpx.MockTransport(lambda asked: made.serve(asked))
    yield made
    db.close()


def test_no_recorded_row_gives_nothing_to_any_pc(world):
    async def run():
        for device in (None, MANAGED, CUSTOMER, "unknown"):
            assert await world.offered(device) == 503
        assert await _install_helper_pair(world.state) is None
    asyncio.run(run())


def test_a_changed_candidate_alone_changes_no_offer(world):
    async def run():
        await world.save(RC5, stable=RC1)
        before = [await world.offered(d) for d in (None, MANAGED, CUSTOMER)]
        assert before == [RC5["version"]] * 3
        world.candidate(RC6)
        assert [await world.offered(d) for d in (None, MANAGED, CUSTOMER)] == before
        assert await _install_helper_pair(world.state) == (RC5["download_url"], RC5["sha256"])
    asyncio.run(run())


def test_adoption_starts_with_internal_pcs_and_is_audited_once(world):
    async def run():
        await world.save(RC5, stable=RC1)
        world.candidate(RC6)
        view = await world.view()
        assert (view["stage"], view["target"]["version"]) == ("all", RC5["version"])
        assert (view["candidate"]["version"], view["candidate"]["refusal"]) == (RC6["version"], None)
        assert (await world.adopt()).status_code == 200
        assert [await world.offered(d) for d in (MANAGED, CUSTOMER, None)] == [
            RC6["version"], RC5["version"], RC5["version"]]
        view = await world.view()
        assert (view["stage"], view["stable"]["version"], view["candidate"]) == ("internal", RC5["version"], None)
        assert view["parser_previous_verified"] is True
        rows = [r for r in await world.state.ops_audit_store.list_recent() if r["action"] == "helper_rollout_change"]
        assert [(r["target_id"], r["detail"]["change"], r["detail"]["stage"]) for r in rows] == [
            (RC6["version"], "adopt", "internal")]
    asyncio.run(run())


def test_the_first_record_also_starts_with_internal_pcs(world):
    async def run():
        assert (await world.view())["candidate"]["refusal"] is None
        assert (await world.adopt()).status_code == 200
        assert [await world.offered(d) for d in (MANAGED, CUSTOMER, None)] == [RC5["version"], 503, 503]
        assert await _install_helper_pair(world.state) is None
        assert (await world.act("next")).status_code == 200
        assert (await world.act("next")).status_code == 200
        assert [await world.offered(d) for d in (MANAGED, CUSTOMER, None)] == [RC5["version"]] * 3
    asyncio.run(run())


@pytest.mark.parametrize("recorded", [False, True])
def test_two_administrators_adopting_at_once_only_one_succeeds(world, recorded):
    async def run():
        if recorded:
            await world.save(RC5, stable=RC1)
            world.candidate(RC6)
        # Both read the same revision before either writes; the clock is the same millisecond.
        both, gate = asyncio.Barrier(2), world.pairing.save_helper_rollout

        async def together(**kwargs):
            await both.wait()
            return await gate(**kwargs)

        world.pairing.save_helper_rollout = together
        replies = await asyncio.gather(world.adopt(), world.adopt())
        assert sorted(r.status_code for r in replies) == [200, 409]
        rows = [r for r in await world.state.ops_audit_store.list_recent() if r["action"] == "helper_rollout_change"]
        assert len(rows) == 1
    asyncio.run(run())


def test_a_paused_rollout_stays_paused_after_adoption(world):
    async def run():
        await world.save(RC6, stable=RC5, stage="paused")
        world.candidate(RC7)
        assert (await world.adopt()).status_code == 200
        view = await world.view()
        assert (view["stage"], view["target"]["version"], view["stable"]["version"]) == (
            "paused", RC7["version"], RC5["version"])
        assert view["parser_previous_verified"] is False
        assert await world.offered(MANAGED) == RC5["version"]
    asyncio.run(run())


@pytest.mark.parametrize("stage", ["all", "internal", "paused"])
def test_a_pc_is_never_given_less_than_it_already_runs(world, stage):
    async def run():
        # The row still names older releases while this PC already runs rc7.
        await world.save(RC6, stable=RC5, stage=stage)
        world.candidate(RC7)
        await world.report(MANAGED, RC7)
        await world.report(CUSTOMER, RC1)
        assert await world.offered(MANAGED) == 503
        assert await world.offered(CUSTOMER) == (RC6 if stage == "all" else RC5)["version"]
        assert (await world.adopt()).status_code == 200
        assert await world.offered(MANAGED) == (503 if stage == "paused" else RC7["version"])
    asyncio.run(run())


@pytest.mark.parametrize("candidate", [RC5, RC1, {**RC5, "sha256": "9" * 64}])
def test_only_a_newer_candidate_is_adopted(world, candidate):
    async def run():
        await world.save(RC5, stable=RC1)
        view = await world.view()
        world.candidate(candidate)
        reply = await world.adopt(revision=view["revision"], candidate_sha256=candidate["sha256"],
                                  candidate_manifest_sha256=candidate["release_manifest_sha256"]) \
            if (await world.view())["candidate"] else None
        if reply is None:
            assert candidate is RC5  # the recorded target itself is nothing to adopt
            return
        assert (reply.status_code, payload(reply)["error"]) == (409, "candidate_not_newer")
        assert (await world.pairing.load_helper_rollout())["revision"] == view["revision"]
    asyncio.run(run())


def _adopt_body(item, revision=1):
    return {"action": "adopt", "revision": revision, "candidate_sha256": item["sha256"],
            "candidate_manifest_sha256": item.get("release_manifest_sha256")}


@pytest.mark.parametrize("drop", ["parser_sha256", "release_manifest_sha256", "both"])
def test_half_a_pair_or_no_pair_is_refused(world, drop):
    async def run():
        await world.save(RC5, stable=RC1)
        half = dict(RC6)
        for key in ("parser_sha256", "release_manifest_sha256") if drop == "both" else (drop,):
            half.pop(key)
        world.candidate(half)
        reply = await routes.admin_change_rollout(world.request(body=_adopt_body(half)))
        assert (reply.status_code, payload(reply)["error"]) == (409, "candidate_incomplete")
        assert (await world.pairing.load_helper_rollout())["plan"]["target"] == _snapshot(RC5)
        assert await _install_helper_pair(world.state) != (RC6["download_url"], RC6["sha256"])
    asyncio.run(run())


@pytest.mark.parametrize("fault,status,error", [
    ("missing", 409, "candidate_files_mismatch"), ("other-manifest", 409, "candidate_files_mismatch"),
    ("no-parser", 409, "candidate_files_mismatch"), ("short-parser", 409, "candidate_files_mismatch"),
    ("down", 503, "rollout_unavailable"), ("unreachable", 503, "rollout_unavailable")])
def test_files_that_are_not_the_published_pair_are_refused(world, fault, status, error):
    real = world.serve

    def serve(asked):
        name = str(asked.url).rsplit("/", 1)[1]
        if fault == "unreachable":
            raise httpx.ConnectError("offline")
        if fault == "down":
            return httpx.Response(502)
        if fault == "missing" or (fault == "no-parser" and "parser" in name):
            return httpx.Response(404)
        if fault == "other-manifest" and name.endswith(".json"):
            return httpx.Response(200, content=PUBLISHED[ROOT + RC7["version"] + "/"])
        if fault == "short-parser" and "parser" in name:
            return httpx.Response(200, headers={"Content-Length": "19"})
        return real(asked)

    async def run():
        await world.save(RC5, stable=RC1)
        world.candidate(RC6)
        world.serve = serve
        reply = await world.adopt()
        assert (reply.status_code, payload(reply)["error"]) == (status, error)
        assert (await world.pairing.load_helper_rollout())["revision"] == 1
    asyncio.run(run())


def test_a_manifest_naming_other_files_is_refused(world):
    body = json.dumps({"schema": 1, "version": RC6["version"], "artifacts": [
        {"filename": "padiem-user-helper.exe", "sha256": "8" * 64, "size_bytes": 10},
        {"filename": "padiem-document-parser.exe", "sha256": RC6["parser_sha256"], "size_bytes": 20}]}).encode()
    wrong = {**RC6, "release_manifest_sha256": hashlib.sha256(body).hexdigest()}

    async def run():
        await world.save(RC5, stable=RC1)
        world.candidate(wrong)
        real = world.serve
        world.serve = lambda asked: httpx.Response(200, content=body) if str(asked.url).endswith(".json") else real(asked)
        assert payload(await world.adopt())["error"] == "candidate_files_mismatch"
    asyncio.run(run())


def test_adoption_needs_the_administrator_and_the_candidate_that_was_shown(world):
    async def run():
        await world.save(RC5, stable=RC1)
        world.candidate(RC6)
        assert (await world.adopt(user=None)).status_code == 401
        assert (await world.adopt(user=OWNER)).status_code == 403
        for changed in ({"revision": 0}, {"candidate_sha256": "7" * 64}, {"candidate_manifest_sha256": "7" * 64}):
            assert payload(await world.adopt(**changed))["error"] == "rollout_changed"
        assert (await world.adopt(percent=5)).status_code == 400
        assert (await world.pairing.load_helper_rollout())["revision"] == 1
    asyncio.run(run())


def test_rows_written_before_this_change_are_still_read(world):
    async def run():
        # Helper-only snapshots and no parser_previous_verified key.
        await world.save(release(5, pair=False), stable=release(1, pair=False))
        world.candidate(RC6)
        assert await world.offered(CUSTOMER) == "0.3.0-rc5"
        assert (await world.view())["parser_previous_verified"] is False
        assert (await world.adopt()).status_code == 200
        assert await world.offered(CUSTOMER) == "0.3.0-rc5"
    asyncio.run(run())


def test_an_unreadable_row_gives_nothing(world):
    async def run():
        await world.save(RC5, stable=RC1)
        world.db.execute("UPDATE pc_helper_rollout SET plan_json='{\"stage\":\"all\"}'")
        assert await world.offered(MANAGED) == 503
        assert await _install_helper_pair(world.state) is None
    asyncio.run(run())


def test_a_raised_minimum_withholds_an_older_row_until_a_newer_one_is_adopted(world, monkeypatch):
    async def run():
        await world.save(RC5, stable=RC1)
        world.candidate(RC6)
        monkeypatch.setattr(routes, "MIN_SUPPORTED_VERSION", RC6["version"])
        assert await world.offered(CUSTOMER) == 503
        assert (await world.adopt()).status_code == 200
        assert await world.offered(CUSTOMER) == RC6["version"]
    asyncio.run(run())


def test_maintenance_uses_the_recorded_release_and_waits_on_install(world):
    from app.pc_helper_maintenance import maintenance_candidate
    from app.pc_helper_rollout import load_plan
    from app.pc_helper_version_routes import helper_manifest

    async def run():
        await world.save(RC5, stable=RC1)
        world.candidate(RC6)
        rollout = await load_plan(world.state, helper_manifest(world.state))
        seen = {"device_id": MANAGED, "received_at": NOW.isoformat(), "state": {
            "helper_status_present": False, "task_present": False, "install_dir_present": False,
            "pipe_open": False, "interactive_session": True}}
        env = {"PADIEM_PC_HELPER_AUTO_UPDATE_ENABLED": "1", "PADIEM_PC_HELPER_AUTO_INSTALL_ENABLED": "1"}
        facts = dict(env=env, device_id=MANAGED, observation=seen, manifest=rollout["target"], now=NOW)
        assert maintenance_candidate(rollout=rollout, **facts) == (None, "candidate_pending")
        fixed, _ = maintenance_candidate(rollout={**rollout, "candidate_pending": False}, **facts)
        assert fixed[0] == "install"
    asyncio.run(run())
