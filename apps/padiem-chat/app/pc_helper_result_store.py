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
* An answer of an interactive session is checked before it is kept, by the check the executor applies
  (``padiem_ai_core.pc_session_result``): what does not pass is stored as a refusal, never as it came.
* A screen step that nobody can read is stored as "nobody knows", never as "not done"
  (``padiem_ai_core.pc_desktop_result``), and its picture under the limits any picture of a screen has.
* A sort of result this host does not know is left to the executor.
* What waits is looked for (``_look``). A host that stopped in the middle, or a PC that went off before
  its final was answered, leaves a result in the queue that nobody speaks of again. So every process of
  this host asks the queue once when it starts, and again only while the queue says that something waits,
  after as long as the queue says: a minute after a result came in, then more and more seldom for one that
  cannot be stored. With nothing waiting the queue is not asked at all, until a storing here fails.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import time
from types import SimpleNamespace
from typing import Any

from padiem_ai_core.pc_desktop_result import PICTURE_MEDIA, blob_payload, helper_desktop_outcome
from padiem_ai_core.pc_file_op_wire import DOCUMENT_SOURCE_MEDIA
from padiem_ai_core.pc_file_result import PC_ORIGINAL_FILE_MEDIA, helper_outcome, is_original_ref
from padiem_ai_core.pc_result_text import result_payload
from padiem_ai_core.pc_session_result import helper_session_outcome

from .history_mesh_original import ORACLE_MESH_ORIGINAL_MAX_BYTES
from .lifespan_hooks import lifespan_hooks
from .queue_store_proxy import QueueUnavailable
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger("padiem.pc_helper_result_store")
HELPER_RESULTS_ENV = "MESH_QUEUE_PC_HELPER_RESULTS"
#: Half of the time the helper's connection waits for an answer.
ANSWER_WITHIN = 5
AT_ONCE = 4
#: A queue that did not answer the look is asked again after as long as a helper waits between its reports.
QUEUE_AWAY = 20

__all__ = ["HELPER_RESULTS_ENV", "install_pc_helper_results", "keep_looking", "look_again", "stored_answer"]


def install_pc_helper_results(app: Any, env: Any = None) -> bool:
    """Turn the storing on for this host when its switch says so; otherwise change nothing."""
    env = os.environ if env is None else env
    if str(env.get(HELPER_RESULTS_ENV, "") or "").strip().lower() != "on":
        return False
    app.state.pc_helper_results = SimpleNamespace(
        tasks={}, seats=asyncio.Semaphore(AT_ONCE), wake=asyncio.Event(), looker=None)
    return True


def keep_looking(app: Any) -> None:
    """Look for waiting results while this host runs. Registers nothing while the switch is off."""
    state = getattr(app.state, "pc_helper_results", None)
    if state is None:
        return

    async def start_looking() -> None:
        state.looker = asyncio.create_task(_look(app, state))

    async def stop_looking() -> None:
        if state.looker is not None:
            state.looker.cancel()

    lifespan_hooks(app).on_startup.append(start_looking)
    lifespan_hooks(app).on_shutdown.append(stop_looking)


def look_again(app: Any) -> None:
    """Something of a helper may have been left in the queue: ask it what waits."""
    state = getattr(app.state, "pc_helper_results", None)
    if state is not None:
        state.wake.set()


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
    task = _task(app, state, dispatch_id, names, outcome.get("outcome") == "released")
    done, _ = await asyncio.wait({task}, timeout=max(0, started + ANSWER_WITHIN - time.monotonic()))  # tier-limit-keep: 3 받는 쪽 한계 - PC 요청이 끊기기 전에 답해야 한다
    if done and not task.cancelled() and task.result() is True:
        return {"outcome": "released"}
    return outcome


def _task(app: Any, state: Any, dispatch_id: str, names: dict[str, Any], stored: bool) -> asyncio.Task:
    """The one task of this process for this job, whoever asks for it."""
    task = state.tasks.get(dispatch_id)
    if task is None:
        task = state.tasks[dispatch_id] = asyncio.create_task(
            _guarded(state, _follow if stored else _store, app, dispatch_id, names))
        task.add_done_callback(lambda _: state.tasks.pop(dispatch_id, None))
    return task


