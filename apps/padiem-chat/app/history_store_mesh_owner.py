"""#4139 — one dispatch row for its owning account, or None.

Kept out of ``history_store_mesh.py`` by the history file-size guard: the
method stays on ``MeshDispatchStore`` and delegates here with its own bound
``_first``, so the #7813 inheritance chain and its fixed MRO do not change
and the read still runs through the store instance's own connection. The
retrieval route re-derives the conversation and the result id from this
row; an unknown id or a foreign account returns None so the route answers
404 without disclosing which part failed.
"""
from __future__ import annotations

from .history_rows import _tagged


async def oracle_mesh_dispatch_for_owner(first, *, user_id: str, dispatch_id: str):
    if not isinstance(user_id, str) or not user_id:
        return None
    if not isinstance(dispatch_id, str) or not dispatch_id:
        return None
    # #5015: the 049 termination/exit_code columns are required. A database
    # without them raises here and every caller fails closed (503), so a
    # missing migration can never read as a successful deploy.
    row = await first(
        "SELECT dispatch_id, user_id, run_id, kind, command_id, revision_ref, tool_request_ref, "
        "result_sha256, result_bytes, termination, exit_code, state, content_is_image, file_path "
        "FROM oracle_mesh_dispatch WHERE dispatch_id=? AND user_id=?",
        dispatch_id, user_id,
    )
    if row is None:
        return None
    image = row.pop("content_is_image")
    if image is not None:
        if type(image) is not int or image not in (0, 1):
            raise ValueError("invalid stored content_is_image")
        row["content_is_image"] = bool(image)
    return _tagged(row)
