"""PDF to Markdown utility routes (#5568).

One signed-in owner, one work ledger, one conversion per request. The browser
drives the ledger item by item, so a multi-file upload shows per-file progress,
keeps the files that already succeeded when one fails, and survives navigating
away — the state lives in D1 and R2, not in the page.

Storage reuses the private workspace R2 binding and the existing bounded binary
upload reader; the conversion reuses Core's reviewed pypdf boundary through
``padiem_ai_core.pdf_markdown``. No new binding, account system or job engine.

The hot upload path stays at the magic check + R2 + D1: it does not run the
expensive pypdf inspection, so a PDF upload cannot push the Worker past its
resource budget (#5568 production 503). The page count and native-text state
are deferred to the explicit conversion step, which is the only pypdf site on
this surface. A magic-valid but unreadable body is a queued item that fails at
conversion time.
"""

from __future__ import annotations

import asyncio
import inspect
import io
import json
import logging
import os
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote, unquote

from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from .auth_routes import auth_ready, current_user_id
from .feature_usage import record_for_request, util_feature
from .bounded_request_body import (
    RequestBodyTooLarge,
    open_bounded_spooled_request,
    read_bounded_request_body,
)
from .b66_grade_models import (
    B66_ADMIN_GRADE,
    b66_grade_image_model_ids,
    b66_grade_model_id_for_request,
)
from .document_convert_scan import (
    run_scan_pages,
    ScanPublicationUncertain,
    scan_daily_limit_for_grade,
    scan_page_ceiling,
    scan_page_reader,
)
from .document_convert_threads import run_conversion_step
from .document_convert_store import (
    ConvertItemRecord,
    ConvertJobRecord,
    D1DocumentConvertStore,
    JOB_STATUS_DONE,
    JOB_STATUS_FAILED,
    JOB_STATUS_REVIEWED,
    JOB_STATUS_WORKING,
    MAX_DOCUMENT_JOBS_PAGE,
    markdown_object_key,
    validate_item_id,
    validate_job_id,
)
from .document_convert_trash_routes import (
    convert_item_delete as convert_item_delete,
    convert_job_delete as convert_job_delete,
)
from .member_grade_access import verified_member_grade, verified_pc_tool_limits
from .swallowed_failure_log import log_swallowed_failure
from padiem_ai_core.tier_limits import for_pc_limits, MEMBER_LIMITS, TierLimits
from .pdfmd_scan_ocr import plan_scan_pages, scan_ocr_enabled
from .platform_model_authority import is_model_admin
from .usage_gate import UsageDecision
from padiem_ai_core.document_normalization import (
    MAX_BINARY_DOCUMENT_BYTES,
    DocumentNormalizationError,
    _read_member_bounded,
    validate_ooxml_member_name,
)
from padiem_ai_core.pdf_markdown import (
    CONVERT_MODE_FAST,
    CONVERT_MODE_PRECISE,
    ConversionNotices,
    PRECISE_MODE_UNAVAILABLE,
    SUPPORTED_CONVERT_MODES,
    convert_pdf_to_markdown,
    read_pdf_page_count,
)

_LOG = logging.getLogger(__name__)

PDF_MEDIA_TYPE = "application/pdf"
ZIP_MEDIA_TYPE = "application/zip"
MARKDOWN_MEDIA_TYPE = "text/markdown; charset=utf-8"
#: Raw uploads travel as an octet stream with the document type declared in
#: ``X-Padiem-Media-Type``, which is the binary upload convention this app's
#: same-origin guard already exempts by exact route shape.
UPLOAD_MEDIA_TYPE = "application/octet-stream"
UPLOAD_MEDIA_TYPES = frozenset({PDF_MEDIA_TYPE, ZIP_MEDIA_TYPE})
MAX_JOB_BODY_BYTES = 4_096

# Pause new work while COM2 becomes the canonical document runtime (#5710).
# Do not disable existing owner-scoped reads, downloads, reviews or deletes.
PDFMD_NEW_WORK_DISABLED = True

#: A working row older than this deadline is a conversion this process can no
#: longer see (host restart, crash) — the next run request may take it over.
#: A live run answers far sooner than this, and the in-process guard below
#: keeps a still-running conversion from ever being duplicated here.
WORKING_RESTART_AFTER_SECONDS = 600

@dataclass(slots=True)
class _BackgroundRun:
    """One in-flight conversion and the item it will drive to a terminal state."""

    task: asyncio.Task
    ledger: D1DocumentConvertStore
    user_id: str
    item: ConvertItemRecord
    job: ConvertJobRecord
    refund_quota: object | None = None


#: Background conversions started by convert_item_run, keyed by the task that
#: drives them. Kept referenced so a running task cannot be garbage-collected
#: mid-conversion, and kept addressable so a normal shutdown can wait for it
#: instead of closing the host's bindings underneath it (#7608).
_BACKGROUND_RUNS: dict[asyncio.Task, _BackgroundRun] = {}

#: How long a normal shutdown (restart, deploy) waits for in-flight conversions
#: before it stops them. A conversion that answers inside this window writes its
#: own terminal state, so nothing is still writing when the host closes D1, R2
#: and the SQLite reader pool. A conversion still running after it is stopped and
#: recorded as ``convert_interrupted`` (a finished state the owner can run again).
#: The stop shares the unit's 30 s limit with the wait for open requests
#: (GRACEFUL_SHUTDOWN_SECONDS, app/local_server.py, 20 s): conversions are rare and
#: answer streams are constant, so the conversions get the small share (owner
#: decision 12-11). test_9705_stop_budget.py fails when the two stop fitting.
SHUTDOWN_DRAIN_SECONDS = 7.0  # tier-limit-keep: 3 받는 쪽 한계: 서비스 관리자의 정지 제한(유닛 TimeoutStopSec 30초) 안에 열린 요청 대기 20초와 함께 들어가야 하는 문서 변환 종료 대기 시간, 대표 결정 12-11

