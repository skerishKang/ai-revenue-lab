"""Owner-scoped PDF conversion trash and object-first expiry."""
from datetime import datetime, timedelta, timezone
from enum import Enum
import inspect

from .conversation_purge import DEFAULT_RETENTION_DAYS
from .trash_cursor import trash_after_sql, trash_page


class Target(Enum):
    JOB = "document_convert_jobs"
    ITEM = "document_convert_items"


JOBS = Target.JOB.value
ITEMS = Target.ITEM.value
PAGES = "document_convert_scan_pages"
UPLOAD_PENDING = "upload_pending"
NOT_PENDING = f" AND error_code IS NOT '{UPLOAD_PENDING}'"
PARENT_ACTIVE = (
    f"EXISTS (SELECT 1 FROM {JOBS} parent WHERE parent.id={ITEMS}.job_id "
    f"AND parent.user_id={ITEMS}.user_id AND parent.deleted_at IS NULL)"
)


def active_sql(target: Target) -> str:
    if target is Target.JOB:
        return " AND deleted_at IS NULL"
    return " AND deleted_at IS NULL AND " + PARENT_ACTIVE + NOT_PENDING


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _cutoff(now: datetime) -> str:
    return (now - timedelta(days=DEFAULT_RETENTION_DAYS)).isoformat()


