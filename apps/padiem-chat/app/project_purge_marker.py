"""Project permanent-delete claim marker writes (#9911).

Split out of ``history_store_conversations`` so that module stays under the
history file-size cap. The guarded SQL and return values are the same.
"""
from __future__ import annotations

from typing import Any

from .history_text import _now_iso
from .project_files import _changed_row_count


async def mark_project_purging(store: Any, user_id: str, project_id: str) -> bool:
    """Claim a trashed project for permanent deletion, or report it taken."""
    marked_at = _now_iso()
    result = await store._run(
        "UPDATE projects SET purging_at=? WHERE id=? AND user_id=? "
        "AND deleted_at IS NOT NULL AND purging_at IS NULL",
        marked_at, project_id, user_id,
    )
    changed = _changed_row_count(result)
    if changed is not None:
        return changed == 1
    record = await store._project_including_trashed(user_id, project_id)
    return record is not None and record.purging_at == marked_at


async def unmark_project_purging(
    store: Any, user_id: str, project_id: str, *, purging_at: str | None = None,
) -> bool:
    """Release a permanent-delete claim after its contents did not go."""
    if purging_at is None:
        await store._run(
            "UPDATE projects SET purging_at=NULL WHERE id=? AND user_id=? "
            "AND purging_at IS NOT NULL",
            project_id, user_id,
        )
    else:
        await store._run(
            "UPDATE projects SET purging_at=NULL WHERE id=? AND user_id=? "
            "AND purging_at=?",
            project_id, user_id, purging_at,
        )
    record = await store._project_including_trashed(user_id, project_id)
    return record is not None and record.purging_at is None