#: The error code recorded for an item whose conversion the shutdown had to
#: stop. It is a finished state, not a working row: the owner can run it again.
SHUTDOWN_INTERRUPTED_CODE = "convert_interrupted"

#: #7834: a PDF whose every page came back without a native text layer is a
#: scan, and a scan is a failed conversion, not a result to review. The
#: judgement reuses the flag Core already sets per page
#: (``ConvertedPage.native_text_present``, ``pdf_markdown.py:1120``) and the
#: warning it already emits (``unreadable_page:<n>``, ``pdf_markdown.py:1127``)
#: — no new threshold and no second reader. The item keeps the plain-language
#: reason through this code, and the job rolls up to failed through
#: ``refresh_job`` like every other failure (#7803).
SCANNED_NO_TEXT_CODE = "pdf_scanned_no_text"


def _has_no_readable_text(result) -> bool:
    """True when no page of the conversion carried a text layer.

    Only the page flag decides, so a PDF that keeps a header or a page number
    of real text is still a review result: the operator was asked to compare a
    conversion that produced words, and it produced words.
    """

    pages = tuple(getattr(result, "pages", ()) or ())
    if not pages:
        return False
    return not any(getattr(page, "native_text_present", False) for page in pages)

#: Items whose background conversion this process is driving right now.
_RUNNING_ITEMS: set[str] = set()
_NO_STORE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


def _new_work_disabled(request: Request) -> bool:
    # Only the server-composed COM2 host may lift the migration pause.
    return PDFMD_NEW_WORK_DISABLED and not (
        getattr(request.app.state, "pdfmd_com2_ready", False) is True
    )

#: Core stays locale-free, so the sentence is owned here. It states the absence and
#: states that nothing was guessed — the page is never silently left blank.
_PRODUCT_NOTICES = ConversionNotices(
    unreadable_page=(
        "이 페이지에는 추출 가능한 텍스트 레이어가 없습니다. 정밀 변환(OCR)은 이 제품에 "
        "연결되어 있지 않아 내용을 추측해 채우지 않았습니다."
    ),
)


def _error(code: str, message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def _unauthorized() -> JSONResponse:
    return _error("unauthorized", "문서 변환을 사용하려면 로그인이 필요합니다.", 401)


def _unavailable() -> JSONResponse:
    return _error("document_convert_unavailable", "문서 변환을 현재 사용할 수 없습니다.", 503)


def _paused() -> JSONResponse:
    return _error(
        "pdfmd_migration_paused",
        "PDF → Markdown 서비스 이전 작업 중입니다. 신규 업로드와 변환은 준비 후 다시 열립니다. 기존 작업과 다운로드는 이용할 수 있습니다.",
        503,
    )


def _not_found() -> JSONResponse:
    return _error("document_convert_not_found", "변환 작업을 찾을 수 없습니다.", 404)


async def _r2_call(bucket, method: str, *args, **kwargs):
    result = getattr(bucket, method)(*args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


def _bucket(request: Request):
    store = getattr(request.app.state, "workspace_document_store", None)
    return getattr(store, "r2_bucket", None)


async def _object_bytes(obj) -> bytes:
    """Read one R2 object fully, accepting the native and JS object shapes."""

    if obj is None:
        return b""
    body = getattr(obj, "body", None)
    if isinstance(body, (bytes, bytearray, memoryview)):
        return bytes(body)
    read_bytes = getattr(body, "bytes", None)
    if callable(read_bytes):
        payload = read_bytes()
        if inspect.isawaitable(payload):
            payload = await payload
        return bytes(payload)
    if body is not None and hasattr(body, "__aiter__"):
        collected = bytearray()
        async for chunk in body:
            collected.extend(chunk)
        return bytes(collected)
    array_buffer = getattr(obj, "arrayBuffer", None)
    if callable(array_buffer):
        payload = array_buffer()
        if inspect.isawaitable(payload):
            payload = await payload
        as_bytes = getattr(payload, "to_bytes", None)
        return as_bytes() if callable(as_bytes) else bytes(payload)
    return bytes(body if body is not None else obj)


async def _identity(request: Request):
    """Verified owner plus the state this route set needs, or an HTTP refusal."""

    if not auth_ready(request):
        return None, None, None, _unauthorized()
    uid = current_user_id(request)
    if uid is None:
        return None, None, None, _unauthorized()
    ledger = getattr(request.app.state, "document_convert_store", None)
    if not isinstance(ledger, D1DocumentConvertStore):
        return None, None, None, _unavailable()
    bucket = _bucket(request)
    if bucket is None:
        return None, None, None, _unavailable()
    return uid, ledger, bucket, None


def _attachment_headers(filename: str, *, inline: bool = False) -> dict[str, str]:
    disposition = "inline" if inline else "attachment"
    return {
        **_NO_STORE,
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(filename, safe='')}",
    }


def _stem(name: str) -> str:
    cleaned = (name or "").replace("\r", "").replace("\n", "").replace('"', "'").strip()
    base = cleaned[:120].rsplit(".", 1)[0] if "." in cleaned[:120] else cleaned[:116]
    return base or "document"


def _markdown_name(name: str) -> str:
    return f"{_stem(name)}.md"


_CONVERSION_GRADES = ("free", "plus", "pro", "max", "admin")


async def _conversion_grade(request: Request, user_id: str) -> str | JSONResponse:
    """Verified grade for the conversion caps; a store outage stays unavailable."""
    try:
        if await is_model_admin(request, user_id):
            return "admin"
        grade = await verified_member_grade(request, user_id)
        if isinstance(grade, JSONResponse):
            return grade
        return grade
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="conversion_grade", exc=exc)
        return "free"


