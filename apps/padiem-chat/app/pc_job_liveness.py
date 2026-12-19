"""#9124 item 7 — quiet work vs a silent relay, decided from the witnesses a read already has.

Two witnesses say whether a claimed PC job is still alive while it produces no
output:

* the claim lease the executor renews while it runs (``claimed_until`` on the
  dispatch row; its window is ``ORACLE_MESH_CLAIM_LEASE_SECONDS``), and
* the PC's presence beat (``mesh_device_presence``; its freshness window is
  ``MESH_PRESENCE_MAX_AGE_SECONDS``, read through the console's own ``load``).

``liveness_fields`` turns those two into the closed codes a ``pc_shell_read``
answer carries: ``running_quiet`` (lease alive, PC online), ``relay_stale``
(claim taken but the lease ran out — the renewer has gone silent) and
``pc_offline`` (lease alive but the PC beat is stale, absent, disconnected or
malformed). The claim wins: a live lease is never reported offline, because a
presence write that missed must not contradict a lease that is still being
renewed. An unclaimed job gets no verdict and no field. A presence lookup that
fails or cannot be read is treated as "no beat seen", never as a job failure:
the read itself answers with the code and the caller retries from the same
offset through ``retryable``/``next_check_after_seconds`` as before.

No new time bound is created: the lease window is the claim lease constant
and the presence window is the presence constant, both reused as-is.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Mapping

from .history_constants import ORACLE_MESH_CLAIM_LEASE_SECONDS
from .claw_local_access_source import MESH_PRESENCE_MAX_AGE_SECONDS
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

RUNNING_QUIET = "running_quiet"
RELAY_STALE = "relay_stale"
PC_OFFLINE = "pc_offline"

_QUIET_ANSWER = (
    "PC에서 아직 일하는 중이에요. 출력이 아직 도착하지 않았지만 "
    "마지막 생존 신호가 최근입니다. 같은 job_id로 다시 읽으면 이어집니다."
)
_STALE_ANSWER = (
    "PC와 연결이 잠시 끊겼어요. 마지막 생존 신호 뒤로는 소식이 없습니다. "
    "다시 붙으면 같은 job_id로 이어서 받아요."
)
_OFFLINE_ANSWER = (
    "PC와 연결이 잠시 끊겼어요. PC의 마지막 소식이 오래됐습니다. "
    "다시 붙으면 같은 job_id로 이어서 받아요."
)

# Reused windows: the claim lease the executor renews (its remaining value is
# the liveness witness, so only its name is referenced here) and the presence
# freshness window. Neither value is created in this module.
_PRESENCE_AGE_SECONDS = MESH_PRESENCE_MAX_AGE_SECONDS
_CLAIM_LEASE_SECONDS_REF = ORACLE_MESH_CLAIM_LEASE_SECONDS


def _instant(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _lease_alive(dispatch: Mapping, now: datetime) -> bool | None:
    """True/False from ``claimed_until``; None when the row cannot say."""
    until = _instant(dispatch.get("claimed_until"))
    if until is None:
        return None
    return until > now


def _beat_fresh(beat: Any, *, device_id: str, now: datetime) -> tuple[bool, str | None]:
    """(fresh, received_at) for one presence beat; anything unreadable is stale."""
    if not isinstance(beat, Mapping):
        return False, None
    if beat.get("device_id") != device_id or beat.get("connected") is not True:
        return False, None
    seen = _instant(beat.get("received_at") or beat.get("observed_at"))
    if seen is None:
        return False, None
    age = (now - seen).total_seconds()
    if not 0 <= age <= _PRESENCE_AGE_SECONDS:
        return False, None
    return True, beat.get("received_at") or beat.get("observed_at")


async def _beat(request: Any, device_id: str) -> Any:
    store = getattr(getattr(request.app, "state", None), "mesh_device_presence_store", None)
    loader = getattr(store, "load", None)
    if not callable(loader):
        return None
    try:
        return await loader(device_id=device_id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_job_liveness", stage="beat", exc=exc)
        return None


async def liveness_fields(
    request: Any,
    *,
    dispatch: Mapping,
    device_id: str,
    now: datetime | None = None,
) -> dict:
    """The closed liveness code for one claimed, still-running dispatch.

    ``{}`` when the dispatch was never claimed (no verdict: it is waiting, not
    silent) or when its row carries no lease instant to judge from.
    """
    if dispatch.get("claimed") is not True:
        return {}
    moment = now or datetime.now(timezone.utc)
    alive = _lease_alive(dispatch, moment)
    if alive is None:
        return {}
    if not alive:
        # A claim was taken and its lease has run out: the renewer went silent.
        # The beat may still be fresh; the lease is the witness that matters.
        return {
            "code": RELAY_STALE,
            "last_liveness_at": dispatch.get("claimed_until"),
            "answer": _STALE_ANSWER,
        }
    fresh, seen_at = _beat_fresh(await _beat(request, device_id), device_id=device_id, now=moment)
    if fresh:
        return {
            "code": RUNNING_QUIET,
            "last_liveness_at": seen_at,
            "answer": _QUIET_ANSWER,
        }
    return {
        "code": PC_OFFLINE,
        "last_liveness_at": dispatch.get("claimed_until"),
        "answer": _OFFLINE_ANSWER,
    }


__all__ = [
    "PC_OFFLINE",
    "RELAY_STALE",
    "RUNNING_QUIET",
    "liveness_fields",
]
