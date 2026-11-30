"""An authenticated helper-build fact decides whether user commands share a PC slot.

The per-device helper-ready receipt is written by the trusted Mesh executor and validated
on entry. The first build with per-dispatch profile admission is 0.3.0-rc2 (#9194).
Older, unobserved or stale helpers retain the legacy one-command console slot.
This is a capability gate, not a user quota or an execution concurrency ceiling.
"""
from __future__ import annotations

PARALLEL_USER_HELPER_VERSION = "0.3.0-rc2"


def parallel_user_sql(alias: str = "candidate") -> str:
    """SQL predicate for a proven per-dispatch user helper on the candidate's PC."""
    if alias not in {"candidate", "d"}:
        raise ValueError("unrecognized parallel-user SQL alias")
    return (
        f"(COALESCE({alias}.user_mode,0)=1 AND {alias}.device_id IS NOT NULL "
        "AND EXISTS (SELECT 1 FROM mesh_device_helper_ready AS ready "
        f"WHERE ready.device_id={alias}.device_id "
        f"AND ready.helper_version='{PARALLEL_USER_HELPER_VERSION}' "
        "AND ready.helper_sha256 IS NOT NULL "
        "AND json_extract(ready.state_json,'$.helper_status_present')=1 "
        "AND julianday(ready.received_at)>=julianday('now','-1 hour')))"
    )