def _conversion_policy_value(settings: object, name: str, grade: str):
    """Read one per-grade conversion cap; a missing grade falls back to free.

    An explicit ``None`` (the admin "unlimited" page dial) is preserved.
    """
    values = getattr(settings, name, None)
    if not isinstance(values, dict):
        return None
    if grade in values:
        return values[grade]
    return values.get("free")


def _conversion_quota_payload(decision: UsageDecision) -> dict | None:
    if not decision.allowed or decision.count is None or decision.limit is None:
        return None
    return {
        "daily_limit": decision.limit,
        "used": decision.count,
        "remaining": decision.limit - decision.count,
    }


def _conversion_quota_denied(decision: UsageDecision) -> JSONResponse:
    body = {
        "error": {
            "code": decision.code or "conversion_quota_exhausted",
            "message": decision.user_message or "오늘 변환 한도를 다 썼어요. 내일 다시 이용해 주세요.",
        }
    }
    if decision.limit is not None:
        body["conversion"] = {"daily_limit": decision.limit, "remaining": 0}
    return JSONResponse(body, status_code=decision.status_code or 429)


class _ConversionRefundNotApplied(RuntimeError):
    """The charged conversion allowance could not be returned."""


def _conversion_refund(usage_gate, decision: UsageDecision):
    done = False

    async def refund() -> bool:
        nonlocal done
        if done:
            return False
        done = True
        refund_conversion = getattr(usage_gate, "refund_conversion", None)
        if not callable(refund_conversion):
            try:
                raise _ConversionRefundNotApplied("conversion refund unavailable")
            except _ConversionRefundNotApplied as exc:
                log_swallowed_failure(
                    _LOG, event="document_convert_routes", stage="refund_conversion", exc=exc)
            return False
        try:
            applied = await refund_conversion(decision)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="document_convert_routes", stage="refund_conversion", exc=exc)
            return False
        if applied is False:
            try:
                raise _ConversionRefundNotApplied("conversion refund not applied")
            except _ConversionRefundNotApplied as exc:
                log_swallowed_failure(
                    _LOG, event="document_convert_routes", stage="refund_conversion", exc=exc)
            return False
        return True

    return refund


async def convert_jobs_collection(request: Request):
    """POST opens one work ledger; GET lists the owner's recent ledgers."""

    uid, ledger, _bucket_ref, error = await _identity(request)
    if error is not None:
        return error
    if request.method == "GET":
        raw_limit = request.query_params.get("limit")
        try:
            limits = for_pc_limits(await verified_pc_tool_limits(request, uid))
        except Exception:
            limits = MEMBER_LIMITS
        ceiling = limits.document_jobs_page
        limit = ceiling if ceiling is not None else MAX_DOCUMENT_JOBS_PAGE
        if raw_limit not in (None, ""):
            if not raw_limit.isdecimal() or int(raw_limit) < 1 or (ceiling is not None and int(raw_limit) > ceiling):
                return _error("invalid_limit", "요청 페이지 크기가 올바르지 않습니다.", 400)
            limit = int(raw_limit)
        try:
            jobs = await ledger.list_jobs(uid, limit=limit)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="document_convert_routes", stage="convert_jobs_list", exc=exc)
            return _unavailable()
        return JSONResponse({"jobs": [job.public_dict() for job in jobs], "limit": limit,
                             "new_work_enabled": not _new_work_disabled(request)})

    if _new_work_disabled(request):
        return _paused()
    try:
        body = await read_bounded_request_body(request, max_bytes=MAX_JOB_BODY_BYTES)
        raw = json.loads(body.decode("utf-8"))
        if not isinstance(raw, dict) or set(raw) - {"mode"}:
            raise ValueError("shape")
        mode = raw.get("mode") or CONVERT_MODE_FAST
        if mode == CONVERT_MODE_PRECISE:
            return precise_mode_unavailable()
        if mode not in SUPPORTED_CONVERT_MODES:
            raise ValueError("mode")
    except RequestBodyTooLarge:
        return _error("invalid_request", "요청이 너무 큽니다.", 413)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return _error("invalid_request", '요청은 {"mode": "fast"|"verify"} 형식이어야 합니다.', 422)
    try:
        job = await ledger.create_job(uid, mode=mode)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="convert_job_create", exc=exc)
        return _unavailable()
    return JSONResponse({"job": job.public_dict()}, status_code=201)


def precise_mode_unavailable() -> JSONResponse:
    """정밀 변환 is refused with the engine's own code, never faked as running."""

    return _error(
        PRECISE_MODE_UNAVAILABLE,
        "정밀 변환(OCR)은 현재 이 제품에 연결되어 있지 않습니다. 빠른 변환과 검증 변환을 사용하세요.",
        422,
    )


async def _resolve_job(request: Request):
    uid, ledger, bucket, error = await _identity(request)
    if error is not None:
        return None, None, None, None, error
    try:
        job_id = validate_job_id(request.path_params.get("job_id"))
    except ValueError:
        job_id = None
    if job_id is None:
        return None, None, None, None, _not_found()
    try:
        job = await ledger.get_job(uid, job_id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="resolve_job", exc=exc)
        return None, None, None, None, _unavailable()
    if job is None:
        return None, None, None, None, _not_found()
    return uid, ledger, bucket, job, None


def _pdf_members(spool):
    """Yield every member of an uploaded archive, path-checked and inflate-bounded.

    Member names go through the repository's one archive path-safety predicate and
    every read goes through the canonical bounded member reader, so a declared
    size cannot be amplified by the deflate stream past the byte ceiling a single
    document upload already carries. A member that is not a PDF is still yielded;
    the upload loop rejects it with ``pdf_magic_mismatch`` so the caller sees
    what was not converted.
    """

    with zipfile.ZipFile(spool) as archive:
        inflated = 0
        for info in archive.infolist():
            if info.is_dir():
                continue
            member_name = validate_ooxml_member_name(info.filename)
            payload = _read_member_bounded(
                archive, info, max_bytes=MAX_BINARY_DOCUMENT_BYTES
            )
            inflated += len(payload)
            if inflated > MAX_BINARY_DOCUMENT_BYTES:
                raise DocumentNormalizationError(
                    "archive_expansion_limit",
                    "The archive expands past the bytes one document upload may carry.",
                )
            yield member_name.rsplit("/", 1)[-1], payload


