from __future__ import annotations

import json
import inspect
import logging
from urllib.parse import unquote

from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from .auth_routes import auth_ready, current_user_id
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body, open_bounded_spooled_request
from padiem_ai_core.document_normalization import (
    DocumentNormalizationError,
    MAX_BINARY_DOCUMENT_BYTES,
    normalize_document_name,
)
from padiem_ai_core.document_parser_boundary import (
    parse_binary_document_via_authority_async,
    production_worker_runtime,
)
from .documents import DocumentValidationError, validate_document_fields
from .purge_marker import release_stale_marker, unmark_after_failure
from .history import HistoryStore, validate_project_id
from .request_contract import COUNTRIES
from .project_files import (
    BINARY_PROJECT_FILE_MEDIA,
    DEFAULT_OWNER_FILES_PAGE,
    IMAGE_PROJECT_FILE_MEDIA,
    MAX_OWNER_FILES_PAGE,
    OwnerFileCursorError,
    ProjectFileLimitError,
    ProjectFileStore,
    UTIL_DOC_KINDS,
    original_object_missing,
    project_file_trash_expired,
    _extracted_media_type,
    decode_owner_file_cursor,
    encode_owner_file_cursor,
    image_media_type_matches,
    validate_file_id,
)
from .trash_cursor import TrashCursorError
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


def _project_original_object_key(user_id: str, project_id: str, file_id: str) -> str:
    # All identifiers originate from an authenticated session and validated IDs.
    return f"projects/{user_id}/{project_id}/originals/{file_id}"


