"""What a PC's own helper says about itself, stored where every reader already looks (#9124).

The helper's versions, its update result and its drives were read from outside, through the remote
management agent, and written by the executor. Here the helper says them itself at its own signed
door. Nothing new is stored: the same two rows (``mesh_device_helper_ready``, ``mesh_device_drives``)
and the same rollout outcome are written by the same store, so no reader changes.

* The PC is the one the key belongs to: its identity is read from the link the key opened, never
  taken from the report, and the time is this server's.
* The values are display and rollout evidence. They come from a program in the user's session, so
  nothing here grants, approves or starts anything. A reported share is a candidate, as before.
* Not known stays not known: the row is marked ``reported_by: helper``, and a reader that acts on a
  missing value (the updater self-heal) leaves such a row alone.
* The helper reports when it starts and when its state changed. Somebody who needs a newer answer asks
  as before (``request_helper_refresh``, ``request_drive_refresh``); the ask rides on the helper's next
  take as ``status_wanted``, and a helper that is waiting at the jobs door is told at once. The key is on
  every take answer while this door is open, so a helper never reports to a server that has none.
* The management agent's own version is not the helper's to say. The last one known is kept.
"""
from __future__ import annotations

from app.mesh_device_drive_store import MeshDeviceDriveStoreError
from app.mesh_device_helper_ready_routes import _seed_reported_shares
from padiem_ai_core.pc_drive_inventory import DriveInventoryError, validate_drive_inventory
from padiem_ai_core.pc_helper_ready import HelperReadyError, validate_helper_own_report

from pc_helper_door_store import CONNECTS_PER_WINDOW

HELPER_STATUS_METHODS = frozenset({"report_pc_helper_status"})


class PcHelperStatusStore:
    def __init__(self, door, drives, pairing):
        self.door = door
        self.drives = drives
        self.pairing = pairing
        #: What each PC's helper was already told this server wants.
        self._told: set[tuple[str, str]] = set()

    def asked_along(self, jobs) -> None:
        """Put what this server wants to know on the answers of the jobs door."""
        take, ask_helper, ask_drives = (
            jobs.take_pc_helper_job, self.drives.request_helper_refresh, self.drives.request_drive_refresh)

        async def take_pc_helper_job(*, node, **asked):
            # Something this helper was not told yet is said now, not at the end of its wait. It is said
            # early once: a helper that cannot answer it does not ask in circles.
            news = [word for word in await self._wanted(node) if (node, word) not in self._told]
            if news:
                asked.pop("wait", None)
            reply = await take(node=node, **asked)
            if reply.get("outcome") in ("empty", "taken"):
                wanted = reply["status_wanted"] = await self._wanted(node)
                self._told = {key for key in self._told if key[0] != node} | {(node, word) for word in wanted}
                if news and reply["outcome"] == "empty":
                    reply["ask_again"] = True
            return reply

        async def tell(device_id) -> None:
            for row in await self.door.device_keys.db.prepare(
                    "SELECT link_id FROM pc_device_links WHERE mesh_node_id=? AND state='active'"
            ).bind(device_id).all():
                jobs.waiting.tell(row["link_id"])

        async def request_helper_refresh(*, device_id, **how):
            verdict = await ask_helper(device_id=device_id, **how)
            if verdict == "asked":
                await tell(device_id)
            return verdict

        async def request_drive_refresh(*, device_id):
            asked = await ask_drives(device_id=device_id)
            if asked:
                await tell(device_id)
            return asked

        jobs.take_pc_helper_job = take_pc_helper_job
        self.drives.request_helper_refresh = request_helper_refresh
        self.drives.request_drive_refresh = request_drive_refresh

    async def _wanted(self, device) -> list[str]:
        return [word for word, asked in (("helper", self.drives.requested_helper_devices),
                                         ("drives", self.drives.requested_drive_devices))
                if device in await asked()]

    async def report_pc_helper_status(self, *, node, body_sha256, device_proof, helper=None, drives=None):
        """One signed report: the helper's state, its drives, or both."""

        async def store(link_id, epoch):
            try:
                if helper is None and drives is None:
                    raise HelperReadyError("empty report")
                state = None if helper is None else validate_helper_own_report(helper)
                snapshot = None if drives is None else validate_drive_inventory(drives)
            except (HelperReadyError, DriveInventoryError):
                return {"outcome": "invalid"}, "refused", "bad_status", ""
            row = await self.door.device_keys.db.prepare(
                "SELECT mesh_node_id FROM pc_device_links WHERE link_id=?").bind(link_id).first()
            device, now = row["mesh_node_id"], self.door._now()
            if state is not None:
                await self._store_state(device, state, now)
            if snapshot is not None and await self.drives.upsert_drives(
                    device_id=device, drives=snapshot, received_at=now) is not True:
                raise MeshDeviceDriveStoreError("drive snapshot not stored")
            said = "+".join(word for word, value in (("helper", state), ("drives", snapshot))
                            if value is not None)
            return {"outcome": "stored", "server_time": epoch}, "accepted", said, ""

        return await self.door.guarded(
            kind="status", head="pc_helper_status", authorize=self.door.device_keys.authorize_status,
            per_window=CONNECTS_PER_WINDOW, node=node, body_sha256=body_sha256,
            device_proof=device_proof, work=store)

    async def _store_state(self, device, state, now) -> None:
        try:
            before = await self.drives.load_helper_ready(device_id=device)
        except MeshDeviceDriveStoreError:
            before = None  # an unreadable row is replaced by this report
        agent = before["state"].get("mesh_agent_version") if before is not None else None
        if agent is not None:
            state["mesh_agent_version"] = agent
        if await self.drives.upsert_helper_ready(
                device_id=device, state=state, received_at=now) is not True:
            raise MeshDeviceDriveStoreError("helper state not stored")
        await _seed_reported_shares(self.pairing, {"device_id": device}, state, now)


__all__ = ["HELPER_STATUS_METHODS", "PcHelperStatusStore"]
