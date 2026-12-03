"""Chat -> Engine private client for Project Drive case-folder selection (#3190).

The browser never chooses an Engine origin or RPC method: this client calls the
fixed private Service Binding RPCs on the existing ``PADIEM_AI_ENGINE`` seam and
validates every response against an operation-specific closed schema. Malformed
Engine responses (extra/missing keys, wrong types, unknown status) become a
bounded 502; raw Engine error text never reaches a product response.

Binding activation is deliberately deferred: the composition root injects this
client only when the Service Binding exists, otherwise the routes fail closed
with 503.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any

from padiem_ai_core.tier_limits import MEMBER_LIMITS
from padiem_ai_engine_client import ENGINE_INTERNAL_ORIGIN

from .service_binding_response import read_bounded_service_binding_body
from .worker_config import P01_ENGINE_SERVICE_BINDING_NAME

DRIVE_CASE_FOLDER_ENGINE_SEAM_VERSION = "chat-drive-case-folder-engine.v1"

# The existing Chat -> Engine Service Binding is reused; this seam declares no
# second Engine binding name of its own.
PADIEM_AI_ENGINE_BINDING_NAME = P01_ENGINE_SERVICE_BINDING_NAME

STATUS_OPERATION = "drive_case_folder_status"
FOLDERS_OPERATION = "drive_case_folder_folders"
SELECT_OPERATION = "drive_case_folder_select"
CLEAR_OPERATION = "drive_case_folder_clear"
GENERAL_SEARCH_OPERATION = "drive_general_search"
GENERAL_READ_OPERATION = "drive_general_read"
PDF_CANDIDATES_OPERATION = "b67_case_pdf_candidates"
PDF_READ_OPERATION = "b67_case_pdf_read"
PDF_REVIEW_OPERATION = "b67_case_pdf_review_extraction"

DRIVE_CASE_FOLDER_OPERATIONS = (
    STATUS_OPERATION,
    FOLDERS_OPERATION,
    SELECT_OPERATION,
    CLEAR_OPERATION,
)
DRIVE_CASE_PDF_OPERATIONS = (
    PDF_CANDIDATES_OPERATION,
    PDF_READ_OPERATION,
    PDF_REVIEW_OPERATION,
)

MAX_FOLDER_QUERY_CHARS = 200
MAX_CANDIDATE_FOLDERS = 25
MAX_CANDIDATE_NAME_CHARS = 160
MAX_PDF_QUERY_CHARS = 200


def review_page_count_allowed(page_count: int, max_pages: int | None) -> bool:
    """#9098: the page scope is the caller's grade row; None is the admin row."""

    return page_count >= 1 and (max_pages is None or page_count <= max_pages)
