"""An authenticated helper-build fact decides whether user commands share a PC slot.

The per-device helper-ready receipt is written by the trusted Mesh executor and validated
on entry. The first build with per-dispatch profile admission is 0.3.0-rc2 (#9194).
Older, unobserved or stale helpers retain the legacy one-command console slot.
This is a capability gate, not a user quota or an execution concurrency ceiling.
"""
from __future__ import annotations

import re

PARALLEL_USER_HELPER_VERSION = "0.3.0-rc2"
_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-rc(0|[1-9][0-9]*))?\Z")


def supports_per_job(version: object) -> bool:
    """Numerical releases; rc is lower than the final release of the same version."""
    if not isinstance(version, str) or not (match := _VERSION.fullmatch(version)):
        return False
    major, minor, patch = map(int, match.group(1, 2, 3))
    base = (major, minor, patch)
    if base != (0, 3, 0):
        return base > (0, 3, 0)
    release_candidate = match.group(4)
    return release_candidate is None or int(release_candidate) >= 2


def parallel_user_sql(alias: str = "candidate") -> str:
    """SQL predicate for a proven per-dispatch user helper on the candidate's PC."""
    if alias not in {"candidate", "d"}:
        raise ValueError("unrecognized parallel-user SQL alias")
    return (
        f"(COALESCE({alias}.user_mode,0)=1 AND {alias}.device_id IS NOT NULL "
        "AND EXISTS (SELECT 1 FROM mesh_device_helper_ready AS ready "
        f"WHERE ready.device_id={alias}.device_id "
        "AND json_extract(ready.state_json,'$.supports_per_job')=1 "
        "AND ready.helper_sha256 IS NOT NULL "
        "AND json_extract(ready.state_json,'$.helper_status_present')=1 "
        "AND julianday(ready.received_at)>=julianday('now','-1 hour')))"
    )