async def convert_job_files(request: Request):
    """Upload one PDF, or a ZIP of PDFs, into an existing work ledger."""

    if _new_work_disabled(request):
        return _paused()
    uid, ledger, bucket, job, error = await _resolve_job(request)
    if error is not None:
        return error
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    declared_media = request.headers.get("x-padiem-media-type")
    encoded_name = request.headers.get("x-padiem-filename")
    if (
        media_type != UPLOAD_MEDIA_TYPE
        or declared_media not in UPLOAD_MEDIA_TYPES
        or not encoded_name
        or len(encoded_name) > 512
    ):
        return _error("invalid_document", "PDF 또는 ZIP 파일만 업로드할 수 있습니다.", 422)
    upload_kind = declared_media
    try:
        upload_name = unquote(encoded_name, encoding="utf-8", errors="strict")
    except (UnicodeDecodeError, ValueError):
        return _error("invalid_document", "파일 이름이 올바르지 않습니다.", 422)
    settings = getattr(request.app.state, "settings", None)
    size_limit = None
    if settings is not None:
        grade = await _conversion_grade(request, uid)
        if isinstance(grade, JSONResponse):
            return grade
        size_limit = _conversion_policy_value(settings, "conversion_max_bytes", grade)
    created = []
    rejected: list[dict[str, str]] = []
    try:
        async with open_bounded_spooled_request(
            request, max_bytes=MAX_BINARY_DOCUMENT_BYTES
        ) as spool:
            if upload_kind == ZIP_MEDIA_TYPE:
                members = _pdf_members(spool)
            else:
                single = spool.read()
                members = iter([(upload_name, single)])
            pdf_total = 0
            for name, payload in members:
                if not payload.startswith(b"%PDF-"):
                    rejected.append({"name": name[:120], "code": "pdf_magic_mismatch"})
                    continue
                if size_limit is not None and len(payload) > size_limit:
                    raise DocumentNormalizationError(
                        "document_size_limit",
                        f"파일이 회원 등급의 변환 크기 상한({size_limit // (1024 * 1024)}MB)을 넘었습니다.",
                    )
                pdf_total += len(payload)
                if size_limit is not None and pdf_total > size_limit:
                    raise DocumentNormalizationError(
                        "document_size_limit",
                        f"ZIP 안 PDF 용량 합계가 회원 등급의 변환 크기 상한({size_limit // (1024 * 1024)}MB)을 넘었습니다.",
                    )
                async def put_original(key):
                    await _r2_call(bucket, "put", key, payload, httpMetadata={"contentType": PDF_MEDIA_TYPE})

                async def discard_original(key):
                    await _r2_call(bucket, "delete", key)

                try:
                    item = await ledger.add_item(
                        uid, job.id, name=name, page_count=0, probe=None,
                        put_original=put_original, discard_original=discard_original,
                    )
                except LookupError:
                    return _not_found()
                except Exception as exc:
                    log_swallowed_failure(
                        _LOG, event="document_convert_routes", stage="convert_job_files_add_item", exc=exc)
                    return _unavailable()
                created.append(item)
    except RequestBodyTooLarge:
        return _error("document_too_large", "파일이 너무 큽니다.", 413)
    except DocumentNormalizationError as exc:
        return _error(exc.code, exc.safe_message,
                      413 if exc.code == "document_size_limit" else 422)
    except zipfile.BadZipFile:
        return _error("invalid_archive", "압축 파일을 열 수 없습니다.", 422)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="convert_job_files", exc=exc)
        return _unavailable()
    if not created and not rejected:
        return _error("empty_archive", "변환할 PDF가 없습니다.", 422)
    if not created and upload_kind != ZIP_MEDIA_TYPE:
        return _error(
            rejected[0]["code"], "업로드한 문서를 변환 대상으로 읽을 수 없습니다.", 422
        )
    try:
        refreshed = await ledger.refresh_job(uid, job.id)
    except Exception:
        refreshed = None
    return JSONResponse(
        {
            "job": (refreshed or job).public_dict(),
            "items": [item.public_dict() for item in created],
            "rejected": rejected,
        },
        status_code=201,
    )


async def _resolve_item(request: Request):
    uid, ledger, bucket, error = await _identity(request)
    if error is not None:
        return None, None, None, None, None, error
    try:
        item_id = validate_item_id(request.path_params.get("item_id"))
    except ValueError:
        item_id = None
    if item_id is None:
        return None, None, None, None, None, _not_found()
    try:
        item = await ledger.get_item(uid, item_id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="resolve_item_get_item", exc=exc)
        return None, None, None, None, None, _unavailable()
    if item is None:
        return None, None, None, None, None, _not_found()
    try:
        job = await ledger.get_job(uid, item.job_id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="resolve_item_get_job", exc=exc)
        return None, None, None, None, None, _unavailable()
    if job is None:
        return None, None, None, None, None, _not_found()
    return uid, ledger, bucket, item, job, None


