"""A PC on the direct path is connected while its own helper keeps asking (#9124).

The presence receipt is written by the executor from what the remote management agent says. A PC
whose helper takes its own jobs needs neither, so this store answers ``load`` for such a PC from
the helper's signed requests. Which record is believed is decided in one place,
``app.mesh_presence_rule.choose_presence``; every reader (the screen, the PC choice, the device
list, the check before a job is sent) already reads through this ``load`` and follows it.

* The time is the key store's: a verified take or report of a live link. A busy helper that has no
  room left stops asking and only reports, so both count. A knock at the connect door does not: a
  helper that knocks and never asks cannot be given work.
* It is kept in memory, one number per link. The queue is one process, and after a restart the
  times are read back from the used-signature rows, which outlive it, so a restart does not turn
  a running PC offline.
* Nothing is written and no table changes. The executor's receipts are stored as before.
"""
from __future__ import annotations

from datetime import datetime, timezone

from app.mesh_presence_rule import choose_presence

from pc_device_key_store import REPORT_SKEW_SECONDS

#: The live links of one PC that hold a direct-path key. A paused link keeps its key and stays on
#: the direct path; a revoked link or a forbidden key does not. A phone is not judged here.
_DIRECT_LINKS = """
    SELECT l.link_id FROM pc_device_links AS l JOIN pc_device_keys AS k ON k.link_id=l.link_id
    WHERE l.mesh_node_id=? AND l.state='active' AND l.device_keys_disabled=0
      AND COALESCE(l.device_kind,'')<>'phone'
"""

#: A used signature is kept until its own time plus the allowed skew.
_LAST_SIGNED = "SELECT link_id, MAX(expires_at) FROM pc_device_key_nonces GROUP BY link_id"


class HelperPresenceStore:
    def __init__(self, receipts, device_keys, *, now=None):
        self._receipts = receipts
        self._keys = device_keys
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.upsert = receipts.upsert
        for link_id, kept_until in device_keys.db.connection.execute(_LAST_SIGNED).fetchall():
            device_keys.note_working(link_id, int(kept_until) - REPORT_SKEW_SECONDS)

    async def load(self, device_id):
        receipt = await self._receipts.load(device_id)
        links = await self._keys.db.prepare(_DIRECT_LINKS).bind(device_id).all()
        asked = [at for link in links
                 if (at := self._keys.last_working.get(link["link_id"])) is not None]
        return choose_presence(
            receipt, device_id=device_id, direct=bool(links),
            asked_at=datetime.fromtimestamp(max(asked), timezone.utc) if asked else None,
            now=self._now())


__all__ = ["HelperPresenceStore"]
