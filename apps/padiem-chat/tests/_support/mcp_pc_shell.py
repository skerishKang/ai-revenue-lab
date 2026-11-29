"""Shared fixtures for MCP PC shell contract tests."""
from __future__ import annotations

import hashlib
from types import SimpleNamespace

UID = "usr_" + "a" * 32
DEVICE = "dev_" + "c" * 32
TOKEN = "mcp_" + "f" * 32
JOB_ID = "dsp_" + "b" * 32
RUN_ID = "run_fixture"
SUBJECT = "sub_" + "7" * 32


class ReceiptStore:
    def __init__(self):
        self.job_id = None
        self.identity = None

    async def owns_job_receipt(self, *, identity, job_id):
        return job_id == self.job_id and identity == self.identity


class CommonHistory:
    def __init__(self):
        self.state = "pending"
        self.claimed = True
        self.termination = None
        self.exit_code = None
        self.output = "hello world"
        self.output_ref = None
        self.read_calls = []
        self.cancelled_runs = []

    def _row(self):
        raw = self.output.encode("utf-8")
        return {
            "dispatch_id": JOB_ID, "user_id": UID, "device_id": DEVICE,
            "run_id": RUN_ID, "kind": "command", "state": self.state,
            "claimed": self.claimed, "termination": self.termination,
            "exit_code": self.exit_code, "command_id": "oracle_mesh_cmd_" + "1" * 32,
            "revision_ref": "rev_1", "result_sha256": hashlib.sha256(raw).hexdigest(),
            "result_bytes": len(raw),
        }

    async def get_oracle_mesh_dispatch_for_owner(self, *, user_id, dispatch_id):
        if user_id == UID and dispatch_id == JOB_ID:
            return self._row()
        return None

    async def get_pc_output_dispatch_for_owner(self, *, user_id, dispatch_id):
        return await self.get_oracle_mesh_dispatch_for_owner(user_id=user_id, dispatch_id=dispatch_id)

    async def get_claw_run(self, user_id, run_id):
        if user_id == UID and run_id == RUN_ID:
            return {"run_id": RUN_ID, "conversation_id": "conv_fixture"}
        return None

    async def store_pc_output(self, **kwargs):
        assert kwargs["user_id"] == UID and kwargs["device_id"] == DEVICE
        assert kwargs["run_id"] == RUN_ID and kwargs["dispatch_id"] == JOB_ID
        assert kwargs["source"] == "mcp_shell"
        self.output_ref = {"handle": "a" * 64, "size": len(kwargs["content"].encode("utf-8")),
                           "truncated": False}
        self.output = kwargs["content"]
        return self.output_ref

    async def read_pc_output(self, **kwargs):
        self.read_calls.append(dict(kwargs))
        raw = self.output.encode("utf-8")
        start = kwargs["offset"]
        data = raw[start:start + kwargs["length"]]
        end = start + len(data)
        return {"handle": kwargs["handle"], "content": data.decode("utf-8"),
                "offset": start, "bytes_returned": len(data), "next_offset": end,
                "committed_bytes": len(raw), "eof": end == len(raw)}

    async def cancel_oracle_mesh_dispatches_for_run(self, *, user_id, run_id):
        self.cancelled_runs.append((user_id, run_id))
        if user_id != UID or run_id != RUN_ID or self.state != "pending":
            return 0
        self.state, self.termination = "failed", "cancelled"
        return 1


def _request(history=None, receipts=None):
    state = SimpleNamespace(
        history_store=history or CommonHistory(),
        mcp_gateway_store=receipts or ReceiptStore(),
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))