MAX_PDF_FILE_ID_CHARS = 200
MAX_PDF_NAME_CHARS = 512
MAX_PDF_CANDIDATES = 25
#: #5882 PR-E — the PDF read bound is derived from the Worker's memory, not from
#: a round number. Answering a Drive PDF read holds the bytes three times over at
#: peak: the engine's base64 (4/3 of the payload), the decoded bytes, and the
#: framed response. Peak is therefore ~2.33x the PDF size, and 16 MiB of PDF is
#: ~37 MiB peak — comfortably inside the Workers memory limit (128 MB) with room
#: for the rest of the request. The former 4,000,000 bytes was arbitrary and
#: refused ordinary scanned PDFs; Drive's own download contract sets no such
#: ceiling, so the only real bound here is our memory.
MAX_PDF_BYTES = 16 * 1024 * 1024
MAX_PDF_BASE64_CHARS = ((MAX_PDF_BYTES + 2) // 3) * 4

# #4379: the Engine -> Chat hop ships one length-prefixed frame instead of a
# whole-file Base64 string. The route is internal-only and names the existing
# canonical Drive reader app, so no new caller, grant or app authority exists.
PDF_BINARY_READ_PATH = "/internal/v1/projects/drive-case-pdf/read"
PDF_BINARY_READ_APP_ID = "b54-padiem-claw-drive"
PDF_BINARY_CONTRACT_VERSION = "engine-b67-case-pdf-binary.v1"
MAX_BINARY_PDF_FRAME_HEADER_BYTES = 65_536
# The PDF ceiling is unchanged. The frame only adds its own length prefix and
# bounded metadata header around the same payload bound.
MAX_BINARY_PDF_FRAME_BYTES = MAX_PDF_BYTES + 4 + MAX_BINARY_PDF_FRAME_HEADER_BYTES
_MIN_BINARY_PDF_FRAME_BYTES = 6
_BINARY_PDF_CONTENT_TYPE = "application/octet-stream"
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_BINARY_HEADER_KEYS = frozenset(
    {
        "file",
        "byte_size",
        "sha256",
        "version_evidence",
        "authorization",
        "contract_version",
    }
)

_STATUS_KEYS = frozenset({"ok", "status", "contract_version"})
_STATUS_FIELDS = frozenset({"configured", "space_kind", "scope_token", "updated_at"})
_FOLDERS_KEYS = frozenset({"ok", "folders", "more", "exhaustive", "contract_version"})
_FOLDER_FIELDS = frozenset({"folder_id", "name", "space_kind", "modified_time"})
_SELECT_KEYS = frozenset({"ok", "outcome", "status", "contract_version"})
_SELECT_STATUS_FIELDS = frozenset({"configured", "space_kind", "updated_at"})
_CLEAR_KEYS = frozenset({"ok", "cleared"})
_PDF_CANDIDATES_KEYS = frozenset({"ok", "files", "more", "direct_child_only", "contract_version"})
_PDF_READ_KEYS = frozenset({"ok", "file", "content_base64", "byte_size", "version_evidence", "authorization", "contract_version"})
_PDF_FILE_FIELDS = frozenset({"file_id", "name", "mime_type", "size_bytes", "modified_time", "space_kind", "intake_state"})
_PDF_VERSION_FIELDS = frozenset({"version", "modified_time", "md5_checksum", "sha256_checksum", "head_revision_id"})
_PDF_AUTHORIZATION_FIELDS = frozenset({"direct_parent_proof", "source_type"})
_PDF_REVIEW_KEYS = frozenset(
    {
        "ok",
        "contract_version",
        "source_freshness",
        "page_count",
        "indexed_page_count",
        "blank_page_count",
        "segments",
        "retrieved_items",
    }
)
_PDF_REVIEW_SEGMENT_FIELDS = frozenset({"order", "char_count", "locator"})
_PDF_REVIEW_ITEM_FIELDS = frozenset(
    {"id", "namespace", "source_type", "provider", "content_chars", "document_locator"}
)
_PDF_LOCATOR_FIELDS = frozenset({"kind", "value", "precision"})

_SPACE_KINDS = frozenset({"my_drive", "shared_drive"})
_OUTCOMES = frozenset({"created", "idempotent", "replaced"})
_SELECT_OUTCOMES = _OUTCOMES
_PDF_INTAKE_STATES = frozenset({"size_unverified", "execution_fallback_required", "browser_pdf_ready"})

# Engine error code -> bounded Chat failure.
_ERROR_TAXONOMY: dict[str, tuple[int, str]] = {
    "drive_not_connected": (409, "Google Drive is not connected for this workspace."),
    "drive_provider_unavailable": (502, "Google Drive read is unavailable."),
    "invalid_file_id": (400, "Google Drive file selection is invalid."),
    "invalid_request": (400, "Invalid Drive request."),
    "drive_case_folder_unavailable": (503, "Drive case folder authority is unavailable."),
    "binding_authority_unavailable": (503, "Selected-folder authority is unavailable."),
    "drive_authority_unavailable": (503, "Drive authority is unavailable."),
    "drive_port_unavailable": (503, "Drive read authority is unavailable."),
    "drive_workspace_mismatch": (403, "Drive authority rejected the workspace."),
    "drive_connector_mismatch": (403, "Drive authority rejected the connector."),
    "noncanonical_drive_grant": (403, "Drive authority rejected the grant."),
    "no_binding": (404, "No selected Drive case folder is configured."),
    "binding_store_unavailable": (503, "Selected-folder storage is unavailable."),
    "folder_not_selectable": (422, "The selected Drive resource cannot be used."),
    "non_folder_selection": (422, "The selected Drive resource is not a folder."),
    "shortcut_selection": (422, "A Drive shortcut cannot be selected."),
    "folder_lookup_failed": (422, "Drive folder could not be verified."),
    "drive_binding_drift": (409, "The selected folder belongs to a different Drive connection."),
    "drive_case_pdf_unavailable": (503, "Drive case PDF acquisition is unavailable."),
    "drive_provider_unavailable": (502, "Drive provider read is unavailable."),
    "drive_provider_contract_failed": (502, "Drive provider metadata is invalid."),
    "drive_parent_contract_failed": (502, "Drive parent verification failed."),
    "drive_case_folder_scope_denied": (403, "Drive resource is outside the selected case folder."),
    "invalid_query": (400, "PDF search query is invalid."),
    "invalid_file_id": (400, "PDF selection is invalid."),
    "not_pdf": (415, "Selected Drive resource is not an eligible PDF."),
    "pdf_size_unverifiable": (422, "Selected PDF size could not be verified."),
    "execution_fallback_required": (413, "Selected PDF requires bounded execution fallback."),
    "pdf_integrity_mismatch": (502, "Selected PDF bytes failed integrity verification."),
    "pdf_signature_mismatch": (415, "Selected Drive content is not a PDF payload."),
    "browser_pdf_extraction_invalid": (422, "Browser PDF extraction is invalid."),
    "browser_pdf_contract_version_mismatch": (422, "Browser PDF extraction contract version is not accepted."),
    "browser_pdf_parser_version_mismatch": (422, "Browser PDF parser version is not accepted."),
    "browser_pdf_source_hash_invalid": (422, "Browser PDF source fingerprint is invalid."),
    "browser_pdf_page_count_invalid": (422, "Browser PDF page count is invalid."),
    "browser_pdf_page_bound_exceeds_core": (413, "PDF exceeds the current canonical page bound."),
    "browser_pdf_page_provenance_invalid": (422, "Browser PDF page provenance is invalid."),
    "browser_pdf_page_invalid": (422, "Browser PDF page extraction is invalid."),
    "browser_pdf_page_text_exceeds_core": (413, "PDF page text exceeds the current canonical bound."),
    "browser_pdf_total_text_limit": (413, "Browser PDF extraction exceeds the text bound."),
    "browser_pdf_total_text_invalid": (422, "Browser PDF text accounting is invalid."),
    "browser_pdf_ocr_pages_invalid": (422, "Browser PDF OCR page projection is invalid."),
    "browser_pdf_native_text_state_invalid": (422, "Browser PDF native-text state is invalid."),
    "browser_pdf_no_native_text": (422, "PDF has no usable native text."),
    "browser_pdf_empty_text": (422, "PDF has no canonical native-text segments."),
    "browser_pdf_source_not_pdf": (415, "Current Drive source is not an eligible PDF."),
    "browser_pdf_source_invalid": (415, "Current Drive PDF bytes are invalid."),
    "browser_pdf_source_size_changed": (409, "Drive PDF size changed; parse it again."),
    "browser_pdf_source_changed": (409, "Drive PDF changed; parse it again."),
    "unverifiable_drive_index": (422, "Drive source freshness cannot be verified."),
    "stale_drive_index": (409, "Drive source changed; refresh the extraction."),
}
_DEFAULT_ERROR = (502, "Drive case folder operation failed.")


class DriveCaseFolderEngineError(ValueError):
    """Bounded Chat-side failure for the private Engine seam."""

    def __init__(self, code: str, safe_message: str, *, status_code: int = 502) -> None:
        super().__init__(safe_message)
        self.code = code
        self.safe_message = safe_message
        self.status_code = status_code


def _bounded_text(value: object, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > limit:
        return None
    return cleaned


def _optional_text(value: object, limit: int) -> str | None:
    if value is None:
        return None
    return _bounded_text(value, limit)


def _binary_transport(
    binding: object,
    *,
    caller_id: object,
    credential: object,
    request_factory: object,
) -> tuple[object, str, str, object] | None:
    """Return the trusted byte transport, or None to stay on the legacy RPC.

    Every part is required together. The caller id and credential arrive from
    ``p01_engine_config_from_worker_bindings``, which is the canonical P01
    shape authority, so this seam only proves the values are present and the
    transport is callable -- it never re-implements identity validation.
    """

    if caller_id is None or credential is None or request_factory is None:
        return None
    if not callable(request_factory) or not callable(getattr(binding, "fetch", None)):
        return None
    if not isinstance(caller_id, str) or not caller_id:
        return None
    if not isinstance(credential, str) or not credential:
        return None
    return (binding, caller_id, credential, request_factory)


def _decode_binary_pdf_frame(raw: bytes) -> tuple[dict[str, Any], bytes]:
    """Split one length-prefixed metadata header from the exact PDF bytes."""

    if len(raw) < _MIN_BINARY_PDF_FRAME_BYTES:
        raise DriveCaseFolderEngineError(
            "drive_case_pdf_response_invalid",
            "Drive case PDF service returned an invalid response.",
            status_code=502,
        )
    header_size = int.from_bytes(raw[:4], "big")
    if not 0 < header_size <= MAX_BINARY_PDF_FRAME_HEADER_BYTES:
        raise DriveCaseFolderEngineError(
            "drive_case_pdf_response_invalid",
            "Drive case PDF service returned an invalid response.",
            status_code=502,
        )
    if len(raw) <= 4 + header_size:
        raise DriveCaseFolderEngineError(
            "drive_case_pdf_response_invalid",
            "Drive case PDF service returned an invalid response.",
            status_code=502,
        )
    try:
        header = json.loads(raw[4 : 4 + header_size].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise DriveCaseFolderEngineError(
            "drive_case_pdf_response_invalid",
            "Drive case PDF service returned an invalid response.",
            status_code=502,
        ) from None
    if not isinstance(header, dict) or set(header) != _BINARY_HEADER_KEYS:
        raise DriveCaseFolderEngineError(
            "drive_case_pdf_response_invalid",
            "Drive case PDF service returned an invalid response.",
            status_code=502,
        )
    return header, raw[4 + header_size :]


def _is_route_not_found(raw: bytes) -> bool:
    """True only for the Engine's deny-by-default internal route answer."""

    try:
        document = json.loads(bytes(raw).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(document, Mapping) or document.get("ok") is not False:
        return False
    error = document.get("error")
    return isinstance(error, Mapping) and error.get("code") == "not_found"


class CloudflareDriveCaseFolderEngineClient:
    """Private Service Binding client; one closed validation per operation."""

    def __init__(
        self,
        binding: object | None = None,
        *,
        caller_id: object | None = None,
        credential: object | None = None,
        request_factory: object | None = None,
    ) -> None:
        if binding is None or any(
            not callable(getattr(binding, operation, None))
            for operation in DRIVE_CASE_FOLDER_OPERATIONS
        ):
            raise ValueError("engine binding must expose every drive case-folder RPC")
        self._binding = binding
        # #4379: the byte route is opt-in on the same binding and the same
        # existing P01 caller. Without a complete trusted transport the client
        # stays on the RPC it has always used, so an un-configured isolate
        # never half-converts and no second Engine authority appears.
        self._binary_transport = _binary_transport(
            binding,
            caller_id=caller_id,
            credential=credential,
            request_factory=request_factory,
        )

    def __repr__(self) -> str:
        return "CloudflareDriveCaseFolderEngineClient(configured)"

    # --- operations -------------------------------------------------------

    async def status(self, *, workspace_ref: str, project_id: str) -> dict[str, Any]:
        payload = {"workspace_ref": workspace_ref, "project_id": project_id}
        result = await self._call(STATUS_OPERATION, payload)
        self._require_exact_keys(result, _STATUS_KEYS, STATUS_OPERATION)
        return self._status_body(result, _STATUS_FIELDS)

    async def folders(
        self, *, workspace_ref: str, project_id: str, query: object = None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"workspace_ref": workspace_ref, "project_id": project_id}
        if query is not None:
            bounded = _bounded_text(query, MAX_FOLDER_QUERY_CHARS)
            if bounded is None:
                raise DriveCaseFolderEngineError(
                    "invalid_query", "Folder search query is invalid.", status_code=400
                )
            payload["query"] = bounded
        result = await self._call(FOLDERS_OPERATION, payload)
        self._require_exact_keys(result, _FOLDERS_KEYS, FOLDERS_OPERATION)
        raw_folders = result.get("folders")
        if not isinstance(raw_folders, list) or len(raw_folders) > MAX_CANDIDATE_FOLDERS:
            raise self._malformed(FOLDERS_OPERATION)
        folders: list[dict[str, Any]] = []
        for item in raw_folders:
            if not isinstance(item, Mapping) or set(item) != _FOLDER_FIELDS:
                raise self._malformed(FOLDERS_OPERATION)
            folder_id = _bounded_text(item.get("folder_id"), MAX_CANDIDATE_NAME_CHARS)
            name = _bounded_text(item.get("name"), MAX_CANDIDATE_NAME_CHARS)
            space_kind = item.get("space_kind")
            if folder_id is None or name is None or space_kind not in _SPACE_KINDS:
                raise self._malformed(FOLDERS_OPERATION)
            folders.append(
                {
                    "folder_id": folder_id,
                    "name": name,
                    "space_kind": space_kind,
                    "modified_time": _optional_text(item.get("modified_time"), 64),
                }
            )
        if not isinstance(result.get("more"), bool) or not isinstance(result.get("exhaustive"), bool):
            raise self._malformed(FOLDERS_OPERATION)
        return {"folders": folders, "more": result["more"], "exhaustive": result["exhaustive"]}

    async def general_search(self, *, workspace_ref: str, query: str) -> dict[str, Any]:
        if _bounded_text(workspace_ref, 200) is None or _bounded_text(query, 200) is None:
            raise DriveCaseFolderEngineError("invalid_query", "Drive query is invalid.", status_code=400)
        result = await self._call(GENERAL_SEARCH_OPERATION, {"workspace_ref": workspace_ref, "query": query})
        self._require_exact_keys(result, frozenset({"ok", "files", "more", "contract_version"}), GENERAL_SEARCH_OPERATION)
        raw = result.get("files")
        if not isinstance(raw, list) or len(raw) > 8 or not isinstance(result.get("more"), bool):
            raise self._malformed(GENERAL_SEARCH_OPERATION)
        projected = []
        for row in raw:
            if not isinstance(row, Mapping) or set(row) != {"file_id", "name", "mime_type", "url"}:
                raise self._malformed(GENERAL_SEARCH_OPERATION)
            if any(_bounded_text(row.get(k), limit) is None for k,limit in
                   (("file_id",200), ("name",512), ("mime_type",255))):
                raise self._malformed(GENERAL_SEARCH_OPERATION)
            url = row["url"]
            if url is not None and (not isinstance(url,str) or not url.startswith("https://") or len(url)>2048):
                raise self._malformed(GENERAL_SEARCH_OPERATION)
            projected.append(dict(row))
        return {"files": projected, "more": result["more"]}

    async def general_read(self, *, workspace_ref: str, file_id: str) -> dict[str, Any]:
        if _bounded_text(workspace_ref, 200) is None or _bounded_text(file_id, 200) is None:
            raise DriveCaseFolderEngineError("invalid_file_id", "Invalid Drive file.", status_code=400)
        result = await self._call(GENERAL_READ_OPERATION, {"workspace_ref": workspace_ref, "file_id": file_id})
        self._require_exact_keys(result, frozenset({"ok", "file_id", "name", "content", "truncated", "contract_version"}), GENERAL_READ_OPERATION)
        if (result.get("file_id") != file_id
            or _bounded_text(result.get("name"), 512) is None
            or not isinstance(result.get("content"), str)
            or len(result["content"]) > 12000
            or not isinstance(result.get("truncated"), bool)):
            raise self._malformed(GENERAL_READ_OPERATION)
        return {"name": result["name"], "content": result["content"], "truncated": result["truncated"]}

    async def select(self, *, workspace_ref: str, project_id: str, folder_id: object) -> dict[str, Any]:
        bounded = _bounded_text(folder_id, MAX_CANDIDATE_NAME_CHARS)
        if bounded is None:
            raise DriveCaseFolderEngineError(
                "invalid_folder_id", "Folder selection is invalid.", status_code=400
            )
        result = await self._call(
            SELECT_OPERATION,
            {"workspace_ref": workspace_ref, "project_id": project_id, "folder_id": bounded},
        )
        self._require_exact_keys(result, _SELECT_KEYS, SELECT_OPERATION)
        if result.get("outcome") not in _SELECT_OUTCOMES:
            raise self._malformed(SELECT_OPERATION)
        return self._status_body(result, _SELECT_STATUS_FIELDS)

    async def clear(self, *, workspace_ref: str, project_id: str) -> dict[str, Any]:
        result = await self._call(
            CLEAR_OPERATION, {"workspace_ref": workspace_ref, "project_id": project_id}
        )
        self._require_exact_keys(result, _CLEAR_KEYS, CLEAR_OPERATION)
        if not isinstance(result.get("cleared"), bool):
            raise self._malformed(CLEAR_OPERATION)
        return {"cleared": result["cleared"]}

    async def pdf_candidates(
        self, *, workspace_ref: str, project_id: str, query: object = None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"workspace_ref": workspace_ref, "project_id": project_id}
        if query is not None:
            bounded = _bounded_text(query, MAX_PDF_QUERY_CHARS)
            if bounded is None:
                raise DriveCaseFolderEngineError(
                    "invalid_query", "PDF search query is invalid.", status_code=400
                )
            payload["query"] = bounded
        result = await self._call(PDF_CANDIDATES_OPERATION, payload)
        self._require_exact_keys(result, _PDF_CANDIDATES_KEYS, PDF_CANDIDATES_OPERATION)
        raw_files = result.get("files")
        if not isinstance(raw_files, list) or len(raw_files) > MAX_PDF_CANDIDATES:
            raise self._malformed(PDF_CANDIDATES_OPERATION)
        files = [self._pdf_file_body(item, PDF_CANDIDATES_OPERATION) for item in raw_files]
        if not isinstance(result.get("more"), bool) or result.get("direct_child_only") is not True:
            raise self._malformed(PDF_CANDIDATES_OPERATION)
        if _bounded_text(result.get("contract_version"), 128) is None:
            raise self._malformed(PDF_CANDIDATES_OPERATION)
        return {"files": files, "more": result["more"], "direct_child_only": True}

    async def read_pdf_bytes(
        self, *, workspace_ref: str, project_id: str, file_id: object
    ) -> tuple[dict[str, Any], bytes]:
        """One authorized case PDF as raw bytes plus its file projection.

        #4379 hop-2: the browser reads these bytes directly, so this seam no
        longer re-encodes a whole PDF into a JSON string on the way out. The
        revision and ancestry evidence is still validated -- it is trust input,
        not browser payload, so it is checked and then dropped.
        """

        bounded_file_id = _bounded_text(file_id, MAX_PDF_FILE_ID_CHARS)
        if bounded_file_id is None:
            raise DriveCaseFolderEngineError(
                "invalid_file_id", "PDF selection is invalid.", status_code=400
            )
        frame = await self._pdf_read_frame(
            workspace_ref=workspace_ref, project_id=project_id, file_id=bounded_file_id
        )
        if frame is None:
            return await self._read_pdf_bytes_over_rpc(
                workspace_ref=workspace_ref, project_id=project_id, file_id=bounded_file_id
            )
        header, payload = frame

        file_body = self._pdf_file_body(header.get("file"), PDF_READ_OPERATION)
        if file_body["intake_state"] != "browser_pdf_ready":
            raise self._malformed(PDF_READ_OPERATION)

        byte_size = header.get("byte_size")
        if (
            isinstance(byte_size, bool)
            or not isinstance(byte_size, int)
            or byte_size < 1
            or byte_size > MAX_PDF_BYTES
            or len(payload) != byte_size
            or not payload.startswith(b"%PDF-")
        ):
            raise self._malformed(PDF_READ_OPERATION)

        digest = header.get("sha256")
        if (
            not isinstance(digest, str)
            or _SHA256_HEX.fullmatch(digest) is None
            or hashlib.sha256(payload).hexdigest() != digest
        ):
            raise self._malformed(PDF_READ_OPERATION)

        if _bounded_text(header.get("contract_version"), 128) != PDF_BINARY_CONTRACT_VERSION:
            raise self._malformed(PDF_READ_OPERATION)

        self._pdf_version_body(header.get("version_evidence"))
        self._pdf_authorization_body(header.get("authorization"))
        return file_body, payload

    async def _pdf_read_frame(
        self, *, workspace_ref: str, project_id: str, file_id: str
    ) -> tuple[dict[str, Any], bytes] | None:
        """Read one internal byte frame, or None when the Engine route is absent.

        None is returned only for the Engine's deny-by-default ``not_found``,
        which is what an un-deployed Engine answers. Every other outcome --
        transport fault, wrong content type, malformed frame, a bounded Engine
        refusal -- is reported, so a real failure is never hidden by silently
        retrying the slower path.
        """

        transport = self._binary_transport
        if transport is None:
            return None
        binding, caller_id, credential, request_factory = transport
        encoded = json.dumps(
            {
                "app_id": PDF_BINARY_READ_APP_ID,
                "workspace_ref": workspace_ref,
                "project_id": project_id,
                "file_id": file_id,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        request = request_factory(
            f"{ENGINE_INTERNAL_ORIGIN}{PDF_BINARY_READ_PATH}",
            method="POST",
            headers={
                "content-type": "application/json",
                "accept": _BINARY_PDF_CONTENT_TYPE,
                "x-padiem-engine-caller": caller_id,
                "x-padiem-engine-credential": credential,
            },
            body=encoded,
        )
        try:
            response = await binding.fetch(request.js_object)
            raw = await read_bounded_service_binding_body(
                response,
                max_bytes=MAX_BINARY_PDF_FRAME_BYTES,
                allow_text_fallback=False,
            )
            status = int(response.status)
            content_type = response.headers.get("content-type")
        except DriveCaseFolderEngineError:
            raise
        except Exception:
            raise DriveCaseFolderEngineError(
                "drive_case_folder_engine_failed",
                "Drive case folder service is unavailable.",
                status_code=502,
            ) from None

        if status != 200:
            if status == 404 and _is_route_not_found(raw):
                return None
            raise self._engine_refusal(raw)
        if not isinstance(content_type, str) or content_type.strip() != _BINARY_PDF_CONTENT_TYPE:
            raise self._malformed(PDF_READ_OPERATION)
        return _decode_binary_pdf_frame(raw)

    async def _read_pdf_bytes_over_rpc(
        self, *, workspace_ref: str, project_id: str, file_id: str
    ) -> tuple[dict[str, Any], bytes]:
        """Legacy fallback: the Engine still answers base64 here, we decode once.

        Only this inbound RPC wire carries base64; the bytes handed to the
        caller are raw, so no second encode happens on the way out.
        """

        result = await self._call(
            PDF_READ_OPERATION,
            {"workspace_ref": workspace_ref, "project_id": project_id, "file_id": file_id},
        )
        self._require_exact_keys(result, _PDF_READ_KEYS, PDF_READ_OPERATION)
        file_body = self._pdf_file_body(result.get("file"), PDF_READ_OPERATION)
        if file_body["intake_state"] != "browser_pdf_ready":
            raise self._malformed(PDF_READ_OPERATION)

        byte_size = result.get("byte_size")
        encoded = result.get("content_base64")
        if (
            isinstance(byte_size, bool)
            or not isinstance(byte_size, int)
            or byte_size < 1
            or byte_size > MAX_PDF_BYTES
            or not isinstance(encoded, str)
            or not encoded
            or len(encoded) > MAX_PDF_BASE64_CHARS
        ):
            raise self._malformed(PDF_READ_OPERATION)
        try:
            payload = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise self._malformed(PDF_READ_OPERATION) from None
        if len(payload) != byte_size or not payload.startswith(b"%PDF-"):
            raise self._malformed(PDF_READ_OPERATION)

        self._pdf_authorization_body(result.get("authorization"))
        if _bounded_text(result.get("contract_version"), 128) is None:
            raise self._malformed(PDF_READ_OPERATION)
        self._pdf_version_body(result.get("version_evidence"))

        return file_body, payload

    @staticmethod
    def _pdf_version_body(value: object) -> dict[str, Any]:
        """Closed provider revision evidence.

        Drive projects ``version`` as an integer and the rest as strings, so each
        field is checked against the type the producer actually sends. Accepting
        either type for either field would let a fabricated revision through.
        """

        if not isinstance(value, Mapping) or set(value) != _PDF_VERSION_FIELDS:
            raise CloudflareDriveCaseFolderEngineClient._malformed(PDF_READ_OPERATION)
        body: dict[str, Any] = {}
        for key in _PDF_VERSION_FIELDS:
            item = value.get(key)
            if item is None:
                body[key] = None
            elif key == "version":
                if isinstance(item, bool) or not isinstance(item, int) or item < 0:
                    raise CloudflareDriveCaseFolderEngineClient._malformed(PDF_READ_OPERATION)
                body[key] = item
            elif not isinstance(item, str) or _bounded_text(item, 512) is None:
                raise CloudflareDriveCaseFolderEngineClient._malformed(PDF_READ_OPERATION)
            else:
                body[key] = item
        return body

    @staticmethod
    def _pdf_authorization_body(value: object) -> dict[str, Any]:
        if (
            not isinstance(value, Mapping)
            or set(value) != _PDF_AUTHORIZATION_FIELDS
            or value.get("direct_parent_proof") is not True
            or value.get("source_type") != "drive"
        ):
            raise CloudflareDriveCaseFolderEngineClient._malformed(PDF_READ_OPERATION)
        return {"direct_parent_proof": True, "source_type": "drive"}

    @staticmethod
    def _engine_refusal(raw: bytes) -> DriveCaseFolderEngineError:
        """Map one bounded Engine refusal to the seam's existing taxonomy."""

        try:
            document = json.loads(bytes(raw).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return CloudflareDriveCaseFolderEngineClient._malformed(PDF_READ_OPERATION)
        if not isinstance(document, Mapping) or document.get("ok") is not False:
            return CloudflareDriveCaseFolderEngineClient._malformed(PDF_READ_OPERATION)
        code, _message = CloudflareDriveCaseFolderEngineClient._validated_error(
            document, PDF_READ_OPERATION
        )
        if code not in _ERROR_TAXONOMY:
            return DriveCaseFolderEngineError(
                "drive_case_folder_failed", _DEFAULT_ERROR[1], status_code=502
            )
        status_code, message = _ERROR_TAXONOMY[code]
        return DriveCaseFolderEngineError(code, message, status_code=status_code)

    async def review_pdf_extraction(
        self,
        *,
        workspace_ref: str,
        project_id: str,
        file_id: object,
        extraction: object,
        max_pages: int | None = MEMBER_LIMITS.case_folder_review_pages,
    ) -> dict[str, Any]:
        bounded_file_id = _bounded_text(file_id, MAX_PDF_FILE_ID_CHARS)
        if bounded_file_id is None or not isinstance(extraction, Mapping):
            raise DriveCaseFolderEngineError(
                "browser_pdf_extraction_invalid",
                "Browser PDF extraction is invalid.",
                status_code=422,
            )
        result = await self._call(
            PDF_REVIEW_OPERATION,
            {
                "workspace_ref": workspace_ref,
                "project_id": project_id,
                "file_id": bounded_file_id,
                "extraction": dict(extraction),
            },
        )
        self._require_exact_keys(result, _PDF_REVIEW_KEYS, PDF_REVIEW_OPERATION)
        if result.get("source_freshness") != "current":
            raise self._malformed(PDF_REVIEW_OPERATION)
        if result.get("contract_version") != "b67-browser-pdf-extraction.v1":
            raise self._malformed(PDF_REVIEW_OPERATION)

        counts = [
            result.get("page_count"),
            result.get("indexed_page_count"),
            result.get("blank_page_count"),
        ]
        if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in counts):
            raise self._malformed(PDF_REVIEW_OPERATION)
        page_count, indexed_count, blank_count = counts
        if (not review_page_count_allowed(page_count, max_pages)
                or indexed_count < 1 or indexed_count > page_count):
            raise self._malformed(PDF_REVIEW_OPERATION)
        if blank_count != page_count - indexed_count:
            raise self._malformed(PDF_REVIEW_OPERATION)

        segments = result.get("segments")
        items = result.get("retrieved_items")
        if not isinstance(segments, list) or len(segments) != indexed_count:
            raise self._malformed(PDF_REVIEW_OPERATION)
        if not isinstance(items, list) or not items or len(items) > 240:
            raise self._malformed(PDF_REVIEW_OPERATION)

        def checked_locator(value: object) -> dict[str, str]:
            if not isinstance(value, Mapping) or set(value) != _PDF_LOCATOR_FIELDS:
                raise self._malformed(PDF_REVIEW_OPERATION)
            if value.get("kind") != "page" or value.get("precision") != "exact":
                raise self._malformed(PDF_REVIEW_OPERATION)
            page = _bounded_text(value.get("value"), 3)
            if page is None or not page.isdigit() or not 1 <= int(page) <= page_count:
                raise self._malformed(PDF_REVIEW_OPERATION)
            return {"kind": "page", "value": page, "precision": "exact"}

        safe_segments = []
        segment_pages: set[str] = set()
        previous_page = 0
        for segment in segments:
            if not isinstance(segment, Mapping) or set(segment) != _PDF_REVIEW_SEGMENT_FIELDS:
                raise self._malformed(PDF_REVIEW_OPERATION)
            char_count = segment.get("char_count")
            locator = checked_locator(segment.get("locator"))
            page_number = int(locator["value"])
            if (
                segment.get("order") != page_number - 1
                or page_number <= previous_page
                or isinstance(char_count, bool)
                or not isinstance(char_count, int)
                or not 1 <= char_count <= 16000  # tier-limit-keep: 3 Engine 정규 한 쪽 기록 상한(Engine 이 같은 값으로 413 거절)
            ):
                raise self._malformed(PDF_REVIEW_OPERATION)
            previous_page = page_number
            segment_pages.add(locator["value"])
            safe_segments.append(
                {
                    "order": page_number - 1,
                    "char_count": char_count,
                    "locator": locator,
                }
            )

        safe_items = []
        for item in items:
            if not isinstance(item, Mapping) or set(item) != _PDF_REVIEW_ITEM_FIELDS:
                raise self._malformed(PDF_REVIEW_OPERATION)
            item_id = _bounded_text(item.get("id"), 128)
            content_chars = item.get("content_chars")
            if (
                item_id is None
                or item.get("namespace") != "project.legal"
                or item.get("source_type") != "drive_file"
                or item.get("provider") != "padiem_drive_index"
                or isinstance(content_chars, bool)
                or not isinstance(content_chars, int)
                or not 1 <= content_chars <= 6000  # tier-limit-keep: 3 색인 항목 본문 조각 계약(생산 쪽 색인이 정한 값)
            ):
                raise self._malformed(PDF_REVIEW_OPERATION)
            item_locator = checked_locator(item.get("document_locator"))
            if item_locator["value"] not in segment_pages:
                raise self._malformed(PDF_REVIEW_OPERATION)
            safe_items.append(
                {
                    "id": item_id,
                    "namespace": "project.legal",
                    "source_type": "drive_file",
                    "provider": "padiem_drive_index",
                    "content_chars": content_chars,
                    "document_locator": item_locator,
                }
            )
        return {
            "contract_version": result["contract_version"],
            "source_freshness": "current",
            "page_count": page_count,
            "indexed_page_count": indexed_count,
            "blank_page_count": blank_count,
            "segments": safe_segments,
            "retrieved_items": safe_items,
        }

    @staticmethod
    def _pdf_file_body(value: object, operation: str) -> dict[str, Any]:
        if not isinstance(value, Mapping) or set(value) != _PDF_FILE_FIELDS:
            raise CloudflareDriveCaseFolderEngineClient._malformed(operation)
        file_id = _bounded_text(value.get("file_id"), MAX_PDF_FILE_ID_CHARS)
        name = _bounded_text(value.get("name"), MAX_PDF_NAME_CHARS)
        mime_type = value.get("mime_type")
        size_bytes = value.get("size_bytes")
        modified_time = value.get("modified_time")
        space_kind = value.get("space_kind")
        intake_state = value.get("intake_state")
        if file_id is None or name is None or mime_type != "application/pdf":
            raise CloudflareDriveCaseFolderEngineClient._malformed(operation)
        if isinstance(size_bytes, bool) or (
            size_bytes is not None and (not isinstance(size_bytes, int) or size_bytes < 0)
        ):
            raise CloudflareDriveCaseFolderEngineClient._malformed(operation)
        if modified_time is not None and _bounded_text(modified_time, 128) is None:
            raise CloudflareDriveCaseFolderEngineClient._malformed(operation)
        if space_kind not in _SPACE_KINDS or intake_state not in _PDF_INTAKE_STATES:
            raise CloudflareDriveCaseFolderEngineClient._malformed(operation)
        if intake_state in {"browser_pdf_ready", "execution_fallback_required"}:
            if not isinstance(size_bytes, int) or isinstance(size_bytes, bool) or size_bytes < 1:
                raise CloudflareDriveCaseFolderEngineClient._malformed(operation)
        return {
            "file_id": file_id,
            "name": name,
            "mime_type": "application/pdf",
            "size_bytes": size_bytes,
            "modified_time": modified_time,
            "space_kind": space_kind,
            "intake_state": intake_state,
        }

    # --- helpers ----------------------------------------------------------

    async def _call(self, operation: str, payload: dict[str, Any]) -> Mapping[str, Any]:
        method = getattr(self._binding, operation, None)
        if not callable(method):
            if operation in DRIVE_CASE_PDF_OPERATIONS:
                raise DriveCaseFolderEngineError(
                    "drive_case_pdf_unavailable",
                    "Drive case PDF acquisition is unavailable.",
                    status_code=503,
                )
            raise DriveCaseFolderEngineError(
                "drive_case_folder_engine_failed",
                "Drive case folder service is unavailable.",
                status_code=502,
            )
        try:
            result = await method(payload)
        except DriveCaseFolderEngineError:
            raise
        except Exception:
            raise DriveCaseFolderEngineError(
                "drive_case_folder_engine_failed",
                "Drive case folder service is unavailable.",
                status_code=502,
            ) from None
        if not isinstance(result, Mapping):
            raise self._malformed(operation)
        if result.get("ok") is False:
            code, _engine_message = self._validated_error(result, operation)
            # The Engine translates a never-minted connector context into
            # drive_not_connected itself (#7783); every other trusted-resolution
            # failure stays a bounded 502, never dressed up as "not connected".
            if code not in _ERROR_TAXONOMY:
                # An arbitrary upstream code is never propagated to a product.
                raise DriveCaseFolderEngineError(
                    "drive_case_folder_failed", _DEFAULT_ERROR[1], status_code=502
                )
            status_code, message = _ERROR_TAXONOMY[code]
            raise DriveCaseFolderEngineError(code, message, status_code=status_code)
        if result.get("ok") is not True:
            raise self._malformed(operation)
        return result

    @staticmethod
    def _validated_error(result: Mapping[str, Any], operation: str) -> tuple[str, str]:
        """Validate the canonical Engine error envelope exactly.

        The Engine message is type-checked only and never used as a product
        message (D): Chat always answers with its own static taxonomy text.
        """

        malformed = CloudflareDriveCaseFolderEngineClient._malformed(operation)
        if set(result) != {"ok", "error"}:
            raise malformed
        error = result.get("error")
        if not isinstance(error, Mapping) or set(error) != {"code", "message", "retryable", "metadata"}:
            raise malformed
        code = error.get("code")
        message = error.get("message")
        if not isinstance(code, str) or not code.strip() or len(code) > 64:
            raise malformed
        if not isinstance(message, str) or not message.strip():
            raise malformed
        if not isinstance(error.get("retryable"), bool):
            raise malformed
        if error.get("metadata") is not None:
            raise malformed
        return code.strip(), message

    @staticmethod
    def _require_exact_keys(result: Mapping[str, Any], keys: frozenset[str], operation: str) -> None:
        if set(result) != keys:
            raise CloudflareDriveCaseFolderEngineClient._malformed(operation)

    @staticmethod
    def _malformed(operation: str) -> DriveCaseFolderEngineError:
        if operation in DRIVE_CASE_PDF_OPERATIONS:
            return DriveCaseFolderEngineError(
                "drive_case_pdf_response_invalid",
                "Drive case PDF service returned an invalid response.",
                status_code=502,
            )
        return DriveCaseFolderEngineError(
            "drive_case_folder_response_invalid",
            "Drive case folder service returned an invalid response.",
            status_code=502,
        )

    @staticmethod
    def _status_body(result: Mapping[str, Any], fields: frozenset[str]) -> dict[str, Any]:
        status = result.get("status")
        if not isinstance(status, Mapping) or set(status) != fields:
            raise CloudflareDriveCaseFolderEngineClient._malformed("status")
        configured = status.get("configured")
        if not isinstance(configured, bool):
            raise CloudflareDriveCaseFolderEngineClient._malformed("status")
        space_kind = status.get("space_kind")
        if space_kind is not None and space_kind not in _SPACE_KINDS:
            raise CloudflareDriveCaseFolderEngineClient._malformed("status")
        body = {
            "configured": configured,
            "space_kind": space_kind,
            "updated_at": _optional_text(status.get("updated_at"), 64),
        }
        if "scope_token" in fields:
            body["scope_token"] = _optional_text(status.get("scope_token"), 64)
        return body


def drive_case_folder_engine_seam_snapshot() -> dict[str, Any]:
    """Deterministic, network-free snapshot of this seam's posture."""

    return {
        "seam_version": DRIVE_CASE_FOLDER_ENGINE_SEAM_VERSION,
        "binding_name": PADIEM_AI_ENGINE_BINDING_NAME,
        "operations": list(DRIVE_CASE_FOLDER_OPERATIONS),
        "pdf_operations": list(DRIVE_CASE_PDF_OPERATIONS),
        # #4379: the byte frame is used only when a caller id, credential and
        # request factory are composed. The Base64 RPC remains the answer of an
        # Engine that has not deployed the route yet, so the snapshot declares
        # the capability instead of claiming an active conversion.
        "pdf_read_binary_route": PDF_BINARY_READ_PATH,
        "pdf_read_binary_transport_composed_by_default": False,
        "pdf_read_app_id_is_canonical_drive_reader": True,
        "legacy_base64_rpc_fallback_requires_missing_route": True,
        "browser_selects_endpoint": False,
        "response_schema_closed": True,
        "raw_engine_error_text": False,
        "production_binding_activated": False,
        "live_provider_calls": 0,
    }


__all__ = [
    "DRIVE_CASE_FOLDER_ENGINE_SEAM_VERSION",
    "PADIEM_AI_ENGINE_BINDING_NAME",
    "STATUS_OPERATION",
    "FOLDERS_OPERATION",
    "SELECT_OPERATION",
    "CLEAR_OPERATION",
    "PDF_CANDIDATES_OPERATION",
    "PDF_READ_OPERATION",
    "DRIVE_CASE_FOLDER_OPERATIONS",
    "DRIVE_CASE_PDF_OPERATIONS",
    "MAX_FOLDER_QUERY_CHARS",
    "MAX_CANDIDATE_FOLDERS",
    "MAX_PDF_BYTES",
    "MAX_BINARY_PDF_FRAME_BYTES",
    "MAX_BINARY_PDF_FRAME_HEADER_BYTES",
    "PDF_BINARY_CONTRACT_VERSION",
    "PDF_BINARY_READ_APP_ID",
    "PDF_BINARY_READ_PATH",
    "DriveCaseFolderEngineError",
    "CloudflareDriveCaseFolderEngineClient",
    "drive_case_folder_engine_seam_snapshot",
]