def _working_stale(item) -> bool:
    """True when a working row is older than the restart deadline.

    A live run writes the working row only once, so a row stuck working past
    the deadline is one this process can no longer see (host restart, crash);
    the next run request may start over. A run this process is driving is
    already excluded by the in-process guard before this check.
    """

    try:
        updated = datetime.fromisoformat(str(item.updated_at).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return True
    return (
        datetime.now(timezone.utc) - updated
    ).total_seconds() >= WORKING_RESTART_AFTER_SECONDS


async def _exceeds_page_limit(bucket, item, page_limit: int) -> bool:
    """True when the stored original's own page count is over the ceiling.

    Reads the page count and nothing else, through Core's one reviewed reader,
    so this answer is the number the conversion would report. An original whose
    count cannot be read here (damaged, encrypted) answers ``False`` and is left
    to the conversion, which records the failure it always recorded.
    """

    try:
        obj = await _r2_call(bucket, "get", item.original_key)
        payload = await _object_bytes(obj)
        page_count = await asyncio.to_thread(
            read_pdf_page_count,
            name=item.name,
            media_type=PDF_MEDIA_TYPE,
            payload=payload,
        )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="exceeds_page_limit", exc=exc)
        return False
    return page_count > page_limit


async def _run_conversion(
    ledger,
    bucket,
    uid: str,
    item,
    job,
    page_limit: int | None = None,
    scan_model_id: str | None = None,
    scan_limits: TierLimits = MEMBER_LIMITS,
    scan_grade: str | None = None,
    refund_quota=None,
    scan_restart: bool = False,
    scan_accepted_models: tuple[str, ...] | None = None,
) -> None:
    """Convert, store, record failure and roll the job up — the request-free
    half of convert_item_run. Every state change is the same ledger path the
    synchronous route used.

    ``scan_model_id`` is present only when the deployment switch is on and the
    owner's grade resolved to a model. With it absent this function is exactly
    the conversion it was before the scan slice: one Core conversion, no page
    rows, no model call.
    """

    async def fail_item(code: str, status: int, **kwargs):
        response = await _fail(ledger, uid, item, job, code, status, **kwargs)
        if refund_quota is not None:
            await refund_quota()
        return response

    try:
        try:
            obj = await _r2_call(bucket, "get", item.original_key)
            payload = await _object_bytes(obj)
            if scan_model_id:
                plan = await run_conversion_step(
                    plan_scan_pages,
                    name=item.name,
                    media_type=PDF_MEDIA_TYPE,
                    payload=payload,
                    max_pages=scan_page_ceiling(page_limit),
                    enabled=True,
                )
                if plan.scan_pages:
                    result = await run_conversion_step(
                        convert_pdf_to_markdown,
                        name=item.name, media_type=PDF_MEDIA_TYPE, payload=payload,
                        mode=job.mode, notices=_PRODUCT_NOTICES,
                    )
                    if page_limit is not None and result.page_count > page_limit:
                        await fail_item("document_page_limit", 422)
                        return
                    # Owner decision 2026-12-17: the page names its grade so B14
                    # reads that grade's image order, and an answer from a model
                    # in that order is this page's answer.
                    reader = scan_page_reader(
                        model=scan_model_id,
                        proof_secret=os.getenv("PADIEM_B14_SERVICE_PROOF_SECRET"),
                        accepted_models=(
                            scan_accepted_models
                            if scan_accepted_models is not None
                            else b66_grade_image_model_ids(scan_grade)
                        ),
                        product_tier=scan_grade,
                    )
                    scan_result = await run_scan_pages(
                        ledger=ledger,
                        bucket=bucket,
                        user_id=uid,
                        item=item,
                        job=job,
                        plan=plan,
                        reader=reader,
                        base_markdown=result.markdown,
                        daily_limit=scan_daily_limit_for_grade(scan_limits.scan_daily_pages),
                        restart=scan_restart,
                    )
                    if (isinstance(scan_result, dict)
                            and scan_result.get("status") == JOB_STATUS_FAILED
                            and refund_quota is not None):
                        await refund_quota()
                    return
            result = await run_conversion_step(
                convert_pdf_to_markdown,
                name=item.name, media_type=PDF_MEDIA_TYPE, payload=payload,
                mode=job.mode, notices=_PRODUCT_NOTICES,
            )
            if page_limit is not None and result.page_count > page_limit:
                # Checked on the conversion result: over-limit items fail
                # before markdown or completion state is written, nothing
                # is stored, and the reason travels with the item.
                await fail_item("document_page_limit", 422)
                return
            if _has_no_readable_text(result):
                # A scan has no result to compare. Recorded as the failure it
                # is, before any markdown object is written, so the history
                # shows 실패 with the reason instead of 검토중 over an empty
                # comparison.
                await fail_item(
                    SCANNED_NO_TEXT_CODE, 422, page_count=result.page_count,
                )
                return
        except DocumentNormalizationError as exc:
            await fail_item(exc.code, 422)
            return
        except ScanPublicationUncertain:
            return
        except Exception:
            await fail_item("convert_failed", 503)
            return
        key = markdown_object_key(uid, job.id, item.id)
        try:
            await _r2_call(
                bucket, "put", key, result.markdown.encode("utf-8"),
                httpMetadata={"contentType": "text/markdown"},
            )
        except Exception:
            await fail_item("convert_store_unavailable", 503)
            return
        try:
            await ledger.complete_item(
                uid,
                item.id,
                status=JOB_STATUS_REVIEWED,
                page_count=result.page_count,
                character_count=len(result.markdown),
                markdown_key=key,
                report=result.public_dict(),
                error_code=None,
            )
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="document_convert_routes", stage="run_conversion_complete_item", exc=exc)
            # The UPDATE might have committed. Retain bytes and let the ledger
            # decide whether a later run needs to recover the working claim.
            return
        # A summary failure cannot roll back a result that is already readable
        # or that the owner may have just moved to the trash.
        try:
            await ledger.refresh_job(uid, job.id)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="document_convert_routes", stage="run_conversion_refresh_job", exc=exc)
            pass
    except Exception:
        # _fail swallows its own ledger errors; an escape here would leave the
        # row working until the restart deadline takes it over, so the net
        # still records the failure instead of leaking the exception.
        await fail_item("convert_failed", 503)