async def _r2_call(bucket, method: str, *args, **kwargs):
    result = getattr(bucket, method)(*args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


class OriginalStorageUnavailable(RuntimeError):
    """The original-bytes bucket is not bound; the row cannot keep its original."""


async def save_binary_project_file(
    request: Request, *, uid: str, pid: str, name: str, media_type: str, data,
    doc_kind: str = "",
):
    """Store one binary project file through the unchanged save flow.

    *data* is a seekable binary file (the direct route's spool or the tus
    completion file); the helper seeks as needed. Shared by both entry points so
    the tus hand-off keeps the same parsing authority, row creation and
    original-bytes object storage (docs/research/LARGE_UPLOAD_1GB_DESIGN_20261101.md
    A안 1단계). *doc_kind* names the uploader's result kind (the council app's
    speech/sns/meeting/book) so a library list can group them; empty keeps the
    pre-existing call contract. Raises the validation errors the collection
    route already maps (DocumentValidationError · DocumentNormalizationError ·
    ValueError · ProjectFileLimitError) and OriginalStorageUnavailable for
    storage outages.
    """
    store: ProjectFileStore = request.app.state.project_file_store
    image_body = None
    if media_type in IMAGE_PROJECT_FILE_MEDIA:
        # #5728 — an image is preserved byte-for-byte: no document
        # parser runs, the stored record keeps its original
        # media_type and an empty text body, and the owner re-reads
        # the exact original through the /original route. The
        # declared type must still match the actual bytes — the
        # same honesty the document path enforces through its
        # parser's format checks.
        image_body = data.read()
        if not image_media_type_matches(media_type, image_body[:12]):
            raise DocumentValidationError("이미지 형식이 일치하지 않습니다.")
        created = await store.create_file(
            uid, pid, name, media_type, "",
            **({"doc_kind": doc_kind} if doc_kind else {}),
        )
    else:
        # Local Core PDF parsing can use the seekable file directly.
        # The Worker isolated-parser wire contract still requires bytes.
        source = data if media_type == "application/pdf" and not production_worker_runtime() else data.read()
        # #6126: a .hwp name is judged by the file's own first bytes. The OLE2
        # compound signature is the older binary Hangul format — refused with
        # the one save-as-HWPX code before any parse (both entry points map it
        # through guidance_for_reason_code). A ZIP local header is a mislabeled
        # real HWPX package: it parses under its real HWPX identity (the Core
        # identity rules are frozen) while the record keeps the owner's
        # normalized original name.
        from .binary_documents import legacy_hwp_parse_name

        parse_name = legacy_hwp_parse_name(name, media_type, source)
        hwp_mislabeled = parse_name != name
        parsed = await parse_binary_document_via_authority_async(
            name=parse_name, media_type=media_type, payload=source,
        )
        record_name = normalize_document_name(name) if hwp_mislabeled else parsed.name
        created = await store.create_file(
            uid, pid, record_name, _extracted_media_type(parsed.media_type), parsed.text,
            **({"doc_kind": doc_kind} if doc_kind else {}),
        )
    workspace_store = getattr(request.app.state, "workspace_document_store", None)
    bucket = getattr(workspace_store, "r2_bucket", None)
    if bucket is None:
        await store.delete_file(uid, pid, created.id)
        raise OriginalStorageUnavailable()
    try:
        if image_body is not None:
            # The image bytes were already read whole for the
            # magic check; storing them avoids a second pass.
            await _r2_call(
                bucket, "put", _project_original_object_key(uid, pid, created.id),
                image_body, httpMetadata={"contentType": media_type},
            )
        else:
            data.seek(0)
            # #6579 step 2: a 1 GiB original must not become one `bytes` object.
            # A bound store that offers a streaming write gets the file itself
            # (moved when it shares the filesystem, bounded blocks otherwise).
            # The Cloudflare binding is bytes-only today, so it keeps the exact
            # contract this route already had — the original is never dropped or
            # half-written either way.
            key = _project_original_object_key(uid, pid, created.id)
            write_stream = getattr(bucket, "put_stream", None)
            if callable(write_stream):
                written = write_stream(key, data, {"contentType": media_type})
                if inspect.isawaitable(written):
                    await written
            else:
                # R2 Python binding receives bytes; avoid a second parse-time
                # copy for PDFs while preserving the existing storage contract.
                await _r2_call(
                    bucket, "put", key, data.read(),
                    httpMetadata={"contentType": media_type},
                )
    except Exception:
        await store.delete_file(uid, pid, created.id)
        raise OriginalStorageUnavailable() from None
    return created


#: #5882 PR-E — the request body bound follows the row's own ceiling instead of
#: the former arbitrary 160,000 bytes. The body carries exactly one row's text in
#: JSON, so it is the D1 per-row byte limit (project_files.PROJECT_FILE_MAX_TEXT_BYTES
#: = 2_097_152) plus a 256 KiB envelope for the id/name/media-type keys. A body
#: past the row limit could never be stored, so refusing it here only turns a D1
#: error into the route's own Korean guidance. Kept as a literal so the platform
#: integration contract can read it without executing this module.
MAX_PROJECT_FILE_BODY_BYTES = 2_359_296


def _unavailable() -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "project_files_unavailable", "message": "프로젝트 파일을 현재 사용할 수 없습니다."}},
        status_code=503,
    )


def _unauthorized() -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "unauthorized", "message": "프로젝트 파일을 사용하려면 로그인이 필요합니다."}},
        status_code=401,
    )


def _not_found() -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "project_file_not_found", "message": "프로젝트 파일을 찾을 수 없습니다."}},
        status_code=404,
    )


_ORIGINAL_MEDIA = frozenset({
    "extracted/pdf", "extracted/docx", "extracted/hwpx",
    "image/png", "image/jpeg", "image/webp",
})


def _trash_conflict(code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=409)


def _original_delete_failed() -> JSONResponse:
    return JSONResponse(
        {"error": {
            "code": "project_file_original_delete_failed",
            "message": "삭제하지 못했습니다. 잠시 뒤 다시 시도해 주세요.",
            "retryable": True,
        }},
        status_code=502,
    )


