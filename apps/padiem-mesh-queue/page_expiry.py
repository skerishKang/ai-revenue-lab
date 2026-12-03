"""A page request that ran out of time is settled, never handed out again (#9124).

A page request is a short, read-only question about one running job. The read that
asked it waits about a minute and then asks again with a new request, so an old one
has no reader. Left pending it kept being offered or kept holding a line slot, and
it stayed pending after its time ran out. Here an expired page request ends as
``failed`` with the termination ``page_expired``, whether or not a PC took it. A late
reply to it is refused like a reply to any other ended row. Only page requests are
settled by time; every other row keeps its own rules.
"""
from __future__ import annotations

from app.history import _changed_rows, _now_iso

PAGE_EXPIRED = "page_expired"

_SETTLE_SQL = (
    "UPDATE oracle_mesh_dispatch SET state='failed', termination=? "
    "WHERE state='pending' AND expires_at<=? "
    "AND EXISTS (SELECT 1 FROM queue_background_dispatch AS page "
    "WHERE page.dispatch_id=oracle_mesh_dispatch.dispatch_id "
    "AND json_extract(page.job_operation_json,'$.op')='output_page')"
)


async def settle_expired_pages(store, *, dispatch_id=None) -> int:
    """End the page requests whose time ran out (one named row, or all)."""
    sql, values = _SETTLE_SQL, [PAGE_EXPIRED, _now_iso()]
    if dispatch_id is not None:
        sql += " AND dispatch_id=?"
        values.append(dispatch_id)
    return _changed_rows(await store.db.prepare(sql).bind(*values).run())