async def drain_background_runs(timeout: float | None = None) -> int:
    """Finish or stop every in-flight conversion before the host closes.

    Registered as a shutdown hook ahead of the host's own hooks, so this runs
    while D1, R2 and the SQLite readers are still open. A conversion that
    finishes inside the window records its own result and result-time failure;
    the ones still running are cancelled and then recorded as finished, because
    a row left ``working`` is the one state the owner cannot act on. Returns
    how many conversions this had to stop.
    """

    if not _BACKGROUND_RUNS:
        return 0
    window = SHUTDOWN_DRAIN_SECONDS if timeout is None else timeout
    pending = [run for run in list(_BACKGROUND_RUNS.values()) if not run.task.done()]
    if not pending:
        return 0
    await asyncio.wait([run.task for run in pending], timeout=window)
    unfinished = [run for run in pending if not run.task.done()]
    for run in unfinished:
        run.task.cancel()
    if unfinished:
        await asyncio.gather(*(run.task for run in unfinished), return_exceptions=True)
        for run in unfinished:
            await _record_stopped_run(run)
    return len(unfinished)


async def _record_stopped_run(run: _BackgroundRun) -> None:
    """Give an interrupted item a finished state instead of a working one.

    Re-read first, so a run that stored its result before the cancel is left
    exactly as it is and a completed item is never rewritten as failed. If even
    this write cannot land, the 600-second restart deadline
    (``WORKING_RESTART_AFTER_SECONDS``) still lets the owner's next run request
    take the row over, so no item depends on this one write to leave
    ``working``.
    """

    try:
        current = await run.ledger.get_item(run.user_id, run.item.id)
        if current is None or current.markdown_key is not None:
            return
        if current.status != JOB_STATUS_WORKING:
            return
        await _fail(
            run.ledger, run.user_id, current, run.job, SHUTDOWN_INTERRUPTED_CODE, 503
        )
        if run.refund_quota is not None:
            await run.refund_quota()
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="record_stopped_run", exc=exc)
        pass


async def convert_item_run(request: Request):
    """Start one item's conversion and answer 202 with the working item.

    The conversion runs in a background task: the front edge answers a long
    request with 504 while the origin is still converting, so the request that
    starts the work must not be the one that waits for it. The browser follows
    the item detail until the result is stored. An item this process is already
    converting — or one whose working row is recent — is answered with its
    current state instead of a second conversion.

    Two run requests for one item can both pass that check before either has
    written anything, on one worker process or on two (#7543 S09). The ledger
    claim decides between them: only the request whose conditional update
    changed the row consumes the daily allowance and starts the conversion;
    the other answers with the item's current state. A claim whose run is then
    refused by the allowance is put back, so the refusal leaves the item as it
    was.
    """

    if _new_work_disabled(request):
        return _paused()
    resolved = await _resolve_item(request)
    if resolved[-1] is not None:
        return resolved[-1]
    uid, ledger, bucket, item, job, _error = resolved
    retry_failed = item.status == JOB_STATUS_FAILED
    if item.markdown_key is not None and not retry_failed:
        return JSONResponse({"item": item.public_dict(), "job": job.public_dict()})
    if item.id in _RUNNING_ITEMS or (
        item.status == JOB_STATUS_WORKING and not _working_stale(item)
    ):
        return JSONResponse(
            {"item": item.public_dict(), "job": job.public_dict()},
            status_code=202,
        )
    settings = getattr(request.app.state, "settings", None)
    usage_gate = getattr(request.app.state, "usage_gate", None)
    usage_gate_enforced = usage_gate is not None and getattr(
        request.app.state, "usage_gate_enforced", False
    )
    grade: str | None = None
    if settings is not None or usage_gate_enforced:
        grade = await _conversion_grade(request, uid)
        if isinstance(grade, JSONResponse):
            return grade
    page_limit = None
    if settings is not None and grade is not None:
        page_limit = _conversion_policy_value(
            settings, "conversion_max_pages", grade
        )
    if page_limit is not None and await _exceeds_page_limit(bucket, item, page_limit):
        # Decided from the page count alone, before the claim and before the
        # daily allowance: nothing was converted, so nothing is charged. The
        # code and the wording are the ones the result-time check used.
        if retry_failed:
            return JSONResponse(
                {
                    "error": {
                        "code": "document_page_limit",
                        "message": "회원 등급의 페이지 상한을 넘어 바꾸지 못했습니다.",
                    },
                    "item": item.public_dict(),
                    "job": job.public_dict(),
                },
                status_code=422,
            )
        return await _fail(ledger, uid, item, job, "document_page_limit", 422)
    try:
        working = await ledger.claim_item_run(uid, item)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="convert_item_run_claim", exc=exc)
        return _unavailable()
    if working is None:
        # Another request changed the row first: it owns this run.
        return await _run_already_claimed(ledger, uid, item, job)
    envelope: dict | None = None
    refund_quota = None
    if usage_gate_enforced:
        started = False
        try:
            decision = await usage_gate.authorize_conversion(user_id=uid, grade=grade)
            if not decision.allowed:
                if retry_failed:
                    body: dict = {
                        "error": {
                            "code": decision.code or "conversion_unavailable",
                            "message": decision.user_message or "현재 사용 한도를 확인할 수 없습니다.",
                        },
                        "item": item.public_dict(),
                        "job": job.public_dict(),
                    }
                    if decision.limit is not None:
                        body["conversion"] = {"daily_limit": decision.limit, "remaining": 0}
                    return JSONResponse(body, status_code=decision.status_code or 503)
                if decision.code != "conversion_quota_exhausted":
                    # #7799: a refusal that is not the daily quota (the usage
                    # check itself failed) is a finished failure, not a queued
                    # row: the item and its job must read 실패, with the reason
                    # on the item, so the history never leaves the work 준비중.
                    failed = await ledger.complete_item(
                        uid,
                        item.id,
                        status=JOB_STATUS_FAILED,
                        page_count=item.page_count,
                        character_count=0,
                        markdown_key=None,
                        report=None,
                        error_code=decision.code or "convert_failed",
                    )
                    refreshed = await ledger.refresh_job(uid, job.id)
                    started = True
                    return JSONResponse(
                        {
                            "error": {
                                "code": decision.code or "conversion_unavailable",
                                "message": decision.user_message or "현재 사용 한도를 확인할 수 없습니다.",
                            },
                            "item": (failed or item).public_dict(),
                            "job": (refreshed or job).public_dict(),
                        },
                        status_code=decision.status_code or 503,
                    )
                return _conversion_quota_denied(decision)
            envelope = _conversion_quota_payload(decision)
            refund_quota = _conversion_refund(usage_gate, decision)
            started = True
        finally:
            if not started:
                await _release_run_claim(ledger, uid, working, item)
    try:
        try:
            scan_limits = for_pc_limits(await verified_pc_tool_limits(request, uid))
        except Exception:
            scan_limits = MEMBER_LIMITS
        scan_model_id: str | None = None
        scan_accepted_models: tuple[str, ...] = ()
        if scan_ocr_enabled() and grade is not None:
            try:
                if grade == B66_ADMIN_GRADE:
                    from . import tier_order_runtime
                    from .model_policy import current_admin_model_id, tier_image_model_ids
                    await tier_order_runtime.refresh_from_request(request)
                    scan_model_id = current_admin_model_id() or None
                    scan_accepted_models = tier_image_model_ids(grade)
                else:
                    scan_model_id = await b66_grade_model_id_for_request(request, grade)
                    scan_accepted_models = b66_grade_image_model_ids(grade)
            except Exception:
                # A grade with no resolvable model keeps the existing conversion;
                # it never gets a model this code chose on its own.
                scan_model_id = None
                scan_accepted_models = ()
        await record_for_request(request, util_feature("pdfmd"))
        _RUNNING_ITEMS.add(item.id)
        try:
            task = asyncio.create_task(
                _run_conversion(
                    ledger, bucket, uid, working, job, page_limit, scan_model_id,
                    scan_limits, grade if scan_model_id else None,
                    refund_quota=refund_quota,
                    scan_restart=retry_failed,
                    scan_accepted_models=scan_accepted_models,
                )
            )
        except BaseException:
            _RUNNING_ITEMS.discard(item.id)
            raise
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="start_conversion", exc=exc)
        failed = await _fail(ledger, uid, working, job, "convert_failed", 503)
        if refund_quota is not None:
            await refund_quota()
        return failed

    def _release_run(done: asyncio.Task) -> None:
        _RUNNING_ITEMS.discard(item.id)
        _BACKGROUND_RUNS.pop(done, None)

    task.add_done_callback(_release_run)
    _BACKGROUND_RUNS[task] = _BackgroundRun(
        task=task, ledger=ledger, user_id=uid, item=working, job=job,
        refund_quota=refund_quota,
    )
    body = {"item": working.public_dict(), "job": job.public_dict()}
    if envelope is not None:
        body["conversion"] = envelope
    return JSONResponse(body, status_code=202)


