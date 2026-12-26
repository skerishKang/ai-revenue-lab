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
#: What the queue answers when a page request has already ended: no later reply can be taken.
PAGE_GONE = "page_gone"

_IS_PAGE = (
    "EXISTS (SELECT 1 FROM queue_background_dispatch AS page "
    "WHERE page.dispatch_id=oracle_mesh_dispatch.dispatch_id "
    "AND json_extract(page.job_operation_json,'$.op')='output_page')"
)
_SETTLE_SQL = (
    "UPDATE oracle_mesh_dispatch SET state='failed', termination=? "
    "WHERE state='pending' AND expires_at<=? AND " + _IS_PAGE
)


async def settle_expired_pages(store, *, dispatch_id=None) -> int:
    """End the page requests whose time ran out (one named row, or all)."""
    sql, values = _SETTLE_SQL, [PAGE_EXPIRED, _now_iso()]
    if dispatch_id is not None:
        sql += " AND dispatch_id=?"
        values.append(dispatch_id)
    changed = _changed_rows(await store.db.prepare(sql).bind(*values).run())
    if changed:
        wake = getattr(store, "_wake_result_waiters", None)
        if callable(wake):
            wake()
    return changed


async def finish_open_page(store, dispatch_id, outcome):
    """End a page request the PC has answered, from ``pending`` (the answer is inspected, not consumed).

    True when this call ended it, PAGE_GONE when it is a page request that had already ended
    (answered before, failed, or out of time), False for any other row. A request whose time ran
    out is settled first, so it is never ended as answered.
    """
    await settle_expired_pages(store, dispatch_id=dispatch_id)
    written = await store.db.prepare(
        "UPDATE oracle_mesh_dispatch SET state=? WHERE dispatch_id=? AND state='pending' AND " + _IS_PAGE
    ).bind(outcome, dispatch_id).run()
    if _changed_rows(written) == 1:
        wake = getattr(store, "_wake_result_waiters", None)
        if callable(wake):
            wake(dispatch_id)
        return True
    ended = await store.db.prepare(
        "SELECT 1 AS ended FROM oracle_mesh_dispatch WHERE dispatch_id=? AND state<>'pending' AND " + _IS_PAGE
    ).bind(dispatch_id).first()
    return PAGE_GONE if ended is not None else False
