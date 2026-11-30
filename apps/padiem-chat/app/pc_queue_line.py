"""#9124 - where a PC job stands in its PC's line, for the status an agent reads.

The queue answers for one owner and one PC: the command that holds the console, then the
commands waiting in the order they were staged. This module turns that answer into three
fields on a job's status - ``queue_position`` (how many jobs are in front, 0 is the next
turn), ``queued_seconds`` (how long the job waited in line, or has waited so far) and
``ahead`` (the kind of work and the instants of each job in front, never a command or a
path). What the queue cannot say stays ``None``; the line has no length limit, and a
queue that fails or does not know the call leaves a status exactly as it was.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

_UNKNOWN = {"queue_position": None, "queued_seconds": None, "ahead": None}
_WAITING = ("queued", "running")


def _instant(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _seconds(later: datetime | None, earlier: datetime | None) -> int | None:
    if later is None or earlier is None:
        return None
    return max(0, int((later - earlier).total_seconds()))


def _ahead(entry: Mapping) -> dict:
    """What a job in front shows: its kind and instants. Nothing else crosses."""
    return {
        "kind": entry.get("kind") if isinstance(entry.get("kind"), str) else "command",
        "state": "running" if entry.get("state") == "running" else "queued",
        "queued_at": entry.get("queued_at") if isinstance(entry.get("queued_at"), str) else None,
        "started_at": entry.get("started_at") if isinstance(entry.get("started_at"), str) else None,
    }


def line_fields(answer: Any, dispatch_id: str, *, status: str) -> dict:
    """``queue_position``, ``queued_seconds`` and ``ahead`` for one job from the queue's answer."""
    if not isinstance(answer, Mapping) or not isinstance(answer.get("line"), list):
        return dict(_UNKNOWN)
    line = [entry for entry in answer["line"] if isinstance(entry, Mapping)]
    as_of = _instant(answer.get("as_of"))
    index = next((i for i, entry in enumerate(line) if entry.get("dispatch_id") == dispatch_id), None)
    job = answer.get("job")
    if index is not None:
        me = line[index]
    elif isinstance(job, Mapping) and job.get("dispatch_id") == dispatch_id:
        me = job
    else:
        return dict(_UNKNOWN)
    started = _instant(me.get("started_at"))
    queued = _instant(me.get("queued_at"))
    waiting = (me.get("state") or status) == "queued"
    ahead = line[:index] if index is not None else None
    if me.get("parallel") is True:
        # Claimed user jobs have their own helper admission; another such job
        # does not occupy the PC's console slot. SYSTEM and legacy jobs do.
        ahead = [] if not waiting else (
            [entry for entry in ahead if entry.get("parallel") is not True]
            if ahead is not None else None
        )
    fields = {
        "queue_position": len(ahead) if ahead is not None else None,
        "queued_seconds": _seconds(as_of, queued) if waiting else _seconds(started, queued),
        "ahead": [_ahead(entry) for entry in ahead] if ahead is not None else None,
    }
    if index is None and not waiting and status == "running":
        # Running without the console (a detached job): nothing in this line is in front of it.
        fields.update(queue_position=0, ahead=[])
    return fields


def wait_answer(status: str, fields: Mapping) -> str:
    """The sentence a waiting or running job answers with."""
    if status == "queued":
        text = "PC가 다른 작업을 마치면 실행합니다."
        ahead = fields.get("queue_position")
        if isinstance(ahead, int):
            text += f" 앞에 {ahead}건." if ahead else " 다음 차례입니다."
        waited = fields.get("queued_seconds")
        if isinstance(waited, int):
            text += f" {waited}초째 기다리는 중입니다."
        # The wait has no time limit: the owner keeps waiting or takes the job out of the line.
        return text + " 계속 기다리거나, 줄에서 빼려면 pc_shell_stop(job_id)로 취소하세요."
    text = "PC에서 실행 중입니다."
    waited = fields.get("queued_seconds")
    if isinstance(waited, int) and waited > 0:
        text += f" 줄에서 {waited}초 기다린 뒤 시작했습니다."
    return text


async def _line_answer(history: Any, *, user_id: str, device_id: str, dispatch_id: str | None) -> Any:
    reader = getattr(history, "oracle_mesh_device_line", None)
    if not callable(reader):
        return None
    try:
        return await reader(user_id=user_id, device_id=device_id, dispatch_id=dispatch_id)
    except Exception:
        return None


async def pc_line_fields(history: Any, *, user_id: str, device_id: str, dispatch_id: str,
                         status: str) -> dict:
    """The line fields of one waiting or running job; all ``None`` when the queue cannot say."""
    answer = await _line_answer(history, user_id=user_id, device_id=device_id, dispatch_id=dispatch_id)
    return line_fields(answer, dispatch_id, status=status)


async def attach_line_fields(history: Any, *, user_id: str, device_id: str, jobs: list) -> None:
    """Add the line fields to every waiting or running job of a list, with one queue read."""
    waiting = [job for job in jobs if job.get("status") in _WAITING]
    if not waiting:
        return
    answer = await _line_answer(history, user_id=user_id, device_id=device_id, dispatch_id=None)
    for job in waiting:
        job.update(line_fields(answer, job["job_id"], status=job["status"]))