async def _run_already_claimed(ledger, uid: str, item, job) -> JSONResponse:
    """Answer a run request that lost the ledger claim with the item as it is now."""

    try:
        current = await ledger.get_item(uid, item.id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="run_already_claimed_get_item", exc=exc)
        return _unavailable()
    if current is None:
        # The item was removed while this request was on its way to the write;
        # that has always been answered as a write that did not land.
        return _unavailable()
    body = {"item": current.public_dict(), "job": job.public_dict()}
    if current.markdown_key is not None:
        return JSONResponse(body)
    return JSONResponse(body, status_code=202)


async def _release_run_claim(ledger, uid: str, working, item) -> None:
    """Put a claimed item back when its run was refused before it started.

    If the ledger cannot be written right now the row stays ``working`` with
    no run behind it, and the restart deadline lets the next run request take
    it over — the same recovery a host restart relies on.
    """

    try:
        await ledger.release_item_run(uid, working, item)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="release_run_claim", exc=exc)
        pass


async def _fail(
    ledger, uid: str, item, job, code: str, status: int, page_count: int | None = None
) -> JSONResponse:
    """Mark only this item failed; the ledger keeps every result that did succeed.

    ``page_count`` lets a failure that already knows the page count report it,
    so a scanned PDF still shows "(5쪽)" beside 실패.
    """

    try:
        failed = await ledger.complete_item(
            uid,
            item.id,
            status=JOB_STATUS_FAILED,
            page_count=item.page_count if page_count is None else page_count,
            character_count=0,
            markdown_key=None,
            report=None,
            error_code=code,
        )
        refreshed = await ledger.refresh_job(uid, job.id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="fail_refresh_job", exc=exc)
        return _unavailable()
    return JSONResponse(
        {
            "item": (failed or item).public_dict(),
            "job": (refreshed or job).public_dict(),
        },
        status_code=status,
    )


async def convert_item_review(request: Request):
    """검토 완료 — the owner accepted this result, so the item reaches 완료."""

    resolved = await _resolve_item(request)
    if resolved[-1] is not None:
        return resolved[-1]
    uid, ledger, _bucket, item, job, _error = resolved
    if item.markdown_key is None:
        return _not_found()
    try:
        updated = await ledger.set_item_status(uid, item.id, JOB_STATUS_DONE)
        refreshed = await ledger.refresh_job(uid, job.id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="convert_item_review", exc=exc)
        return _unavailable()
    if updated is None:
        return _unavailable()
    return JSONResponse({"item": updated.public_dict(), "job": (refreshed or job).public_dict()})


