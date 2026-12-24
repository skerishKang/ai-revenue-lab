"""The real queue app on a real SQLite file, for the helper's file reads and changes (#9124 files).

Only the signed key check is replaced: a take is asked for a link that is already verified.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
from datetime import datetime, timezone

from schema import open_queue
from service import create_app

OWNER, OTHER = "usr_" + "1" * 32, "usr_" + "4" * 32
NODE = "node//helper-direct-alpha"
STAMP, FUTURE = "2026-01-01T00:00:00Z", "2099-01-01T00:00:00Z"
FOLDER = "D:/문서"


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


class Rig:
    def __init__(self, tmp_path, *, files=True, commands=True, cancel_poll=True, browser=False, writes=False):
        self.db = open_queue(str(tmp_path / "queue.sqlite3"))[0]
        self.app = create_app(
            connection=self.db, legacy_map_lane=False, channel_secret=secrets.token_hex(32),
            service_secret=secrets.token_hex(32), pc_device_keys=True, pc_helper_door=True,
            pc_helper_jobs=True, helper_report=True, pc_helper_commands=commands,
            cancel_poll=cancel_poll, pc_helper_browser=browser, pc_helper_files=files,
            pc_helper_file_writes=writes,
            public_base_url="https://chat.invalid", background_jobs_directory=str(tmp_path / "jobs"),
            output_directory=str(tmp_path / "outputs"))
        state = self.app.state
        self.history, self.jobs, self.commands = (
            state.history_store, state.pc_helper_job_store, state.pc_helper_command_store)
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self.jobs.door._now = lambda: self.now
        self.verified = {}

        async def authorize(*, node, body_sha256, device_proof):
            return {"outcome": "verified", "link_id": self.verified[node]}

        self.jobs.door.device_keys.authorize_take = authorize

    def link(self, *, owner=OWNER, node=NODE, roots=(FOLDER,), managed=True, state="active",
             paused=False, keys=True, disabled=0, root_state="active"):
        link_id = "pclink_" + secrets.token_hex(16)
        rows = [{"root_ref": "r%d" % index, "label": "문서%d" % index, "path": path, "state": root_state,
                 "approved_at": STAMP, "revoked_at": None} for index, path in enumerate(roots)]
        self.db.execute(
            "INSERT INTO pc_device_links(link_id,user_id,mesh_node_id,label,state,roots_json,created_at,"
            "updated_at,paused_at,managed_at,device_keys_disabled) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (link_id, owner, node, "사무실 PC", state, json.dumps(rows, ensure_ascii=False), STAMP, STAMP,
             STAMP if paused else None, STAMP if managed else None, disabled))
        if keys:
            self.db.execute("INSERT INTO pc_device_keys(link_id,current_sha256,paired_at) VALUES (?,?,?)",
                            (link_id, hashlib.sha256(link_id.encode()).hexdigest(), STAMP))
        self.verified[node] = link_id
        return link_id

    def asked(self, link_id, *, files=True, browser=False):
        self.jobs._note_asked(link_id, int(self.now.timestamp()), browser=browser, files=files)

    async def stage(self, command, *, owner=OWNER, node=NODE, read_only=True, user_mode=False,
                    background=False, operation=None):
        tag = secrets.token_hex(8)
        row = await self.history.create_oracle_mesh_dispatch(
            user_id=owner, run_id="run_" + secrets.token_hex(16), command_id="cmd-" + tag, request_id="request-" + tag,
            tool_request_ref="tool-" + tag, revision_ref="revision-1", evidence_ref=None,
            request_fingerprint="fixture-" + tag, account_ref=owner, workspace_ref="workspace",
            device_id=node, binding_ref=None, node_ref=node, root_ref="mesh_terminal",
            path_relative="command", file_path="command", expires_at=FUTURE, kind="command",
            command_text=command, user_mode=user_mode, read_only=read_only, background=background,
            job_operation=operation)
        return row["dispatch_id"]

    def helper_row(self, dispatch_id):
        row = self.db.execute("SELECT state, attempt FROM queue_helper_jobs WHERE dispatch_id=?",
                              (dispatch_id,)).fetchone()
        return None if row is None else tuple(row)

    async def take(self, *, files=True, cancel=True, node=NODE, level=1):
        answer = await self.jobs.take_pc_helper_job(
            node=node, body_sha256="a" * 64, device_proof={"source_sha256": "b" * 64},
            cancel_opt_in=cancel, files_opt_in=files, files_level=level)
        return answer

    async def executor_can_claim(self, dispatch_id) -> bool:
        waiting = await self.history.oldest_pending_oracle_mesh_dispatch()
        if waiting is None or waiting["dispatch_id"] != dispatch_id:
            return False
        return await self.history.claim_oracle_mesh_dispatch(
            dispatch_id=dispatch_id, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
