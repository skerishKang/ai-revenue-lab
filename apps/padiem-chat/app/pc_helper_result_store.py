"""#9124 - this host stores a PC helper's finished result itself, as soon as the queue took its end.

Every report of a helper passes through this host to the queue. When the queue accepts a job's final
report, the host that forwarded it reads the whole result from the queue (``read_helper_result``) and
stores it by the same steps an executor's result goes through. When that is done in time, the same
answer tells the helper that its result is stored, and the helper drops its copy.

* Off unless MESH_QUEUE_PC_HELPER_RESULTS=on in the Chat host, on top of the helper jobs switch. Off, the
  report route does what it always did and the executor brings every result.
* Nothing is lost here. A result that could not be stored stays in the queue and with the helper: the
  helper's next copy of its final starts this again, and the executor may take it one lease later.
* Nothing is stored twice. The claim's nonce, the text rules (``padiem_ai_core``), the receipt and the
  message ids are the executor's own, so two who bring one result leave one receipt and one message.
* The helper gives its connection ten seconds. The answer waits for the storing no longer than
  ``ANSWER_WITHIN`` after the report came in; the storing itself goes on.
* At most ``AT_ONCE`` results are read into memory at a time; the others wait in the queue's files.
* A sort of result this host does not know is left to the executor.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import time
from types import SimpleNamespace
from typing import Any

from padiem_ai_core.pc_file_op_wire import DOCUMENT_SOURCE_MEDIA
from padiem_ai_core.pc_file_result import helper_outcome
from padiem_ai_core.pc_result_text import result_payload

from .history_mesh_original import ORACLE_MESH_ORIGINAL_MAX_BYTES
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger("padiem.pc_helper_result_store")
HELPER_RESULTS_ENV = "MESH_QUEUE_PC_HELPER_RESULTS"
#: Half of the time the helper's connection waits for an answer.
ANSWER_WITHIN = 5
AT_ONCE = 4

__all__ = ["HELPER_RESULTS_ENV", "install_pc_helper_results", "stored_answer"]


def install_pc_helper_results(app: Any, env: Any = None) -> bool:
    """Turn the storing on for this host when its switch says so; otherwise change nothing."""
    env = os.environ if env is None else env
    if str(env.get(HELPER_RESULTS_ENV, "") or "").strip().lower() != "on":
        return False
    app.state.pc_helper_results = SimpleNamespace(tasks={}, seats=asyncio.Semaphore(AT_ONCE))
    return True


class _StoredByChat:
    """The history store, naming this host to the queue when it finishes a job."""

    def __init__(self, store: Any) -> None:
        self._store = store

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)

    async def finish_oracle_mesh_dispatch(self, **fields: Any) -> Any:
        return await self._store.finish_oracle_mesh_dispatch(**fields, stored_by="chat")


async def stored_answer(app: Any, dispatch_id: str, outcome: Any, started: float) -> Any:
    """The queue's answer to one report, or "released" when this host has stored the result meanwhile."""
    state = getattr(app.state, "pc_helper_results", None)
    names = outcome.get("result_of") if isinstance(outcome, dict) else None
    if state is None or not isinstance(names, dict):
        return outcome
    task = state.tasks.get(dispatch_id)
    if task is None:
        work = _follow if outcome.get("outcome") == "released" else _store
        task = state.tasks[dispatch_id] = asyncio.create_task(_guarded(state, work, app, dispatch_id, names))
        task.add_done_callback(lambda _: state.tasks.pop(dispatch_id, None))
    done, _ = await asyncio.wait({task}, timeout=max(0, started + ANSWER_WITHIN - time.monotonic()))  # tier-limit-keep: 3 받는 쪽 한계 - PC 요청이 끊기기 전에 답해야 한다
    if done and not task.cancelled() and task.result() is True:
        return {"outcome": "released"}
    return outcome


async def _guarded(state: Any, work: Any, app: Any, dispatch_id: str, names: dict[str, Any]) -> bool:
    async with state.seats:
        try:
            return await work(app, dispatch_id, names)
        except Exception as exc:
            log_swallowed_failure(_LOG, event="pc_helper_result_store", stage=work.__name__, exc=exc)
            return False


async def _follow(app: Any, dispatch_id: str, names: dict[str, Any]) -> bool:
    from .oracle_mesh_result_routes import follow_stored_result

    await follow_stored_result(app.state.history_store, user_id=names["user_id"], dispatch_id=dispatch_id,
                               tool_call_ref=names.get("tool_call_ref"))
    return True


async def _store(app: Any, dispatch_id: str, names: dict[str, Any]) -> bool:
    from .oracle_mesh_result_routes import store_helper_result

    call = app.state.queue_client.call
    which = {"dispatch_id": dispatch_id, **{name: names[name] for name in ("user_id", "node_ref", "attempt")}}
    job = await call("read_helper_result", **which)
    if not isinstance(job, dict) or job.get("names_storer") is not True:
        return False
    streams = []
    for name in ("stdout", "stderr"):
        data = await _stream(call, which, name, job[name + "_bytes"])
        if data is None:
            return False
        streams.append(data)
    result = await asyncio.to_thread(_result, job, which, *streams)
    if result is None:
        return False
    del streams, data
    answer = await store_helper_result(
        SimpleNamespace(app=app), _StoredByChat(app.state.history_store), *result)
    if answer.status_code != 200:
        _LOG.warning("pc_helper_result=left reason=status_%d", answer.status_code)
    return answer.status_code == 200


async def _stream(call: Any, which: dict[str, Any], name: str, size: int) -> bytes | None:
    pieces, have = [], 0
    while have < size:
        part = await call("read_helper_result", **which, stream=name, offset=have)
        piece = base64.b64decode(part["data"]) if isinstance(part, dict) else b""
        if not piece:
            return None
        pieces.append(piece)
        have += len(piece)
    return b"".join(pieces) if have == size else None


def _result(job: dict[str, Any], which: dict[str, Any], stdout: bytes, stderr: bytes):
    """The fields, and the file beside them, an executor would send for this job; None for one to leave."""
    if any(hashlib.sha256(data).hexdigest() != job[name + "_sha256"]
           for name, data in (("stdout", stdout), ("stderr", stderr))):
        return None
    told = helper_outcome(job.get("kind"), job["status"], job["exit_code"], stdout, stderr)
    if told is None:
        return None
    dispatch = SimpleNamespace(
        dispatch_id=which["dispatch_id"], nonce=job["nonce"], node_ref=which["node_ref"], kind=told.kind)
    if told.kind != "document":
        wire = result_payload(dispatch, told, stream_bytes=ORACLE_MESH_ORIGINAL_MAX_BYTES)
        return None if wire is None else (wire, None)
    digest = hashlib.sha256(told.body).hexdigest()
    return {
        "dispatch_id": dispatch.dispatch_id, "nonce": dispatch.nonce, "node_ref": dispatch.node_ref,
        "termination": told.termination, "exit_code": told.exit_code, "content_utf8": "",
        "content_sha256": digest, "content_bytes": len(told.body), "content_blob_sha256": digest,
        "content_blob_bytes": len(told.body), "content_blob_media_type": DOCUMENT_SOURCE_MEDIA,
    }, told.body
