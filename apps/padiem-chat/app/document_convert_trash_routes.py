"""Authenticated routes for recoverable PDF→Markdown results."""
import logging

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .document_convert_store import MAX_DOCUMENT_JOBS_PAGE
from .document_convert_trash import Target
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


async def convert_item_delete(request: Request):
    from .document_convert_routes import _not_found, _resolve_item, _unavailable

    uid, ledger, _, item, job, error = await _resolve_item(request)
    if error is not None:
        return error
    try:
        if not await ledger.trash.ready():
            return _unavailable()
        if not await ledger.trash.move(Target.ITEM, uid, item.id):
            return _busy() if await ledger.get_item(uid, item.id) else _not_found()
        refreshed = await ledger.refresh_job(uid, job.id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_trash_routes", stage="convert_item_delete", exc=exc)
        return _unavailable()
    return JSONResponse({"job": (refreshed or job).public_dict()})


async def convert_job_delete(request: Request):
    from .document_convert_routes import _not_found, _resolve_job, _unavailable

    uid, ledger, _, job, error = await _resolve_job(request)
    if error is not None:
        return error
    try:
        if not await ledger.trash.ready():
            return _unavailable()
        if not await ledger.trash.move(Target.JOB, uid, job.id):
            return _busy() if await ledger.get_job(uid, job.id) else _not_found()
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_trash_routes",
            stage="convert_job_delete", exc=exc)
        return _unavailable()
    return JSONResponse({"job_id": job.id, "deleted_items": job.item_count})


def _busy():
    from .document_convert_routes import _error

    return _error("document_convert_busy", "변환 중에는 삭제할 수 없습니다.", 409)


async def convert_trash_list(request: Request):
    from .document_convert_routes import _identity, _unavailable

    uid, ledger, _, error = await _identity(request)
    if error is not None:
        return error
    try:
        if not await ledger.trash.ready():
            return JSONResponse({"jobs": [], "items": []})
        return JSONResponse(await ledger.trash.list(uid, MAX_DOCUMENT_JOBS_PAGE))
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_trash_routes",
            stage="convert_trash_list", exc=exc)
        return _unavailable()


async def convert_trash_restore(request: Request):
    return await _change_trash(request, restore=True)


async def convert_trash_permanent(request: Request):
    return await _change_trash(request, restore=False)


async def _change_trash(request: Request, *, restore: bool):
    from .document_convert_routes import _identity, _not_found, _unavailable

    uid, ledger, bucket, error = await _identity(request)
    if error is not None:
        return error
    item_id = request.path_params.get("item_id")
    target = Target.ITEM if item_id is not None else Target.JOB
    id_ = item_id if item_id is not None else request.path_params["job_id"]
    try:
        if not await ledger.trash.ready():
            return _unavailable()
        if restore:
            row = await ledger.trash.restore(target, uid, id_)
            if not row:
                return _not_found()
            await ledger.refresh_job(uid, row["job_id"] if target is Target.ITEM else id_)
        elif not await ledger.trash.purge(target, uid, id_, bucket):
            return _not_found()
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_trash_routes",
            stage="change_trash", exc=exc)
        return _unavailable()
    return Response(status_code=204)
