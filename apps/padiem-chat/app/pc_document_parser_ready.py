"""Select the fixed PC parser only for a fresh, exact paired-release report."""
from __future__ import annotations

import inspect
import logging
from datetime import datetime, timezone
from typing import Any

from .pc_command_ready import READY, command_ready_view

logger = logging.getLogger(__name__)


def _not_ready(reason: str) -> bool:
    # Only server-defined reason/field names; no device IDs, hashes or paths.
    logger.info("pc_document_parser_not_ready reason=%s", reason)
    return False


async def paired_document_parser_ready(
    state: Any, *, device_id: str, now: datetime | None = None,
) -> bool:
    """Whether this PC reported the server-selected helper and parser digests."""
    from .pc_helper_pair_release import has_pair
    from .pc_helper_rollout import device_document_offers
    from .pc_helper_version_routes import helper_manifest

    if not isinstance(device_id, str) or not device_id:
        return _not_ready("device_missing")
    manifest = helper_manifest(state)
    if manifest is None or not has_pair(manifest):
        return _not_ready("server_pair_missing")
    try:
        offered, previous = await device_document_offers(state, manifest, device_id=device_id)
    except Exception:
        return _not_ready("offer_unavailable")
    if not isinstance(offered, dict) or not has_pair(offered):
        return _not_ready("offered_pair_missing")
    loader = getattr(getattr(state, "mesh_device_drive_store", None), "load_helper_ready", None)
    if not callable(loader):
        return _not_ready("report_store_missing")
    # The parser is chosen from a report of this PC no older than the reuse window. No round keeps
    # one, so this read asks for it (once per PC however many requests, and only when it is old). A report
    # that says the pipe is closed is asked for again even inside the window: a helper that has just
    # started opens it within a minute or two, and a stored "closed" would send documents down the old path.
    from .pc_helper_evidence import ensure_helper_report

    await ensure_helper_report(state, device_id, closed_is_stale=True, manifest_missing_is_stale=True)
    try:
        row = loader(device_id=device_id, include_versions=True)
        if inspect.isawaitable(row):
            row = await row
    except Exception:
        return _not_ready("report_read_failed")
    if not isinstance(row, dict):
        return _not_ready("report_missing")
    view = command_ready_view(
        row, device_id=device_id, now=now or datetime.now(timezone.utc),
    )
    if view["command_ready"] != READY:
        return _not_ready("helper_report_" + (view["command_ready_reason"] or view["command_ready"]))
    observed = row.get("state")
    if not isinstance(observed, dict):
        return _not_ready("report_state_missing")
    # Select exactly one server-known snapshot by the reported version.
    # Both stored versions and every full digest must agree with that pair.
    expected = previous if previous and row.get("helper_version") == previous["version"] else offered
    checks = (
        ("row_helper_sha256", row.get("helper_sha256"), expected["sha256"]),
        ("row_helper_version", row.get("helper_version"), expected["version"]),
        ("observed_helper_sha256", observed.get("helper_sha256"), expected["sha256"]),
        ("observed_helper_version", observed.get("helper_version"), expected["version"]),
        ("observed_parser_sha256", observed.get("parser_sha256"), expected["parser_sha256"]),
        ("observed_release_manifest_sha256", observed.get("release_manifest_sha256"),
         expected["release_manifest_sha256"]),
    )
    mismatches = [field for field, actual, expected in checks if actual != expected]
    if mismatches:
        return _not_ready("pair_mismatch:" + ",".join(mismatches))
    return True


__all__ = ["paired_document_parser_ready"]