async def _guarded(state: Any, work: Any, app: Any, dispatch_id: str, names: dict[str, Any]) -> bool:
    async with state.seats:
        try:
            done = await work(app, dispatch_id, names)
        except Exception as exc:
            log_swallowed_failure(_LOG, event="pc_helper_result_store", stage=work.__name__, exc=exc)
            _LOG.warning("pc_helper_result=left tries=%d reason=%s", names.get("tries", 0), type(exc).__name__)
            done = False
    if not done:
        state.wake.set()
    return done


async def _look(app: Any, state: Any) -> None:
    """This process's search for what waits; see the module text for how seldom it asks."""
    while True:
        state.wake.clear()
        pause = await _look_once(app, state)
        try:
            await asyncio.wait_for(state.wake.wait(), pause)
        except asyncio.TimeoutError:
            continue


async def _look_once(app: Any, state: Any) -> float | None:
    """Do everything the queue hands out now; the seconds until it will have more, None when nothing waits."""
    while True:
        try:
            told = await app.state.queue_client.call("waiting_helper_results")
        except Exception as away:
            # A queue that does not know the question has nothing for this host.
            if isinstance(away, QueueUnavailable) and away.status_code == 400:
                return None
            log_swallowed_failure(_LOG, event="pc_helper_result_store", stage="look", exc=away)
            return QUEUE_AWAY
        if not isinstance(told, dict) or not told.get("results"):
            return told.get("again_in") if isinstance(told, dict) else None
        await asyncio.gather(*(
            _task(app, state, names["dispatch_id"], names, names["stored"] is True) for names in told["results"]))


async def _follow(app: Any, dispatch_id: str, names: dict[str, Any]) -> bool:
    from .oracle_mesh_result_routes import follow_stored_result

    await follow_stored_result(app.state.history_store, user_id=names["user_id"], dispatch_id=dispatch_id,
                               tool_call_ref=names.get("tool_call_ref"))
    if "stored" in names:      # handed out by the queue, which still keeps the job's row for this
        await app.state.queue_client.call("helper_result_followed", **_which(dispatch_id, names))
    return True


def _which(dispatch_id: str, names: dict[str, Any]) -> dict[str, Any]:
    return {"dispatch_id": dispatch_id, **{name: names[name] for name in ("user_id", "node_ref", "attempt")}}


async def _store(app: Any, dispatch_id: str, names: dict[str, Any]) -> bool:
    from .oracle_mesh_result_routes import store_helper_result

    call = app.state.queue_client.call
    which = _which(dispatch_id, names)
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
        _LOG.warning("pc_helper_result=left tries=%d reason=%s", names.get("tries", 0),
                     json.loads(answer.body)["error"]["code"])
        return False
    if job.get("asks_follow") is True:
        await call("helper_result_followed", **which)
    return True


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
    kind = job.get("kind")
    if kind == "session":
        told = helper_session_outcome(job, which["dispatch_id"], stdout, stderr)
    elif kind == "desktop":
        told = helper_desktop_outcome(job, stdout)
    else:
        original = is_original_ref(job.get("tool_request_ref"))
        if (original and kind == "read" and job["status"] == "ok" and job["exit_code"] == 0
                and not stderr and stdout):
            dispatch = SimpleNamespace(
                dispatch_id=which["dispatch_id"], nonce=job["nonce"], node_ref=which["node_ref"], kind="read")
            told = SimpleNamespace(
                kind="read", termination="exited", exit_code=0, body=stdout,
                stream_stdout=None, stream_stderr=None, content_is_image=None, note="",
            )
            return blob_payload(dispatch, told, note="", media=PC_ORIGINAL_FILE_MEDIA), stdout
        told = helper_outcome(kind, job["status"], job["exit_code"], stdout, stderr)
    if told is None:
        return None
    dispatch = SimpleNamespace(
        dispatch_id=which["dispatch_id"], nonce=job["nonce"], node_ref=which["node_ref"], kind=told.kind)
    if told.kind in ("document", "desktop"):
        media = DOCUMENT_SOURCE_MEDIA if told.kind == "document" else PICTURE_MEDIA
        return blob_payload(dispatch, told, note=told.note, media=media), told.body or None
    wire = result_payload(dispatch, told, stream_bytes=ORACLE_MESH_ORIGINAL_MAX_BYTES)
    return None if wire is None else (wire, None)