async def _original_exists(bucket, uid: str, pid: str, file_id: str) -> bool | None:
    """Whether a stored original is present, without reading its body."""
    if bucket is None:
        return None
    key = _project_original_object_key(uid, pid, file_id)
    head = getattr(bucket, "head", None)
    if callable(head):
        try:
            return await _r2_call(bucket, "head", key) is not None
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="project_file_routes", stage="original_exists", exc=exc)
            return None
    list_objects = getattr(bucket, "list", None)
    if callable(list_objects):
        try:
            listing = await _r2_call(bucket, "list", {"prefix": key, "limit": 1})  # tier-limit-keep: 1 exact-key existence probe, not a member limit
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="project_file_routes", stage="original_exists", exc=exc)
            return None
        objects = listing.get("objects") if isinstance(listing, dict) else getattr(listing, "objects", [])
        for item in objects or []:
            item_key = item.get("key") if isinstance(item, dict) else getattr(item, "key", item)
            if item_key == key:
                return True
        return False
    get_object = getattr(bucket, "get", None)
    if callable(get_object):
        try:
            return await _r2_call(bucket, "get", key) is not None
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="project_file_routes", stage="original_exists", exc=exc)
            return None
    return None


async def _trashed_record(store, uid: str, pid: str, fid: str):
    getter = getattr(store, "get_trashed_file", None)
    if callable(getter):
        return await getter(uid, pid, fid)
    record = await store.get_file(uid, pid, fid)
    return record if record is not None and getattr(record, "deleted_at", None) else None


async def _identity(request: Request):
    if not auth_ready(request) or request.app.state.project_file_store is None:
        return None, None, _unavailable()
    uid = current_user_id(request)
    if uid is None:
        return None, None, _unauthorized()
    try:
        pid = validate_project_id(request.path_params.get("project_id"))
    except ValueError:
        pid = None
    if pid is None:
        return None, None, _not_found()
    history: HistoryStore = request.app.state.history_store
    try:
        project = await history.get_project(uid, pid)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="project_file_routes", stage="project_identity", exc=exc)
        return None, None, _unavailable()
    if project is None:
        return None, None, _not_found()
    return uid, pid, None


def _parse_project_file_item(raw: dict[str, Any]) -> tuple[str, str, str, str, str]:
    if not isinstance(raw, dict):
        raise ValueError("프로젝트 문서 요청 형식이 올바르지 않습니다.")
    if set(raw) - {"name", "media_type", "text", "country", "doc_kind"}:
        raise ValueError("Project text documents require name, media_type and text; binary files use raw upload.")
    if not {"name", "media_type", "text"} <= set(raw):
        raise ValueError("Project text documents require name, media_type and text; binary files use raw upload.")
    # #6046 — 국가는 필수가 아니다. 없으면 kr(기존 문서와 같은 규칙).
    country = raw.get("country", "kr")
    if not isinstance(country, str) or country not in COUNTRIES:
        raise ValueError("국가 식별자가 올바르지 않습니다.")
    # #5731 — 종류는 저장하는 화면이 남기는 표시다. 모르는 값은 거절하고,
    # 없는 값은 ''(기타)로 남겨 예전 문서와 섞이지 않게 한다.
    doc_kind = raw.get("doc_kind", "")
    if not isinstance(doc_kind, str) or (doc_kind and doc_kind not in UTIL_DOC_KINDS):
        raise ValueError("문서 종류가 올바르지 않습니다.")
    document = validate_document_fields(raw.get("name"), raw.get("media_type"), raw.get("text"))
    return document.name, document.media_type, document.text, country, doc_kind


def _bad_request(field: str) -> JSONResponse:
    messages = {
        "limit": "요청 페이지 크기가 올바르지 않습니다.",
        "cursor": "요청 이어읽기 값이 올바르지 않습니다.",
    }
    return JSONResponse(
        {"error": {"code": f"invalid_{field}", "message": messages[field]}},
        status_code=400,
    )


def _parse_owner_files_limit(raw: str | None) -> int:
    if raw is None or raw == "":
        return DEFAULT_OWNER_FILES_PAGE
    if not raw.isdecimal():
        raise ValueError("limit")
    value = int(raw)
    if value < 1 or value > MAX_OWNER_FILES_PAGE:
        raise ValueError("limit")
    return value


