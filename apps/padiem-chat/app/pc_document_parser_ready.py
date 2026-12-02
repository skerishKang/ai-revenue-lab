"""Select the fixed PC parser only for a fresh, exact paired-release report."""
from __future__ import annotations

import inspect
from datetime import datetime, timezone
from typing import Any

from .pc_command_ready import READY, command_ready_view


async def paired_document_parser_ready(
    state: Any, *, device_id: str, now: datetime | None = None,
) -> bool:
    """Whether this PC reported the server-selected helper and parser digests."""
    from .pc_helper_pair_release import has_pair
    from .pc_helper_rollout import device_offer
    from .pc_helper_version_routes import helper_manifest

    if not isinstance(device_id, str) or not device_id:
        return False
    manifest = helper_manifest(state)
    if manifest is None or not has_pair(manifest):
        return False
    try:
        offered = await device_offer(state, manifest, device_id=device_id)
    except Exception:
        return False
    if not isinstance(offered, dict) or not has_pair(offered):
        return False
    loader = getattr(getattr(state, "mesh_device_drive_store", None), "load_helper_ready", None)
    if not callable(loader):
        return False
    # The parser is chosen from a report of this PC no older than the reuse window. No round keeps
    # one, so this read asks for it (once per PC however many requests, and only when it is old). A report
    # that says the pipe is closed is asked for again even inside the window: a helper that has just
    # started opens it within a minute or two, and a stored "closed" would send documents down the old path.
    from .pc_helper_evidence import ensure_helper_report

    await ensure_helper_report(state, device_id, closed_is_stale=True)
    try:
        row = loader(device_id=device_id, include_versions=True)
        if inspect.isawaitable(row):
            row = await row
    except Exception:
        return False
    view = command_ready_view(
        row, device_id=device_id, now=now or datetime.now(timezone.utc),
    )
    if view["command_ready"] != READY or not isinstance(row, dict):
        return False
    observed = row.get("state")
    if not isinstance(observed, dict):
        return False
    return (
        row.get("helper_sha256") == offered["sha256"]
        and row.get("helper_version") == offered["version"]
        and observed.get("helper_sha256") == offered["sha256"]
        and observed.get("helper_version") == offered["version"]
        and observed.get("parser_sha256") == offered["parser_sha256"]
    )


__all__ = ["paired_document_parser_ready"]
