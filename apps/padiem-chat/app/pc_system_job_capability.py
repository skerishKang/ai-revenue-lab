"""#9124: is a PC's SYSTEM job runner recorded as installed, by the server's own judgment?

The PC probe reports only the installed bundle (`system_helper_present`). This module turns that
observation into the server's judgment `system_job_support`, stored beside the readiness it came
from and never sent back to the PC. An absent, malformed or non-true observation is unsupported.
A stored judgment whose receipt is older than the readiness window is unsupported at read time,
the same one-hour window the parallel user gate uses (#9207). Nothing here changes how any job is
claimed or run; the queue may read `system_job_support_sql`, and nothing calls it yet.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

SYSTEM_JOB_KEY = "system_job_support"
_OBSERVED_KEY = "system_helper_present"


def system_job_support(observed: Mapping[str, Any]) -> bool:
    """The judgment for one validated readiness observation."""
    return observed.get(_OBSERVED_KEY) is True


def with_system_job_support(observed: Mapping[str, Any]) -> dict[str, Any]:
    """The readiness as stored: the observation plus the server's judgment."""
    return {**observed, SYSTEM_JOB_KEY: system_job_support(observed)}


def without_system_job_support(stored: Any) -> Any:
    """The readiness as read back: the server's judgment is internal and never a wire field."""
    if not isinstance(stored, dict):
        return stored
    return {key: value for key, value in stored.items() if key != SYSTEM_JOB_KEY}


def system_job_support_sql(alias: str = "candidate") -> str:
    """SQL predicate: this PC has a fresh, positive SYSTEM job judgment on the readiness row."""
    if alias not in {"candidate", "d"}:
        raise ValueError("unrecognized system job SQL alias")
    return (
        "EXISTS (SELECT 1 FROM mesh_device_helper_ready AS system_ready "
        f"WHERE system_ready.device_id={alias}.device_id "
        f"AND json_extract(system_ready.state_json,'$.{SYSTEM_JOB_KEY}')=1 "
        "AND julianday(system_ready.received_at)>=julianday('now','-1 hour'))"
    )
