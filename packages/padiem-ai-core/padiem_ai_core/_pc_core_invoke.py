"""Read-only PC decision/invoke diagnostics; never an execution policy.

The observer task sleeps once and only prints. It never awaits, cancels, or
changes the deadline/progress of the operation being observed. Finishing a
boundary (including an exception/cancellation) cancels only its own observer.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
import re

_PC_TOOLS = frozenset({
    "claw.pc.query_drives", "claw.pc.list_files", "claw.pc.read_file",
    "claw.pc.write_file", "claw.pc.move_file", "claw.pc.delete_file",
    "claw.pc.mkdir",
})
_STAGES = frozenset({"decision", "run_active", "run_guard", "tool_runtime_wait_for",
                     "runtime_checks", "handler_wait_for", "permissions_passed",
                     "schema_passed", "input_schema_rejected", "invocation", "drives_branch"})
_sleep = asyncio.sleep
_REFUSABLE_TOOLS = _PC_TOOLS | frozenset("claw.pc." + name for name in (
    "edit_file", "search_files", "search_contents", "read_file_chunk", "browser_open",
    "browser_read", "browser_screenshot", "browser_act", "browser_read_output", "batch", "start_job",
))
_CLOSED = re.compile(r"[a-z][a-z0-9_,]{0,95}")
#: The admitted kind of the turn and the number of the step now being taken.
_STEP: ContextVar[tuple[str, int]] = ContextVar("pc_step", default=("none", 0))


def pc_step_admitted(admitted: object, step: int) -> None:
    if isinstance(admitted, str) and type(step) is int:
        _STEP.set((admitted, step))


def pc_refusal_log(tool_id: object, code: object, admitted: object = None) -> None:
    """One line for a refused PC tool: closed names only, never a path, text or member."""
    kind, step = _STEP.get()
    kind = admitted if isinstance(admitted, str) else kind
    name = tool_id if isinstance(tool_id, str) and tool_id in _REFUSABLE_TOOLS else "other"
    code = code if isinstance(code, str) and _CLOSED.fullmatch(code) else "other"
    kind = kind if _CLOSED.fullmatch(kind) else "none"
    try:
        print(f"pc_tool_refused tool={name} code={code} admitted={kind} step={step}", flush=True)
    except Exception:
        pass  # Diagnostics cannot break the turn.


def pc_core_log(stage: str, tool_id: str | None, state: str, **metadata) -> None:
    # Never interpolate model/tool arguments, arbitrary identifiers or errors.
    if not isinstance(tool_id, str) or tool_id not in _PC_TOOLS or stage not in _STAGES:
        return
    if state not in {"enter", "done", "still_waiting"}:
        return
    try:
        suffix = ""
        if type(metadata.get("guard_injected")) is bool:
            suffix += f" guard_injected={str(metadata['guard_injected']).lower()}"
        if "timeout" in metadata:
            timeout = metadata["timeout"]
            if timeout is None or type(timeout) in (int, float):
                suffix += f" timeout={timeout}"
        print(f"pc_core_invoke stage={stage} tool={tool_id} state={state}{suffix}", flush=True)
    except Exception:
        pass  # Diagnostics cannot break a successful answer or mask a failure.


async def _observe(stage: str, tool_id: str, metadata) -> None:
    try:
        await _sleep(30.0)
        pc_core_log(stage, tool_id, "still_waiting", **metadata)
    except asyncio.CancelledError:
        pass  # Only this diagnostic task is cancelled by boundary completion.


@contextmanager
def pc_core_stage(stage: str, tool_id: str | None, **metadata):
    if not isinstance(tool_id, str) or tool_id not in _PC_TOOLS or stage not in _STAGES:
        yield
        return
    pc_core_log(stage, tool_id, "enter", **metadata)
    observer = _observe(stage, tool_id, metadata)
    try:
        watcher = asyncio.create_task(observer)
    except Exception:
        observer.close()
        watcher = None
    try:
        yield
    finally:
        if watcher is not None:
            watcher.cancel()
        pc_core_log(stage, tool_id, "done", **metadata)