async def owner_files_collection(request: Request) -> JSONResponse:
    """#4489 — one bounded keyset page over every file the signed-in owner stored.

    Read-only and owner-scoped: the verified session user is the only selector, so no
    caller-supplied account, project list or product scope can widen the result. A cursor
    that cannot be decoded is refused instead of being silently treated as a first page,
    and there is deliberately no per-project fan-out fallback — a partial read must never
    be presented as this account's whole history.
    """
    if not auth_ready(request) or request.app.state.project_file_store is None:
        return _unavailable()
    uid = current_user_id(request)
    if uid is None:
        return _unauthorized()
    store: ProjectFileStore = request.app.state.project_file_store
    list_owner_files = getattr(store, "list_owner_files", None)
    if not callable(list_owner_files):
        return _unavailable()
    params = request.query_params
    try:
        limit = _parse_owner_files_limit(params.get("limit"))
    except ValueError:
        return _bad_request("limit")
    cursor = params.get("cursor")
    after = None
    if cursor not in (None, ""):
        try:
            after = decode_owner_file_cursor(cursor)
        except OwnerFileCursorError:
            return _bad_request("cursor")
    try:
        rows = await list_owner_files(uid, after=after, limit=limit + 1)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="project_file_routes", stage="owner_files_list", exc=exc)
        return _unavailable()
    has_more = len(rows) > limit
    page = rows[:limit]
    return JSONResponse({
        "files": [item.public_dict() for item in page],
        "next_cursor": encode_owner_file_cursor(page[-1]) if has_more and page else None,
        "has_more": has_more,
        "limit": limit,
    })


