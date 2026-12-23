"""Queue pairing observations and account cleanup layered onto the PC directory."""
from __future__ import annotations

import asyncio
from datetime import datetime
import logging
from pathlib import Path

from app.pc_device_pairing_store import D1PcPairingStore, _user_id
from padiem_ai_core.pc_background import delete_account_background_jobs


#: Kinds whose stored operation is only the kind and its own switches or offsets. A PC
#: that is still working needs them to end its job; every other kind carries content.
_CONTENT_FREE_OPERATIONS = ("shell", "output_page", "session", "browser_act")


def _dispatch_content_cleanup_statements(db, user_id):
    """Empty what the kept replay-prevention rows still carry beside them.

    The dispatch row itself stays (its presence refuses a replay), so the rows tied to
    it by ON DELETE CASCADE are never removed by that rule and are emptied here.
    """
    owned = "dispatch_id IN (SELECT dispatch_id FROM oracle_mesh_dispatch WHERE user_id=?)"
    kinds = ",".join("?" * len(_CONTENT_FREE_OPERATIONS))
    return [
        db.prepare("DELETE FROM oracle_mesh_page_result WHERE " + owned).bind(user_id),
        db.prepare(
            "UPDATE queue_background_dispatch SET job_operation_json=NULL WHERE " + owned
            + " AND job_operation_json IS NOT NULL"
            " AND json_extract(job_operation_json,'$.op') NOT IN (" + kinds + ")"
        ).bind(user_id, *_CONTENT_FREE_OPERATIONS),
    ]


class QueuePcAccountDataStore(D1PcPairingStore):
    """Use one idempotent queue RPC for account-bound SQL and disk cleanup."""

    def __init__(self, database, *, background_jobs_directory, pc_output_store,
                 helper_report_store=None, device_keys=None):
        super().__init__(database)
        self.background_jobs_directory = (
            Path(background_jobs_directory) if background_jobs_directory else None
        )
        self.pc_output_store = pc_output_store
        self.helper_report_store = helper_report_store
        self.device_keys = device_keys

    async def complete_claim_from_observation(self, *, agent_name, mesh_node_id, now: datetime):
        link = await super().complete_claim_from_observation(
            agent_name=agent_name, mesh_node_id=mesh_node_id, now=now,
        )
        if self.device_keys is not None:
            try:
                await self.device_keys.observe_pairing(
                    agent_name=agent_name, mesh_node_id=mesh_node_id, now=now,
                )
            except Exception:
                # A failed evidence write blocks issuance. The existing pairing
                # was already recorded and its result still belongs to the caller.
                logging.getLogger(__name__).warning("pc_device_key_observation=unavailable")
        return link

    async def redeem_code(self, *, code, mesh_node_id=None, label=None, now: datetime,
                          verified=False, drives=None, install_token=None, device_kind=None,
                          device_key_registration=None, claim_user_id=None):
        if device_key_registration is not None:
            if self.device_keys is None:
                return {"outcome": "unknown"}
            return await self.device_keys.register(
                code=code, install_token=install_token, registration=device_key_registration,
                **({"claim_user_id": claim_user_id} if claim_user_id is not None else {}),
            )
        return await super().redeem_code(
            code=code, mesh_node_id=mesh_node_id, label=label, now=now, verified=verified,
            drives=drives, install_token=install_token, device_kind=device_kind,
        )

    async def seal_install_ticket(self, *, user_id, code, install_token, now):
        from pc_install_tickets import seal

        if self.device_keys is None:
            return None
        return await seal(self, user_id=user_id, code=code, install_token=install_token, now=now)

    async def open_install_ticket(self, *, handle, tag, user_id, failed, now):
        from pc_install_tickets import exchange

        if self.device_keys is None:
            return {"outcome": "unknown"}
        return await exchange(self, handle=handle, tag=tag, user_id=user_id, failed=failed, now=now)

    #: Set only while the server switch for the direct-migration ticket is on.
    direct_migration = False

    async def seal_direct_migration_ticket(self, *, user_id, link_id, device_id, now):
        from pc_direct_migration import seal

        if self.device_keys is None:
            return None
        return await seal(self, user_id=user_id, link_id=link_id, device_id=device_id,
                          now=now, enabled=self.direct_migration)

    async def claim_direct_migration(self, *, handle, device_id, registration, now):
        from pc_direct_migration import claim

        if self.device_keys is None:
            return {"outcome": "unknown"}
        return await claim(self, self.device_keys, handle=handle, device_id=device_id,
                           registration=registration, now=now, enabled=self.direct_migration)

    #: #9124 A2: origins written into the helper's direct settings; both required to start.
    direct_door_origin = None
    direct_report_origin = None

    async def start_direct_handoff(self, *, user_id, link_id, now):
        from pc_direct_handoff import start

        return await start(self, user_id=user_id, link_id=link_id, now=now,
                           enabled=self.direct_migration, door_origin=self.direct_door_origin,
                           report_origin=self.direct_report_origin)

    async def direct_handoff_output(self, *, dispatch_id, output, node, now):
        from pc_direct_handoff import on_command_output

        return await on_command_output(self, dispatch_id=dispatch_id, output=output, node=node,
                                       now=now, enabled=self.direct_migration,
                                       door_origin=self.direct_door_origin,
                                       report_origin=self.direct_report_origin)

    async def direct_handoff_finish(self, *, dispatch_id, outcome, now):
        from pc_direct_handoff import finish

        return await finish(self, dispatch_id=dispatch_id, outcome=outcome, now=now)

    async def list_codes(self, *, user_id, now, include_helper_direct=False):
        codes = await super().list_codes(user_id=user_id, now=now)
        if include_helper_direct is not True:
            return codes
        from pc_install_tickets import annotate

        return await annotate(self, user_id=user_id, codes=codes, now=now)

    async def delete_account_pc_data(self, *, user_id: str) -> bool:
        user_id = _user_id(user_id)
        if self.background_jobs_directory is None:
            raise RuntimeError("shared background jobs directory is not configured")
        if self.device_keys is not None:
            # Close admission first so an in-flight report can be drained and
            # erased before the account's dispatch identities are scrubbed.
            await self.device_keys.block_account(user_id)
        # The files are removed before deleting the account's queue rows so
        # an unavailable shared filesystem leaves them available for a retry.
        delete_account_background_jobs(self.background_jobs_directory, user_id)
        await asyncio.to_thread(self.pc_output_store.delete_account, user_id)
        if self.helper_report_store is not None:
            # While the dispatch rows still name the account: they are how its jobs are found.
            await self.helper_report_store.delete_account(user_id)
        # The next statements and the ones that take the account out of the dispatch
        # rows run without a pause in between. Stopping here is safe: the rows still
        # name the account, so a retry finds them.
        await self.db.batch(_dispatch_content_cleanup_statements(self.db, user_id))
        return await super().delete_account_pc_data(user_id=user_id)