class DocumentConvertTrash:
    def __init__(self, ledger):
        self.ledger = ledger
        self._ready = False

    async def ready(self) -> bool:
        # Probe both tables: old or partially upgraded databases still serve reads.
        if not self._ready:
            for target in Target:
                columns = await self.ledger._all(f"PRAGMA table_info({target.value})")
                if not {"deleted_at", "purging_at"} <= {row["name"] for row in columns}:
                    return False
            self._ready = True
        return True

    async def active(self, target: Target) -> str:
        if await self.ready():
            return active_sql(target)
        return NOT_PENDING if target is Target.ITEM else ""

    async def abandon_upload(self, owner: str, item_id: str):
        now = _now().isoformat()
        await self.ledger._run(
            f"UPDATE {ITEMS} SET status='failed', deleted_at=?, purging_at=? "
            "WHERE id=? AND user_id=? AND error_code=? AND deleted_at IS NULL",
            now, now, item_id, owner, UPLOAD_PENDING,
        )

    async def move(self, target: Target, owner: str, id_: str):
        if target is Target.ITEM:
            idle = "status != 'working'"
        else:
            idle = (f"NOT EXISTS (SELECT 1 FROM {ITEMS} i WHERE i.job_id={JOBS}.id "
                    f"AND i.user_id={JOBS}.user_id AND i.deleted_at IS NULL AND i.status='working')")
        return await self.ledger._first(
            f"UPDATE {target.value} SET deleted_at=? WHERE id=? AND user_id=? AND {idle}"
            + active_sql(target) + " RETURNING id",
            _now().isoformat(), id_, owner,
        )

    async def list(self, owner: str, limit: int):
        jobs = await self.ledger._all(
            f"SELECT id, mode, item_count, deleted_at, purging_at FROM {JOBS} "
            "WHERE user_id=? AND deleted_at IS NOT NULL ORDER BY deleted_at DESC, id LIMIT ?",
            owner, limit,
        )
        items = await self.ledger._all(
            f"SELECT id, job_id, name, deleted_at, purging_at FROM {ITEMS} "
            "WHERE user_id=? AND deleted_at IS NOT NULL AND " + PARENT_ACTIVE + NOT_PENDING
            + " ORDER BY deleted_at DESC, id LIMIT ?",
            owner, limit,
        )
        return {"jobs": jobs, "items": items}

    async def page(self, target: Target, owner: str, limit: int, cursor=None):
        """One kind's trash, newest deletion first, and the next (deleted_at, id) cursor.

        The caller passes the ledger's own page bound, as it does for ``list``.
        """
        after, values = trash_after_sql(cursor)
        if target is Target.JOB:
            sql = f"SELECT id, mode, item_count, deleted_at, purging_at FROM {JOBS} WHERE user_id=? AND deleted_at IS NOT NULL"
        else:
            sql = (f"SELECT id, job_id, name, deleted_at, purging_at FROM {ITEMS} "
                   "WHERE user_id=? AND deleted_at IS NOT NULL AND " + PARENT_ACTIVE + NOT_PENDING)
        rows = await self.ledger._all(
            sql + after + " ORDER BY deleted_at DESC, id DESC LIMIT ?", owner, *values, limit + 1,
        )
        return trash_page(rows, limit)

    async def restore(self, target: Target, owner: str, id_: str):
        parent = " AND " + PARENT_ACTIVE + NOT_PENDING if target is Target.ITEM else ""
        return await self.ledger._first(
            f"UPDATE {target.value} SET deleted_at=NULL WHERE id=? AND user_id=? "
            "AND deleted_at>? AND purging_at IS NULL" + parent + " RETURNING id"
            + (", job_id" if target is Target.ITEM else ""),
            id_, owner, _cutoff(_now()),
        )

    async def purge(self, target: Target, owner: str, id_: str, bucket, *, cutoff=None):
        # Once this claim exists, never restore, even if an object delete failed.
        # Concurrent/retried purges can only remove the same immutable keys.
        parent = " AND " + PARENT_ACTIVE + NOT_PENDING if target is Target.ITEM and cutoff is None else ""
        expiry = " AND (deleted_at<=? OR purging_at IS NOT NULL)" if cutoff else ""
        claimed = await self.ledger._first(
            f"UPDATE {target.value} SET purging_at=COALESCE(purging_at, ?) "
            "WHERE id=? AND user_id=? AND deleted_at IS NOT NULL" + parent + expiry + " RETURNING id",
            _now().isoformat(), id_, owner, *((cutoff,) if cutoff else ()),
        )
        if not claimed:
            return False
        key_field = "job_id" if target is Target.JOB else "id"
        items = await self.ledger._all(
            f"SELECT id, job_id, original_key, markdown_key FROM {ITEMS} WHERE {key_field}=? AND user_id=?",
            id_, owner,
        )
        for item in items:
            await self._purge_item(item, owner, bucket)
        if target is Target.JOB:
            await self.ledger._run(f"DELETE FROM {JOBS} WHERE id=? AND user_id=?", id_, owner)
        return True

    async def _purge_item(self, item, owner, bucket):
        from .document_convert_store import markdown_object_key, scan_page_image_key, scan_page_markdown_key

        pages = await self.ledger._all(
            f"SELECT page_number, markdown_key FROM {PAGES} WHERE item_id=? AND user_id=?", item["id"], owner,
        )
        address = owner, item["job_id"], item["id"]
        keys = dict.fromkeys((item["original_key"], item["markdown_key"], markdown_object_key(*address)))
        for page in pages:
            keys[page["markdown_key"]] = None
            keys[scan_page_image_key(*address, page["page_number"])] = None
            keys[scan_page_markdown_key(*address, page["page_number"])] = None
        for key in keys:
            if key:
                result = bucket.delete(key)
                if inspect.isawaitable(result):
                    await result
        await self.ledger._run(f"DELETE FROM {PAGES} WHERE item_id=? AND user_id=?", item["id"], owner)
        await self.ledger._run(f"DELETE FROM {ITEMS} WHERE id=? AND user_id=?", item["id"], owner)

    async def expire(self, bucket, *, batch_size: int, dry_run: bool, now=None):
        counts = {"jobs": 0, "items": 0, "failed": 0}
        if not await self.ready():
            return counts
        current = now or _now()
        cutoff = _cutoff(current)
        if not dry_run:
            # A stopped process can leave a reservation; the key is still durable.
            await self.ledger._run(
                f"UPDATE {ITEMS} SET status='failed', deleted_at=?, purging_at=? WHERE id IN ("
                f"SELECT id FROM {ITEMS} WHERE error_code=? AND deleted_at IS NULL AND updated_at<=? "
                "ORDER BY updated_at, id LIMIT ?)",
                current.isoformat(), current.isoformat(), UPLOAD_PENDING, cutoff, batch_size,
            )
        for target, label in ((Target.JOB, "jobs"), (Target.ITEM, "items")):
            rows = await self.ledger._all(
                f"SELECT id, user_id FROM {target.value} WHERE deleted_at IS NOT NULL "
                "AND (deleted_at<=? OR purging_at IS NOT NULL) ORDER BY deleted_at, id LIMIT ?",
                cutoff, batch_size,
            )
            for row in rows:
                try:
                    if dry_run or await self.purge(target, row["user_id"], row["id"], bucket, cutoff=cutoff):
                        counts[label] += 1
                except Exception:
                    counts["failed"] += 1
        return counts
