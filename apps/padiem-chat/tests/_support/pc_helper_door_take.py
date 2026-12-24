"""One signed-looking take at the helper's jobs door, against a stand-in queue (#9124 files)."""
from __future__ import annotations

import asyncio
import json
import secrets
import time

import httpx
from starlette.applications import Starlette

from app.direct_door import DirectDoorMiddleware
from app.pc_helper_jobs import (
    FILES_LEVEL_HEADER, FILES_OPT_IN_HEADER, PC_HELPER_JOBS_TAKE_PATH, install_pc_helper_jobs,
)
from padiem_ai_core import pc_file_op_wire as wire

ROOT_DIR = "D:/문서"
FILE_OP = {"v": 1, "op": "list", "root": ROOT_DIR, "relative": "", "offset": 0, "page_size": 50}
__all__ = ["CANCEL", "FILES", "FILES_LEVEL_HEADER", "FILE_OP", "Queue", "take"]


class Queue:
    def __init__(self, job_extra):
        self.calls, self.job_extra = [], job_extra

    async def call(self, name, **arguments):
        self.calls.append((name, arguments))
        job = {"dispatch_id": "dsp_" + "a" * 32, "attempt": 1, "lease_until": int(time.time()) + 60,
               "kind": "command", "command_text": wire.file_op_header(FILE_OP) + "Get-ChildItem",
               "operation": None, "read_only": True, "expires_at": "2099-01-01T00:00:00Z",
               **self.job_extra}
        return {"outcome": "taken", "job": job, "server_time": int(time.time())}


def take(files_switch, headers, queue, **switches):
    app = Starlette(routes=[])
    app.state.pc_helper_door_enabled = True
    app.state.queue_client = queue
    assert install_pc_helper_jobs(app, {"MESH_QUEUE_PC_HELPER_JOBS": "on",
                                        **({"MESH_QUEUE_PC_HELPER_FILES": files_switch} if files_switch else {}),
                                        **switches})
    door = DirectDoorMiddleware(app, port=9443, doors={"door.invalid": {PC_HELPER_JOBS_TAKE_PATH}})
    body = json.dumps({"node": "node//helper-direct-alpha"}).encode()
    sent = {"X-Padiem-Device-Public-Key": secrets.token_hex(32), "X-Padiem-Device-Time": str(int(time.time())),
            "X-Padiem-Device-Nonce": secrets.token_hex(16), "X-Padiem-Device-Proof": secrets.token_hex(64),
            "Content-Type": "application/json", "CF-Connecting-IP": "203.0.113.7", **headers}

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=door, client=("127.0.0.1", 443)),
                                     base_url="https://door.invalid:9443") as http:
            return await http.post(PC_HELPER_JOBS_TAKE_PATH, headers=sent, content=body)

    answer = asyncio.run(run())
    return answer.status_code, answer.json()


CANCEL = {"X-Padiem-Device-Cancel": "1"}
FILES = {**CANCEL, FILES_OPT_IN_HEADER: "1"}