async def _stream_object(bucket, key: str, media_type: str, headers: dict[str, str]):
    try:
        obj = await _r2_call(bucket, "get", key)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="stream_object_get", exc=exc)
        return _unavailable()
    if obj is None:
        return _not_found()
    body = getattr(obj, "body", None)

    async def chunks():
        if body is not None and hasattr(body, "__aiter__"):
            async for chunk in body:
                yield bytes(chunk)
        elif body is not None and hasattr(body, "getReader"):
            reader = body.getReader()
            try:
                while True:
                    chunk = reader.read()
                    if inspect.isawaitable(chunk):
                        chunk = await chunk
                    if chunk.get("done"):
                        break
                    yield bytes(chunk["value"])
            finally:
                release = getattr(reader, "releaseLock", None)
                if callable(release):
                    release()
        else:
            array_buffer = getattr(obj, "arrayBuffer", None)
            if callable(array_buffer):
                payload = array_buffer()
                if inspect.isawaitable(payload):
                    payload = await payload
                as_bytes = getattr(payload, "to_bytes", None)
                yield as_bytes() if callable(as_bytes) else bytes(payload)
            else:
                yield bytes(body if body is not None else obj)

    return StreamingResponse(chunks(), media_type=media_type, headers=headers)


async def convert_item_markdown(request: Request):
    """Read or download one converted item's Markdown — never by a raw R2 key."""

    resolved = await _resolve_item(request)
    if resolved[-1] is not None:
        return resolved[-1]
    _uid, _ledger, bucket, item, _job, _error = resolved
    if item.markdown_key is None:
        return _not_found()
    return await _stream_object(
        bucket,
        item.markdown_key,
        MARKDOWN_MEDIA_TYPE,
        _attachment_headers(
            _markdown_name(item.name), inline=request.query_params.get("display") == "inline"
        ),
    )


async def convert_item_original(request: Request):
    """Stream the preserved original PDF back to its own owner."""

    resolved = await _resolve_item(request)
    if resolved[-1] is not None:
        return resolved[-1]
    _uid, _ledger, bucket, item, _job, _error = resolved
    return await _stream_object(
        bucket,
        item.original_key,
        PDF_MEDIA_TYPE,
        _attachment_headers(
            f"{_stem(item.name)}.pdf", inline=request.query_params.get("display") == "inline"
        ),
    )


async def convert_item_detail(request: Request):
    """One item's own state and bounded report — what Screen B reviews."""

    resolved = await _resolve_item(request)
    if resolved[-1] is not None:
        return resolved[-1]
    _uid, _ledger, _bucket, item, job, _error = resolved
    return JSONResponse({"item": item.public_dict(), "job": job.public_dict()})


async def convert_job_detail(request: Request):
    resolved = await _resolve_job(request)
    if resolved[-1] is not None:
        return resolved[-1]
    uid, ledger, _bucket, job, _error = resolved
    try:
        items = await ledger.list_items(uid, job.id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="convert_job_detail", exc=exc)
        return _unavailable()
    return JSONResponse({"job": job.public_dict(), "items": [item.public_dict() for item in items]})


async def convert_job_archive(request: Request):
    """ZIP all converted Markdown in the ledger, or a requested ready subset."""

    resolved = await _resolve_job(request)
    if resolved[-1] is not None:
        return resolved[-1]
    uid, ledger, bucket, job, _error = resolved
    try:
        items = await ledger.list_items(uid, job.id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="convert_job_archive_list_items", exc=exc)
        return _unavailable()
    raw_selection = request.query_params.getlist("item_id")
    manifest_items = items
    if raw_selection:
        selected_ids = set()
        for raw_item_id in raw_selection:
            try:
                selected_ids.add(validate_item_id(raw_item_id))
            except ValueError:
                return _not_found()
        job_item_ids = {item.id for item in items}
        if not selected_ids.issubset(job_item_ids):
            return _not_found()
        selected_items = [item for item in items if item.id in selected_ids]
        if any(item.markdown_key is None for item in selected_items):
            return _error("document_convert_not_ready", "선택한 결과가 아직 준비되지 않았습니다.", 422)
        converted = selected_items
        manifest_items = selected_items
    else:
        converted = [item for item in items if item.markdown_key is not None]
    if not converted:
        return _not_found()
    bundle = io.BytesIO()
    used_names: set[str] = set()
    manifest: list[dict[str, object]] = []
    try:
        with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as archive:
            for item in converted:
                obj = await _r2_call(bucket, "get", item.markdown_key)
                if obj is None:
                    continue
                payload = await _object_bytes(obj)
                base = _markdown_name(item.name)
                member = base
                counter = 2
                while member in used_names:
                    member = f"{base[:-3]}-{counter}.md"
                    counter += 1
                used_names.add(member)
                archive.writestr(validate_ooxml_member_name(member), payload)
                report = item.report or {}
                manifest.append({
                    "member": member,
                    "name": item.name,
                    "page_count": item.page_count,
                    "character_count": item.character_count,
                    "status": item.status,
                    "mode": job.mode,
                    "warnings": report.get("warnings", []),
                    "mismatches": report.get("mismatches", []),
                })
            archive.writestr(
                "manifest.json",
                json.dumps(
                    {
                        "job_id": job.id,
                        "mode": job.mode,
                        "converted": len(manifest),
                        "failed": [
                            {"name": item.name, "code": item.error_code}
                            for item in manifest_items
                            if item.status == JOB_STATUS_FAILED
                        ],
                        "files": manifest,
                    },
                    ensure_ascii=False,
                    indent=2,
                ).encode("utf-8"),
            )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="document_convert_routes", stage="convert_job_archive_bundle", exc=exc)
        return _unavailable()
    return Response(
        content=bundle.getvalue(),
        media_type=ZIP_MEDIA_TYPE,
        headers=_attachment_headers(f"pdf-to-markdown-{job.id}.zip"),
    )