async def project_files_collection(request: Request) -> JSONResponse:
    uid, pid, error = await _identity(request)
    if error is not None:
        return error
    store: ProjectFileStore = request.app.state.project_file_store

    if request.method == "GET":
        country_filter = request.query_params.get("country")
        if country_filter is not None and country_filter not in COUNTRIES:
            return JSONResponse(
                {"error": {"code": "invalid_country", "message": "국가 식별자가 올바르지 않습니다."}},
                status_code=400,
            )
        trash_value = request.query_params.get("trashed")
        if trash_value not in (None, "", "1", "true"):
            return JSONResponse(
                {"error": {"code": "invalid_trash", "message": "휴지통 조회 값이 올바르지 않습니다."}},
                status_code=400,
            )
        wants_trash = (
            request.url.path.rstrip("/").endswith("/files/trash")
            or trash_value in ("1", "true")
        )
        # #9911: without ``limit``/``cursor`` the whole trash list answers as before;
        # with either, one page and the shared (deleted_at, id) trash cursor.
        raw_limit = request.query_params.get("limit") if wants_trash else None
        page_cursor = (request.query_params.get("cursor") or "").strip() if wants_trash else ""
        trash_limit = MAX_OWNER_FILES_PAGE
        if raw_limit is not None:
            try:
                trash_limit = int(raw_limit)
            except ValueError:
                trash_limit = None
            if trash_limit is None or trash_limit < 1:
                return JSONResponse(
                    {"error": {"code": "invalid_limit", "message": "limit 은 1 이상의 정수여야 합니다."}},
                    status_code=400,
                )
        next_cursor = None
        try:
            if wants_trash and (raw_limit is not None or page_cursor):
                page_fn = getattr(store, "list_trashed_files_page", None)
                if not callable(page_fn):
                    return _unavailable()
                files, next_cursor = await page_fn(uid, pid, limit=trash_limit, cursor=page_cursor or None)
                if country_filter is not None:
                    files = [item for item in files if getattr(item, "country", "kr") == country_filter]
            elif wants_trash:
                list_trashed = getattr(store, "list_trashed_files", None)
                if not callable(list_trashed):
                    return _unavailable()
                files = await list_trashed(uid, pid)
                if country_filter is not None:
                    files = [item for item in files if getattr(item, "country", "kr") == country_filter]
            # 국가 필터를 요구한 경우에만 인자를 넘긴다: 필터 없는 호출은 오늘과 같은 호출 계약이다.
            elif country_filter is None:
                files = await store.list_files(uid, pid)
            else:
                files = await store.list_files(uid, pid, country=country_filter)
        except TrashCursorError:
            return JSONResponse(
                {"error": {"code": "invalid_cursor", "message": "목록을 이어 볼 위치가 올바르지 않습니다."}},
                status_code=400,
            )
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="project_file_routes", stage="project_files_list", exc=exc)
            return _unavailable()
        if wants_trash:
            return JSONResponse({"files": [item.public_dict() for item in files], "next_cursor": next_cursor})
        return JSONResponse({"files": [item.public_dict() for item in files]})

    is_binary_upload = request.headers.get("content-type", "").split(";", 1)[0].strip().lower() == "application/octet-stream"
    if is_binary_upload:
        encoded_name = request.headers.get("x-padiem-filename")
        media_type = request.headers.get("x-padiem-media-type")
        # 2026-11-02: the council app's document uploads name their result kind
        # (speech/sns/meeting/book) so a library list can group them. Empty stays
        # legal — every pre-existing uploader sends no such header.
        doc_kind = (request.headers.get("x-padiem-doc-kind") or "").strip()
        if not encoded_name or len(encoded_name) > 512 or media_type not in BINARY_PROJECT_FILE_MEDIA:
            return JSONResponse({"error": {"code": "invalid_document"}}, status_code=422)
        if doc_kind and doc_kind not in UTIL_DOC_KINDS:
            return JSONResponse({"error": {"code": "invalid_document"}}, status_code=422)
        try:
            name = unquote(encoded_name, encoding="utf-8", errors="strict")
            async with open_bounded_spooled_request(request, max_bytes=MAX_BINARY_DOCUMENT_BYTES) as spool:
                created = await save_binary_project_file(
                    request, uid=uid, pid=pid, name=name, media_type=media_type, data=spool,
                    doc_kind=doc_kind,
                )
                return JSONResponse({"file": created.public_dict()}, status_code=201)
        except RequestBodyTooLarge:
            # #2824: the receive spool refuses before any byte reaches a parser.
            # The owner gets the same plain Korean line as the parser ceiling
            # (binary_documents.guidance_for_reason_code): the bound, and the one
            # action that changes the outcome. No code is shown and no retry is
            # advised — the same file fails the same way every time.
            return JSONResponse({
                "error": {
                    "code": "invalid_document",
                    "message": "파일이 너무 커요 — 1GB보다 작은 크기로 나누어 올려 주세요.",
                }
            }, status_code=413)
        except (ValueError, DocumentNormalizationError, DocumentValidationError, ProjectFileLimitError) as exc:
            if media_type == "application/hwp+zip":
                from .binary_documents import guidance_for_reason_code
                message = guidance_for_reason_code(getattr(exc, "code", ""), media_type)
                message = message or "HWPX 파일을 읽지 못했습니다. 파일을 확인해 주세요."
            else:
                message = str(exc)
            return JSONResponse({"error": {"code": "invalid_document", "message": message}}, status_code=422)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="project_file_routes", stage="project_file_binary_upload", exc=exc)
            return _unavailable()
    try:
        body = await read_bounded_request_body(
            request, max_bytes=MAX_PROJECT_FILE_BODY_BYTES,
        )
    except RequestBodyTooLarge:
        return JSONResponse(
            {
                "error": {
                    "code": "invalid_document",
                    # #5882 PR-E — the platform bound is now stated with the way out
                    # instead of a bare "too large".
                    "message": "본문이 너무 길어요 — 내용을 나눠서 올리거나, 원본 파일을 첨부로 올려 주세요.",
                }
            },
            status_code=413,
        )
    try:
        raw = json.loads(body.decode("utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("프로젝트 문서 요청 형식이 올바르지 않습니다.")
        name, media_type, text, country, doc_kind = _parse_project_file_item(raw)
        # #5731 — 같은 이름이 이미 그 종류로 있으면 조용히 하나 더 쌓지 않는다.
        # 화면은 이 409를 받아 [덮어쓸까요 / 새 이름으로 저장]을 묻는다.
        if doc_kind:
            same = await store.find_current_by_name(uid, pid, name, doc_kind)
            if same is not None:
                return JSONResponse(
                    {"error": {
                        "code": "name_conflict",
                        "message": "같은 이름의 글이 이미 있습니다.",
                        "existing": {"id": same.id, "name": same.name},
                    }},
                    status_code=409,
                )
        # 기본값(kr/종류 없음)은 인자를 생략한다: 기존 저장소 대역·스키마와 호출 계약이
        # 오늘과 같아지고, 국가·종류를 쓰는 저장만 새 컬럼을 요구한다.
        extra: dict[str, Any] = {}
        if country != "kr":
            extra["country"] = country
        if doc_kind:
            extra["doc_kind"] = doc_kind
        created = await store.create_file(uid, pid, name, media_type, text, **extra)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, DocumentValidationError) as exc:
        return JSONResponse({"error": {"code": "invalid_document", "message": str(exc) or "문서 형식이 올바르지 않습니다."}}, status_code=422)
    except ProjectFileLimitError as exc:
        return JSONResponse({"error": {"code": "project_file_limit", "message": str(exc)}}, status_code=422)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="project_file_routes", stage="project_file_create", exc=exc)
        return _unavailable()
    return JSONResponse({"file": created.public_dict()}, status_code=201)


async def project_file_original(request: Request) -> Response:
    """Owner/project-scoped binary retrieval by opaque file ID, never by R2 key."""
    uid, pid, error = await _identity(request)
    if error is not None:
        return error
    try:
        fid = validate_file_id(request.path_params.get("file_id"))
    except ValueError:
        return _not_found()
    store: ProjectFileStore = request.app.state.project_file_store
    try:
        record = await store.get_file(uid, pid, fid)
        if record is None or (
            record.media_type not in {"extracted/pdf", "extracted/docx", "extracted/hwpx"}
            and record.media_type not in IMAGE_PROJECT_FILE_MEDIA
        ):
            return _not_found()
        workspace_store = getattr(request.app.state, "workspace_document_store", None)
        bucket = getattr(workspace_store, "r2_bucket", None)
        if bucket is None:
            return _unavailable()
        obj = await _r2_call(bucket, "get", _project_original_object_key(uid, pid, fid))
        if obj is None:
            return _not_found()
        if record.media_type in IMAGE_PROJECT_FILE_MEDIA:
            # #5728 — stored originals return with their exact stored type.
            media = record.media_type
        else:
            media = {"extracted/pdf": "application/pdf", "extracted/docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "extracted/hwpx": "application/hwp+zip"}[record.media_type]
        body = getattr(obj, "body", None)

        async def original_chunks():
            # Prefer R2's native streaming body, never concatenate to one payload.
            if body is not None and hasattr(body, "__aiter__"):
                async for chunk in body:
                    yield bytes(chunk)
            elif body is not None and hasattr(body, "getReader"):
                reader = body.getReader()
                try:
                    while True:
                        item = reader.read()
                        if inspect.isawaitable(item):
                            item = await item
                        if item.get("done"):
                            break
                        yield bytes(item["value"])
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

        return StreamingResponse(original_chunks(), media_type=media, headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        })
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="project_file_routes", stage="project_file_original", exc=exc)
        return _unavailable()


async def project_file_restore(request: Request) -> JSONResponse:
    uid, pid, error = await _identity(request)
    if error is not None:
        return error
    try:
        fid = validate_file_id(request.path_params.get("file_id"))
    except ValueError:
        fid = None
    if fid is None:
        return _not_found()
    store = request.app.state.project_file_store
    try:
        record = await _trashed_record(store, uid, pid, fid)
        if record is None:
            return _not_found()
        if getattr(record, "purging_at", None) and not await release_stale_marker(
                record.purging_at, getattr(store, "unmark_file_purging", None), uid, pid, fid,
                purging_at=record.purging_at,
                event="project_file_routes", stage="project_file_restore_release_stale_marker"):
            return _trash_conflict(
                "project_file_purge_in_progress", "삭제 중인 파일은 되살릴 수 없습니다.")
        if project_file_trash_expired(record.deleted_at):
            return _trash_conflict(
                "project_file_trash_expired", "휴지통 보관 기간이 지난 파일은 되살릴 수 없습니다.")
        if record.media_type in _ORIGINAL_MEDIA:
            workspace_store = getattr(request.app.state, "workspace_document_store", None)
            bucket = getattr(workspace_store, "r2_bucket", None)
            exists = await _original_exists(bucket, uid, pid, fid)
            if exists is None:
                return _unavailable()
            if not exists:
                return _trash_conflict(
                    "project_file_upload_incomplete",
                    "업로드가 끝나지 않은 파일은 되살릴 수 없습니다.")
        restore = getattr(store, "restore_file", None)
        if not callable(restore):
            return _unavailable()
        if not await restore(uid, pid, fid):
            return _not_found()
        restored = await store.get_file(uid, pid, fid)
        if restored is None:
            return _not_found()
        return JSONResponse({"file": restored.public_dict()})
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="project_file_routes", stage="project_file_restore", exc=exc)
        return _unavailable()


async def project_file_permanent_delete(request: Request) -> Response:
    uid, pid, error = await _identity(request)
    if error is not None:
        return error
    try:
        fid = validate_file_id(request.path_params.get("file_id"))
    except ValueError:
        fid = None
    if fid is None:
        return _not_found()
    store = request.app.state.project_file_store
    try:
        record = await _trashed_record(store, uid, pid, fid)
        if record is None:
            return _not_found()
        if getattr(record, "purging_at", None):
            # A claim older than the retention purge's reclaim window is a leftover:
            # release it so the claim below can be taken. A fresh one stays and the
            # claim below refuses as before.
            await release_stale_marker(
                record.purging_at, getattr(store, "unmark_file_purging", None), uid, pid, fid,
                purging_at=record.purging_at,
                event="project_file_routes", stage="project_file_permanent_delete_release_stale_marker")
        # Claim the row first, then the original goes: a restore racing the
        # delete is refused while the claim stands, and a failed original
        # delete releases the claim so the row stays restorable. Only a
        # deleted original lets the row follow.
        if record.media_type in _ORIGINAL_MEDIA:
            workspace_store = getattr(request.app.state, "workspace_document_store", None)
            bucket = getattr(workspace_store, "r2_bucket", None)
            if bucket is not None:
                mark = getattr(store, "mark_file_purging", None)
                marked = False
                marked_at = None
                if callable(mark):
                    if not await mark(uid, pid, fid):
                        return _trash_conflict(
                            "project_file_purge_in_progress", "이미 삭제 중인 파일입니다.")
                    marked = True
                    refreshed = await _trashed_record(store, uid, pid, fid)
                    if refreshed is not None:
                        marked_at = getattr(refreshed, "purging_at", None)
                exists = await _original_exists(bucket, uid, pid, fid)
                if exists is not False:
                    try:
                        await _r2_call(bucket, "delete", _project_original_object_key(uid, pid, fid))
                    except Exception as exc:
                        if not original_object_missing(exc):
                            if marked:
                                await unmark_after_failure(
                                    getattr(store, "unmark_file_purging", None), uid, pid, fid,
                                    purging_at=marked_at,
                                    event="project_file_routes",
                                    stage="project_file_permanent_delete_unmark_after_original_failed")
                            return _original_delete_failed()
        purge = getattr(store, "purge_file", None)
        deleted = await purge(uid, pid, fid) if callable(purge) else await store.delete_file(uid, pid, fid)
        if not deleted:
            return _not_found()
        return Response(status_code=204)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="project_file_routes", stage="project_file_permanent_delete", exc=exc)
        return _unavailable()


async def project_file_detail(request: Request):
    uid, pid, error = await _identity(request)
    if error is not None:
        return error
    try:
        fid = validate_file_id(request.path_params.get("file_id"))
    except ValueError:
        fid = None
    if fid is None:
        return _not_found()
    store: ProjectFileStore = request.app.state.project_file_store

    if request.method == "GET":
        try:
            record = await store.get_file(uid, pid, fid)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="project_file_routes", stage="project_file_detail_read", exc=exc)
            return _unavailable()
        if record is None:
            return _not_found()
        # The detail route is already authenticated and scoped to the current
        # owner and project. Keep collection/public projections content-free,
        # while allowing the owner to reopen the stored text document.
        return JSONResponse({"file": {**record.public_dict(), "content": record.content_text}})

    if request.method == "PUT":
        # #5731 — 덮어쓰기는 새 본문으로 기존 행을 갱신하고, 밀려난 본문을
        # 같은 프로젝트 파일(`<이름> (이전 N)`)로 남긴다. 종류는 보낼 수 있으면
        # 쓰고, 없으면 기존 행의 종류를 그대로 지킨다.
        try:
            body = await read_bounded_request_body(
                request, max_bytes=MAX_PROJECT_FILE_BODY_BYTES,
            )
            raw = json.loads(body.decode("utf-8"))
            if not isinstance(raw, dict) or not isinstance(raw.get("text"), str):
                raise ValueError("본문 형식이 올바르지 않습니다.")
            doc_kind = raw.get("doc_kind", "")
            if not isinstance(doc_kind, str) or (doc_kind and doc_kind not in UTIL_DOC_KINDS):
                raise ValueError("문서 종류가 올바르지 않습니다.")
            record = await store.get_file(uid, pid, fid)
            if record is None:
                return _not_found()
            if record.media_type != "text/plain":
                return JSONResponse(
                    {"error": {"code": "invalid_document",
                     "message": "글 문서만 덮어쓸 수 있습니다."}},
                    status_code=422,
                )
            replaced = await store.replace_text(
                uid, pid, fid, raw["text"], doc_kind=doc_kind or record.doc_kind,
            )
        except RequestBodyTooLarge:
            return JSONResponse(
                {"error": {"code": "invalid_document",
                 "message": "본문이 너무 길어요 — 내용을 나눠서 올리거나, 원본 파일을 첨부로 올려 주세요."}},
                status_code=413,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, DocumentValidationError) as exc:
            return JSONResponse(
                {"error": {"code": "invalid_document", "message": str(exc) or "본문 형식이 올바르지 않습니다."}},
                status_code=422,
            )
        except ProjectFileLimitError as exc:
            return JSONResponse({"error": {"code": "project_file_limit", "message": str(exc)}}, status_code=422)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="project_file_routes", stage="project_file_detail_update", exc=exc)
            return _unavailable()
        if replaced is None:
            return _not_found()
        updated, version = replaced
        return JSONResponse({
            "file": updated.public_dict(),
            "previous": version.public_dict() if version is not None else None,
        })

    try:
        # The user-facing delete is only the trash mark: the stored original
        # stays for a possible restore. Stores without trash support keep the
        # previous permanent-delete behavior.
        record = await store.get_file(uid, pid, fid)
        if record is None:
            return _not_found()
        trash = getattr(store, "trash_file", None)
        if callable(trash):
            deleted = await trash(uid, pid, fid)
        else:
            if record.media_type in _ORIGINAL_MEDIA:
                workspace_store = getattr(request.app.state, "workspace_document_store", None)
                bucket = getattr(workspace_store, "r2_bucket", None)
                if bucket is not None:
                    await _r2_call(bucket, "delete", _project_original_object_key(uid, pid, fid))
            deleted = await store.delete_file(uid, pid, fid)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="project_file_routes", stage="project_file_delete", exc=exc)
        return _unavailable()
    if not deleted:
        return _not_found()
    return Response(status_code=204)
