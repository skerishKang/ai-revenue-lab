"""Claw Manual Intake Preview + Real Execution Routes (#2086 / #2215).

Provides:
- POST /api/claw/manual-intake/execute — real P01/Engine-backed execution (#2215)
- POST /api/claw/manual-intake/quote-compare — deterministic supplier quote
  comparison and draft-only negotiation (#2812)

(#9663 stage 4: the /api/claw/manual-intake/preview route is removed with
the Claw manual form. Previews go through /api/util/quote/preview, which
delegates to claw_manual_intake_preview below; the handler stays shared.)

The preview handler remains deterministic and never calls provider/P01.
The execute route consumes a Worker-native P01 adapter composed from trusted
B62 bindings at app/route composition time (see ``claw_p01_composition``) and
exposed on ``app.state.claw_p01_adapter``. It never reads ``os.environ``. The
composition chain it drives is the existing B54 P01 contract:

    ManualIntakeRequest
    → create_claw_run
    → P01CoreOrchestrationAdapter
    → P01EngineOrchestrationClient
    → Engine
    → B14

Both routes are fail-closed: missing/malformed input, a missing Worker P01/Engine
binding (adapter unbound), Engine timeout/unreachable, and malformed P01
responses all return bounded safe errors. No credential/provider raw text leaks
into the browser. No silent preview fallback after explicit execute.

Artifact download (#2308): an unauthorized cross-tenant ``document_id`` is
projected as the same non-disclosing ``404 artifact_not_found`` as a missing
artifact, so no caller can learn whether a foreign document exists. Genuine
storage failures stay ``503 workspace_document_read_failed``. The store keeps
raising on tenant mismatch; only the HTTP projection is normalized.

Quota accounting (#2226): the B62 UsageGate consumes before the P01/Engine
transport. A consumed authorization is compensated only when the failure is
provably pre-dispatch (unbound adapter or ``P01DispatchClass.NOT_DISPATCHED``
classification from the P01 chain). Success, dispatched failures, ambiguous
timeouts, and gate denials never refund. Callers cannot request or mint a
refund: the decision derives solely from server-side dispatch classification.

Run history (#2317): ``GET /api/claw/runs`` serves a bounded, owner-scoped list
of recent Claw runs (run id, channel, action, title, status, timestamps, a
truncated result summary, and a document reference for artifact runs). Rows are
written by the execute path through the existing D1 ``PADIEM_CHAT_DB`` history
authority; raw request content, provider secrets, session cookies, OAuth tokens,
and object keys are never persisted. A history write/read failure fails closed
with a stable public-safe 503 instead of silently claiming persistence.

Canonical session projection (#2829): the execute route may carry an optional
``conversation_id`` referencing the existing canonical conversation authority.
It is validated by the conversation validator itself and resolved with the
owner-scoped conversation lookup — no new session, account, or workspace
authority. Missing/foreign references fail closed with the same non-disclosing
``conversation_not_found`` projection the chat routes use, before any quota,
tenant, or P01/Engine work. The resolved handle echoes on the execute result
for UI session routing. Run-history rows gain a bounded ``session`` projection
that carries a validated owner conversation reference only when the stored row
supplies one; legacy rows (which persist no reference) project ``session: null``
rather than a fabricated session. Persisting per-run linkage would require a
separately justified storage migration and is deliberately NOT part of Phase A.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
import logging
import re
import time
from types import SimpleNamespace
from typing import Any
import uuid

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .feature_usage import CLAW_RUN, record_for_request
from .member_grade_access import claw_execution_tier_denial, verified_pc_tool_limits
from padiem_ai_core.tier_limits import MEMBER_LIMITS, for_pc_limits
from .pc_run_queue import run_queue_block
from .pc_scope_notice_language import shown_notice
from .model_policy import (
    current_admin_model_id,
    resolve_claw_execution_grade,
)

from .auth_routes import auth_ready, current_user_id
from .swallowed_failure_log import log_swallowed_failure
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .chat_attachment_pc_result import run_result_reader
from .claw_execute_receipt_store import (
    D1ClawExecuteReceiptStore,
    LEASE_RENEW_SECONDS,
    PENDING_LEASE_SECONDS,
    RECEIPT_CLAIMED,
    RECEIPT_DONE,
    REPLAY_UNAVAILABLE_CODE,
    ReceiptClaim,
    StoredReply,
    is_missing_receipt_table,
)
from .control_plane_identity import IdentityBridgeError
from .control_plane_identity_shadow import (
    IdentityShadowRecord,
    IdentityShadowStore,
    CurrentCanonicalSessionAuthority,
    resolve_refreshed_session,
)
from .dispatch_quota import _clear_reservation, _refund_active_reservation
from .claw_memory_routes import _resolve_memory_workspace
from .history import (
    MAX_CLAW_RUNS,
    MAX_RUN_RESULT_SUMMARY_CHARS,
    HistoryStore,
    PRODUCT_SCOPE_CHAT,
    validate_chat_pc_run_id,
    validate_conversation_id,
)
from .history_conversation_page import CONVERSATION_PAGE_MAX
from .history_pc_answer import answer_coming
from .pc_scope_switch import run_now
from .pc_dispatch_wait_window import request_language
from .usage_gate import UsageGate
from kagent.document_export import (
    DocumentExportError,
    GeneratedDocumentArtifact,
    build_document_artifact,
)
from kagent.contracts import MAX_EXECUTABLE_TASK_CHARS
from kagent.manual_intake import (
    ContractError,
    ManualIntakeAction,
    ManualIntakeChannel,
    ManualIntakeRequest,
    ManualIntakeRouter,
)
from kagent.ops_quote_compare_flow import (
    COMPARISON_DOCUMENT_TYPE,
    OpsQuoteCompareFlowError,
    build_comparison_document,
    compare_supplier_quotes,
)
from kagent.p01_adapter import (
    P01AdapterError,
    P01CoreOrchestrationAdapter,
    P01DispatchClass,
    P01ProjectionError,
    P01_FAILURE_DETAIL_CONTRACT,
    P01_FAILURE_DETAIL_DOWNSTREAM,
    P01_FAILURE_DETAIL_TRANSPORT,
    P01_FAILURE_DETAIL_UNKNOWN,
    P01_FAILURE_DETAILS,
    P01_FAILURE_DETAIL_TOOL_STAGES,
)
from kagent.p01_approval_continuation import (
    OWNER_APPROVAL_DECISIONS,
    P01ApprovalContinuationService,
    build_first_party_decision_submission,
    reconstruct_trusted_resume_request,
)
from kagent.p01_run_flow import create_claw_run
from .worker_config import P01_COMPOSITION_DIAGNOSTICS
from .workspace_storage import WorkspaceStorageAccessError, WorkspaceStorageError

MAX_MANUAL_INTAKE_BODY_BYTES = 64 * 1024  # tier-limit-keep: 1 JSON request body protection
MAX_SENDER_CHARS = MEMBER_LIMITS.util_quote_sender_chars


async def _manual_sender_cap(request: Request) -> int | None:
    """Fail closed to member; only the shared verified admin identity has no app cap."""
    try:
        user_id = current_user_id(request)
        verified = await verified_pc_tool_limits(request, user_id)
        return for_pc_limits(verified).util_quote_sender_chars
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="manual_sender_cap", exc=exc)
        return MEMBER_LIMITS.util_quote_sender_chars

_NO_STORE_HEADERS = {
    "Cache-Control": "no-store, max-age=0",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}

_logger = logging.getLogger(__name__)

_ACTION_MAP: dict[str, ManualIntakeAction] = {
    "quote": ManualIntakeAction.QUOTE_DRAFT,
    "order": ManualIntakeAction.ORDER_DRAFT,
    "reply": ManualIntakeAction.REPLY_DRAFT,
    "summary": ManualIntakeAction.SUMMARIZE_REQUEST,
    "quote_draft": ManualIntakeAction.QUOTE_DRAFT,
    "order_draft": ManualIntakeAction.ORDER_DRAFT,
    "reply_draft": ManualIntakeAction.REPLY_DRAFT,
    "summarize_request": ManualIntakeAction.SUMMARIZE_REQUEST,
    "extract_candidates": ManualIntakeAction.EXTRACT_CANDIDATES,
}

# #5223: the grade -> transport profile map is owned by the shared grade
# authority in ``model_policy``, so no Claw lane keeps a private copy of it.
# The lanes resolve a browser-supplied grade through
# ``resolve_claw_execution_grade``.

_CHANNEL_MAP: dict[str, ManualIntakeChannel] = {
    "kakao": ManualIntakeChannel.KAKAO,
    "sms": ManualIntakeChannel.SMS,
    "email": ManualIntakeChannel.EMAIL,
    "telegram": ManualIntakeChannel.TELEGRAM,
    "discord": ManualIntakeChannel.DISCORD,
    "other": ManualIntakeChannel.OTHER,
}


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": {"code": code, "message": message}},
        status_code=status_code,
        headers=_NO_STORE_HEADERS,
    )


def _error_with_detail(
    status_code: int, code: str, message: str, detail: str
) -> JSONResponse:
    """One bounded failure response carrying only a closed-set safe detail code."""
    return JSONResponse(
        {"ok": False, "error": {"code": code, "message": message, "detail": detail}},
        status_code=status_code,
        headers=_NO_STORE_HEADERS,
    )


_P01_CONTRACT_ERROR_CODES = frozenset(
    {
        "invalid_p01_result",
        "incomplete_p01_lifecycle",
        "p01_contract_failure",
        "p01_result_correlation_mismatch",
        "unsupported_result_field",
        "unsupported_result_approval_pause",
        # #2946 Engine approval-pause wire fail-closed codes.
        "missing_continuation_ref",
        "malformed_continuation_ref",
        "continuation_without_pause",
        "pause_without_lifecycle_evidence",
        "unknown_extra_authority_fields",
        "correlation_mismatch",
        "invalid_engine_result",
    }
)
_P01_DOWNSTREAM_ERROR_CODES = frozenset(
    {"p01_engine_request_failed", "engine_unavailable"}
)
_P01_TRANSPORT_ERROR_CODES = frozenset(
    {"p01_engine_unreachable", "p01_engine_response_too_large", "p01_engine_url_invalid"}
)


def _safe_engine_failure_detail(exc: P01AdapterError) -> str:
    """Project only the closed failure vocabulary to the public route."""
    if isinstance(exc.failure_detail, str) and (
        exc.failure_detail in P01_FAILURE_DETAILS
        or exc.failure_detail in P01_FAILURE_DETAIL_TOOL_STAGES
    ):
        return exc.failure_detail
    if isinstance(exc, P01ProjectionError) or exc.code in _P01_CONTRACT_ERROR_CODES:
        return P01_FAILURE_DETAIL_CONTRACT
    if exc.code in _P01_TRANSPORT_ERROR_CODES:
        return P01_FAILURE_DETAIL_TRANSPORT
    if exc.code in _P01_DOWNSTREAM_ERROR_CODES:
        return P01_FAILURE_DETAIL_DOWNSTREAM
    return P01_FAILURE_DETAIL_UNKNOWN


def _safe_composition_diagnostic(request: Request) -> str:
    """Return the bounded P01 composition diagnostic for a public 503 (#2413).

    Only a value from the closed allowlist is ever projected; anything else
    (including an unset state) degrades to ``composition_unavailable``. The
    generic ``engine_not_configured`` code is preserved unchanged for existing
    clients; the diagnostic rides in a separate bounded ``detail`` field.
    """
    diagnostic = getattr(request.app.state, "claw_p01_composition_diagnostic", None)
    if isinstance(diagnostic, str) and diagnostic in P01_COMPOSITION_DIAGNOSTICS:
        return diagnostic
    return "composition_unavailable"


_WORKSPACE_READ_DETAIL_METADATA_INVALID = "metadata_invalid"
_WORKSPACE_READ_DETAIL_R2_READ_FAILED = "r2_read_failed"
_WORKSPACE_READ_DETAIL_BYTE_LENGTH_MISMATCH = "byte_length_mismatch"
_WORKSPACE_READ_DETAIL_UNKNOWN = "storage_unknown"


def _safe_workspace_read_failure_detail(exc: Exception) -> str:
    """Project storage read failures to a closed, non-secret public vocabulary."""
    if not isinstance(exc, WorkspaceStorageError):
        return _WORKSPACE_READ_DETAIL_UNKNOWN
    return {
        "workspace document metadata is invalid": _WORKSPACE_READ_DETAIL_METADATA_INVALID,
        "workspace document read failed": _WORKSPACE_READ_DETAIL_R2_READ_FAILED,
        "workspace document length mismatch": _WORKSPACE_READ_DETAIL_BYTE_LENGTH_MISMATCH,
    }.get(str(exc), _WORKSPACE_READ_DETAIL_UNKNOWN)

def _usage_denied_response(decision) -> JSONResponse:
    headers = dict(_NO_STORE_HEADERS)
    if decision.retry_after_seconds is not None:
        headers["Retry-After"] = str(decision.retry_after_seconds)
    return JSONResponse(
        {"ok": False, "error": {"code": decision.code, "message": decision.user_message}},
        status_code=decision.status_code,
        headers=headers,
    )


async def _usage_gate_denial(request: Request) -> JSONResponse | None:
    """Server-derived B62 usage gate for the real-execution path.

    Identity comes only from the signed-in session cookie and the trusted
    edge IP header; nothing in the request body can supply or override it.
    Returns a bounded product-safe response when denied, otherwise None.
    """
    if not getattr(request.app.state, "usage_gate_enforced", False):
        return None
    uid = current_user_id(request) if auth_ready(request) else None
    usage_gate: UsageGate = request.app.state.usage_gate
    decision = await usage_gate.authorize(
        raw_ip=request.headers.get("cf-connecting-ip"),
        user_id=uid,
    )
    return _usage_denied_response(decision) if not decision.allowed else None


async def _resolve_canonical_owner_strict(request: Request) -> tuple[str, str] | None:
    """The same flow as :func:`_resolve_canonical_owner`, but the identity
    bridge's typed failure survives: ``IdentityBridgeError`` (503 infra,
    403 contract refusal, 401 session state) propagates instead of collapsing
    into ``None``, so a caller that must tell "no permission" apart from
    "resolution failed" can — without a second tenant authority, the strict
    variant is this module's one resolution body.
    """
    if not auth_ready(request):
        return None
    product_user_id = current_user_id(request)
    if not product_user_id:
        return None
    shadow_store: IdentityShadowStore | None = getattr(
        request.app.state, "identity_shadow_store", None
    )
    authority: CurrentCanonicalSessionAuthority | None = getattr(
        request.app.state, "control_plane_identity_authority", None
    )
    if shadow_store is None and authority is None:
        # No identity bridge at all: this deployment can never hold a canonical
        # session, and the mutation lane already reports that state as
        # current_b54_session_unavailable (403). The read lane keeps the same
        # fail-closed refusal; only a PARTIALLY wired bridge (or a bridge that
        # raises) is the 503 infrastructure failure.
        return None
    if shadow_store is None or authority is None:
        raise IdentityBridgeError(
            503,
            "identity_bridge_unavailable",
            "Canonical identity resolution is unavailable.",
        )
    session = await resolve_refreshed_session(
        authority=authority,
        store=shadow_store,
        product_user_id=product_user_id,
    )
    tenant_id = session.tenant_id
    if not isinstance(tenant_id, str) or not tenant_id:
        return None
    return product_user_id, tenant_id


async def _resolve_canonical_owner(request: Request) -> tuple[str, str] | None:
    """Resolve (product user id, canonical tenant id) from the signed-in session.

    Flow:
        signed-in user_id → identity shadow → Control Plane session refresh
        → shared canonical contract validation (RefreshingCanonicalSubjectResolver
        contract: session id, chat product id, USER subject, canonical subject
        id, monotonic revision, ACTIVE effective state, snapshot type)
        → AuthSessionSnapshot.tenant_id

    The pair is returned only when every contract check passes; any violation
    (revoked, expired, product/subject mismatch, revision rollback, invalid
    snapshot) resolves to None and the caller fails closed. Both halves come
    from one resolution, so a route can never hold a tenant it proved without
    also holding the user the session proved.
    """
    try:
        return await _resolve_canonical_owner_strict(request)
    except Exception as exc:
        log_swallowed_failure(
            _logger, event="claw_routes", stage="resolve_canonical_owner", exc=exc)
        return None


async def _resolve_canonical_tenant(request: Request) -> str | None:
    """The canonical tenant_id alone; see ``_resolve_canonical_owner`` for the flow."""
    owner = await _resolve_canonical_owner(request)
    if owner is None:
        return None
    return owner[1]


async def _owns_generated_document(
    request: Request, product_user_id: str, document_id: str
) -> bool:
    """#2952 follow-up: a stored document read needs the user who minted it.

    ``claw_document_metadata`` has no owner column, so the canonical owner
    authority is the owner-scoped run row that recorded ``artifact_document_id``.
    A missing run authority or no matching row is a refusal.
    """
    history_store: Any = getattr(request.app.state, "history_store", None)
    lookup = getattr(history_store, "get_claw_run_for_artifact_document", None)
    if lookup is None:
        return False
    try:
        owned = lookup(product_user_id, document_id)
        if inspect.isawaitable(owned):
            owned = await owned
    except Exception as exc:
        log_swallowed_failure(
            _logger, event="claw_routes", stage="owns_generated_document", exc=exc)
        return False
    return owned is not None


async def _resolve_intake_session_reference(
    request: Request, data: dict[str, Any]
) -> tuple[str | None, JSONResponse | None]:
    """Resolve the optional canonical conversation/session reference (#2829).

    The reference reuses the existing conversation authority itself: the same
    ``validate_conversation_id`` shape validator and the same owner-scoped
    ``get_conversation`` lookup the chat routes use — no new session, account,
    or workspace authority. A non-owner or missing conversation is the same
    non-disclosing ``conversation_not_found`` projection used elsewhere; the
    caller stops before any quota decision, tenant resolution, or P01/Engine
    dispatch. Carrying no reference keeps legacy execute behavior byte-for-byte
    identical.
    """
    raw = data.get("conversation_id")
    if raw is None:
        return None, None
    try:
        candidate = validate_conversation_id(raw)
    except ValueError:
        return None, _error(400, "invalid_conversation_id", "대화 세션 참조 형식이 올바르지 않습니다.")
    if candidate is None:
        return None, None
    uid = current_user_id(request) if auth_ready(request) else None
    if uid is None:
        return None, _error(401, "unauthorized", "세션 참조를 확인하려면 로그인이 필요합니다.")
    store: HistoryStore | None = getattr(request.app.state, "history_store", None)
    get_conversation = getattr(store, "get_conversation", None) if store is not None else None
    if not callable(get_conversation):
        return None, _error(503, "conversation_authority_unavailable", "대화 세션 권한을 확인할 수 없습니다.")
    try:
        conversation = get_conversation(uid, candidate, product_scope=PRODUCT_SCOPE_CHAT)
        if inspect.isawaitable(conversation):
            conversation = await conversation
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="resolve_intake_session_reference", exc=exc)
        return None, _error(503, "conversation_authority_unavailable", "대화 세션 권한을 확인할 수 없습니다.")
    if not isinstance(conversation, dict) or conversation.get("id") != candidate:
        return None, _error(404, "conversation_not_found", "대화를 찾을 수 없습니다.")
    return candidate, None


async def claw_manual_intake_preview(request: Request) -> JSONResponse:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        return _error(415, "unsupported_media_type", "JSON 요청만 허용됩니다.")

    try:
        raw_body = await read_bounded_request_body(
            request,
            max_bytes=MAX_MANUAL_INTAKE_BODY_BYTES,
        )
    except RequestBodyTooLarge:
        return _error(413, "request_too_large", "요청 크기가 너무 큽니다.")
    if not raw_body:
        return _error(400, "empty_request_body", "요청 본문이 비어 있습니다.")

    try:
        data = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _error(400, "invalid_json", "유효한 JSON 형식이 아닙니다.")

    if not isinstance(data, dict):
        return _error(400, "invalid_payload", "요청 데이터는 객체여야 합니다.")

    content = data.get("content")
    if not isinstance(content, str) or not content.strip():
        return _error(400, "invalid_content", "요청 원문을 입력해 주세요.")
    content_clean = content.strip()

    raw_channel = str(data.get("channel") or "other").strip().lower()
    channel = _CHANNEL_MAP.get(raw_channel)
    if channel is None:
        return _error(400, "invalid_channel", "지원되지 않는 채널입니다.")

    raw_action = str(data.get("action") or "quote").strip().lower()
    action = _ACTION_MAP.get(raw_action)
    if action is None:
        return _error(400, "invalid_action", "지원되지 않는 작업입니다.")

    # Manual intake is an executable P01/tool task. Use its canonical task
    # limit on the FULL prefixed task, rather than the retired 4k source limit.
    # Validate before quota/session/Engine dispatch; do not silently truncate.
    if len(_build_execute_task(action, content_clean)) > MAX_EXECUTABLE_TASK_CHARS:
        return _error(400, "content_too_long", "Executable manual request is too long.")

    sender_hint: str | None = None
    if "sender_hint" in data and data["sender_hint"] is not None:
        raw_sender = str(data["sender_hint"]).strip()
        cap = await _manual_sender_cap(request)
        if cap is not None and len(raw_sender) > cap:
            return _error(400, "sender_hint_too_long", f"보낸 사람 또는 거래처는 {MAX_SENDER_CHARS}자 이하로 입력해 주세요.")
        sender_hint = raw_sender or None

    req_id = f"prev_{uuid.uuid4().hex[:12]}"
    workspace_id = "preview_ephemeral_workspace"

    try:
        intake_req = ManualIntakeRequest(
            request_id=req_id,
            workspace_id=workspace_id,
            channel=channel,
            action=action,
            raw_content=content_clean,
            sender_hint=sender_hint,
            requested_format="md",
        )
        router = ManualIntakeRouter()
        intake_result = router.process(intake_req)
    except ContractError as exc:
        return _error(400, "contract_violation", str(exc))
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="manual_intake_preview", exc=exc)
        return _error(500, "preview_generation_failed", "미리보기 생성에 실패했습니다.")

    safe_projection = intake_result.safe_dict()

    return JSONResponse(
        {
            "ok": True,
            "preview": {
                "request_id": safe_projection["request_id"],
                "channel": safe_projection["channel"],
                "action": safe_projection["action"],
                "title": safe_projection["title"],
                "result_text": safe_projection["result_text"],
                "disabled_actions": safe_projection["disabled_actions"],
                "memory_proposals": safe_projection["memory_proposals"],
                "direct_kakao_send": False,
                "direct_sms_send": False,
                "connector_required": False,
            },
        },
        status_code=200,
        headers=_NO_STORE_HEADERS,
    )


_CLAW_EXECUTE_IDEMPOTENCY_TTL_SECONDS = 60.0
_CLAW_EXECUTE_IDEMPOTENCY_WAIT_SECONDS = 10.0
_CLAW_EXECUTE_IDEMPOTENCY_POLL_SECONDS = 0.01
# A duplicate whose original runs in another worker process follows the shared
# receipt row instead of this process's in-flight set (#7543 S07).
_CLAW_EXECUTE_RECEIPT_POLL_SECONDS = 0.1
_CLAW_EXECUTE_IDEMPOTENCY_MAX_ENTRIES = 256
_CLAW_EXECUTE_IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")
_CLAW_EXECUTE_IDEMPOTENCY_CACHE: dict[
    str, tuple[float, int, bytes, tuple[tuple[str, str], ...]]
] = {}
_CLAW_EXECUTE_IDEMPOTENCY_INFLIGHT: set[str] = set()


def reset_claw_execute_idempotency() -> None:
    """Drop the short-lived replay cache (tests and runtime reset hooks)."""
    _CLAW_EXECUTE_IDEMPOTENCY_CACHE.clear()
    _CLAW_EXECUTE_IDEMPOTENCY_INFLIGHT.clear()


def _prune_claw_execute_idempotency(now: float) -> None:
    expired = [
        key
        for key, entry in _CLAW_EXECUTE_IDEMPOTENCY_CACHE.items()
        if entry[0] <= now
    ]
    for key in expired:
        _CLAW_EXECUTE_IDEMPOTENCY_CACHE.pop(key, None)


def _replay_claw_execute_response(
    entry: tuple[float, int, bytes, tuple[tuple[str, str], ...]],
) -> Response:
    _, status_code, body, headers = entry
    return Response(content=body, status_code=status_code, headers=dict(headers))


async def _wait_for_claw_execute_replay(
    cache_key: str,
) -> tuple[float, int, bytes, tuple[tuple[str, str], ...]] | None:
    """Wait briefly for the in-flight original, then return its cached reply."""
    waited = 0.0
    while (
        cache_key in _CLAW_EXECUTE_IDEMPOTENCY_INFLIGHT
        and waited < _CLAW_EXECUTE_IDEMPOTENCY_WAIT_SECONDS
    ):
        await asyncio.sleep(_CLAW_EXECUTE_IDEMPOTENCY_POLL_SECONDS)
        waited += _CLAW_EXECUTE_IDEMPOTENCY_POLL_SECONDS
    cached = _CLAW_EXECUTE_IDEMPOTENCY_CACHE.get(cache_key)
    now = time.monotonic()
    if cached is not None and cached[0] > now:
        return cached
    return None


def _remember_claw_execute_reply(
    cache_key: str,
    entry: tuple[float, int, bytes, tuple[tuple[str, str], ...]],
) -> None:
    _CLAW_EXECUTE_IDEMPOTENCY_CACHE[cache_key] = entry
    while (
        len(_CLAW_EXECUTE_IDEMPOTENCY_CACHE)
        > _CLAW_EXECUTE_IDEMPOTENCY_MAX_ENTRIES
    ):
        oldest = next(iter(_CLAW_EXECUTE_IDEMPOTENCY_CACHE))
        _CLAW_EXECUTE_IDEMPOTENCY_CACHE.pop(oldest, None)


def _claw_execute_receipt_store(request: Request) -> D1ClawExecuteReceiptStore | None:
    """The shared receipt store over the canonical Chat database, if bound."""

    db = getattr(request.app.state, "account_data_db", None)
    if db is None or not callable(getattr(db, "prepare", None)):
        return None
    cached = getattr(request.app.state, "_derived_claw_execute_receipt_store", None)
    if isinstance(cached, D1ClawExecuteReceiptStore) and cached.db is db:
        return cached
    derived = D1ClawExecuteReceiptStore(db)
    request.app.state._derived_claw_execute_receipt_store = derived
    return derived


class _ReceiptUnavailable(Exception):
    """The shared receipt could not be claimed for a reason other than its absence."""


async def _claim_claw_execute_receipt(
    request: Request, uid: str | None, key: str
) -> tuple[D1ClawExecuteReceiptStore | None, ReceiptClaim | None]:
    """Claim the key across worker processes.

    ``(None, None)`` means there is no shared receipt to use — a guest request,
    no database binding, or the receipt table not migrated yet. The caller then
    keeps the process-local behaviour unchanged. Any other store failure raises
    ``_ReceiptUnavailable``: executing without the claim could run the same key
    on two processes, so the caller answers without executing.
    """

    if uid is None:
        return None, None
    store = _claw_execute_receipt_store(request)
    if store is None:
        return None, None
    try:
        return store, await store.claim(uid, key)
    except Exception as exc:
        if is_missing_receipt_table(exc):
            return None, None
        raise _ReceiptUnavailable() from exc


async def _wait_for_claw_execute_receipt(
    store: D1ClawExecuteReceiptStore, uid: str, key: str
) -> StoredReply | None:
    """Follow another process's claim for the same bounded wait, then its reply."""

    deadline = time.monotonic() + _CLAW_EXECUTE_IDEMPOTENCY_WAIT_SECONDS
    while time.monotonic() < deadline:
        await asyncio.sleep(_CLAW_EXECUTE_RECEIPT_POLL_SECONDS)
        try:
            current = await store.read(uid, key)
        except Exception as exc:
            log_swallowed_failure(_logger, event="claw_routes", stage="wait_for_claw_execute_receipt", exc=exc)
            return None
        if current is None:
            # The other process ended without a reply and released its claim.
            return None
        if current.status == RECEIPT_DONE:
            return current.reply
    return None


def _replay_unavailable_reply() -> tuple[int, bytes, tuple[tuple[str, str], ...]]:
    """The fixed reply stored when the real one could not be."""

    response = _error(
        409,
        REPLAY_UNAVAILABLE_CODE,
        "같은 실행 요청은 이미 처리되었지만 그 결과를 다시 보여 줄 수 없습니다. "
        "실행 기록에서 결과를 확인해 주세요.",
    )
    headers = tuple(
        (name, value)
        for name, value in response.headers.items()
        if name.lower() not in {"content-length", "transfer-encoding"}
    )
    return response.status_code, bytes(response.body), headers


async def _renew_claw_execute_claim(
    store: D1ClawExecuteReceiptStore, uid: str, key: str, claim_id: str
) -> None:
    """Keep this execute's claim alive for as long as the execute runs.

    A missed renewal is retried on the next interval while the last confirmed
    lease still covers the execute. This task ends when ``extend`` reports the
    claim is no longer ours, or when the next renewal could not happen before
    that confirmed lease runs out: the caller then cancels the execute instead
    of letting the key expire into another worker's hands.
    """

    confirmed_at = time.monotonic()
    while True:
        await asyncio.sleep(LEASE_RENEW_SECONDS)
        try:
            if not await store.extend(uid, key, claim_id):
                return
            confirmed_at = time.monotonic()
        except Exception as exc:
            log_swallowed_failure(_logger, event="claw_routes", stage="renew_claw_execute_claim", exc=exc)
            if time.monotonic() + LEASE_RENEW_SECONDS >= confirmed_at + PENDING_LEASE_SECONDS:
                return


async def _settle_claw_execute_receipt(
    store: D1ClawExecuteReceiptStore,
    uid: str,
    key: str,
    claim_id: str,
    entry: tuple[float, int, bytes, tuple[tuple[str, str], ...]] | None,
) -> None:
    """Close the claim once the execute has ended.

    * No reply (the handler raised): nothing executed to completion here, so
      the claim is released and a retry may execute.
    * A reply: the key has executed. The reply is stored for replay; when it
      cannot be (too large, not text, a store error), a fixed
      ``idempotency_replay_unavailable`` reply is stored instead, so another
      process answers that rather than executing again. If even that cannot
      be written, the claim is left as it is: until its lease ends, other
      processes answer ``idempotency_in_progress`` — never a second execute.
    """

    if entry is None:
        try:
            await store.release(uid, key, claim_id)
        except Exception as exc:
            log_swallowed_failure(_logger, event="claw_routes", stage="settle_claw_execute_receipt_release", exc=exc)
            # The claim then ends with its lease; nothing else depends on it.
            pass
        return
    try:
        if await store.complete(
            uid,
            key,
            claim_id,
            status_code=entry[1],
            headers=entry[3],
            body=entry[2],
            ttl_seconds=_CLAW_EXECUTE_IDEMPOTENCY_TTL_SECONDS,
        ):
            return
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="settle_claw_execute_receipt_read", exc=exc)
        pass
    status_code, body, headers = _replay_unavailable_reply()
    try:
        await store.complete(
            uid,
            key,
            claim_id,
            status_code=status_code,
            headers=headers,
            body=body,
            ttl_seconds=_CLAW_EXECUTE_IDEMPOTENCY_TTL_SECONDS,
        )
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="settle_claw_execute_receipt_complete", exc=exc)
        pass


def _idempotent_claw_execute(handler: Any) -> Any:
    """Replay the first result for a repeated short-lived request key.

    The browser sends one random key per explicit execute click. A double
    submit, proxy retry, or duplicate event listener therefore reaches the
    P01/Engine boundary at most once while the key is retained. The key is
    scoped to the authenticated user. The in-flight set and short polling wait
    handle concurrent requests without an event-loop-bound asyncio.Lock: this
    Worker serves requests on separate loops, and the existing B66 turn guard
    uses the same in-isolate pattern. The cache is deliberately process-local;
    across worker processes the same rule is carried by the shared receipt
    row (#7543 S07): after the local checks the signed-in request claims the
    key in ``claw_execute_receipts``, stores its reply there when it ends,
    and a duplicate on another process waits for that reply the same bounded
    time before answering ``idempotency_in_progress``. A reply that cannot be
    stored leaves the key executed (``idempotency_replay_unavailable``), and a
    claim the store cannot take is answered ``idempotency_unavailable``
    without executing. Without that table or a database binding the
    behaviour is this cache alone.
    """

    @functools.wraps(handler)
    async def wrapped(request: Request) -> Response:
        raw_key = request.headers.get("idempotency-key")
        if raw_key is None:
            return await handler(request)
        key = raw_key.strip()
        if not _CLAW_EXECUTE_IDEMPOTENCY_KEY_RE.fullmatch(key):
            return _error(
                400,
                "invalid_idempotency_key",
                "Idempotency-Key 형식이 올바르지 않습니다.",
            )
        uid = current_user_id(request) if auth_ready(request) else None
        cache_key = f"{uid if uid is not None else 'anonymous'}:{key}"
        now = time.monotonic()
        _prune_claw_execute_idempotency(now)
        cached = _CLAW_EXECUTE_IDEMPOTENCY_CACHE.get(cache_key)
        if cached is not None and cached[0] > now:
            return _replay_claw_execute_response(cached)

        if cache_key in _CLAW_EXECUTE_IDEMPOTENCY_INFLIGHT:
            cached = await _wait_for_claw_execute_replay(cache_key)
            if cached is not None:
                return _replay_claw_execute_response(cached)
            return _error(
                503,
                "idempotency_in_progress",
                "같은 실행 요청이 처리 중입니다. 잠시 후 다시 시도해 주세요.",
            )
        _CLAW_EXECUTE_IDEMPOTENCY_INFLIGHT.add(cache_key)
        receipts: D1ClawExecuteReceiptStore | None = None
        claim_id: str | None = None
        renewal: asyncio.Task | None = None
        work: asyncio.Task | None = None
        entry: tuple[float, int, bytes, tuple[tuple[str, str], ...]] | None = None
        try:
            try:
                receipts, claim = await _claim_claw_execute_receipt(request, uid, key)
            except _ReceiptUnavailable:
                return _error(
                    503,
                    "idempotency_unavailable",
                    "실행 요청을 지금 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.",
                )
            if receipts is not None and claim is not None:
                if claim.status == RECEIPT_CLAIMED:
                    claim_id = claim.claim_id
                    renewal = asyncio.create_task(
                        _renew_claw_execute_claim(receipts, uid, key, claim_id)
                    )
                else:
                    # Another worker process owns this key: replay its reply,
                    # waiting for it the way an in-process duplicate waits.
                    reply = (
                        claim.reply
                        if claim.status == RECEIPT_DONE
                        else await _wait_for_claw_execute_receipt(receipts, uid, key)
                    )
                    if reply is None:
                        return _error(
                            503,
                            "idempotency_in_progress",
                            "같은 실행 요청이 처리 중입니다. 잠시 후 다시 시도해 주세요.",
                        )
                    replayed = (
                        time.monotonic() + reply.remaining_seconds,
                        reply.status_code,
                        reply.body,
                        reply.headers,
                    )
                    _remember_claw_execute_reply(cache_key, replayed)
                    return _replay_claw_execute_response(replayed)
            if renewal is None:
                response = await handler(request)
            else:
                work = asyncio.create_task(handler(request))
                done, _ = await asyncio.wait(
                    {work, renewal}, return_when=asyncio.FIRST_COMPLETED
                )
                if work not in done:
                    # The claim is no longer confirmed: stop this execute before
                    # another worker can claim the same key and run it again.
                    work.cancel()
                    await asyncio.gather(work, return_exceptions=True)
                    return _error(
                        503,
                        "idempotency_unavailable",
                        "실행 요청을 지금 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.",
                    )
                response = work.result()
            headers = tuple(
                (name, value)
                for name, value in response.headers.items()
                if name.lower() not in {"content-length", "transfer-encoding"}
            )
            entry = (
                time.monotonic() + _CLAW_EXECUTE_IDEMPOTENCY_TTL_SECONDS,
                response.status_code,
                bytes(response.body),
                headers,
            )
            _remember_claw_execute_reply(cache_key, entry)
            return response
        finally:
            if work is not None and not work.done():
                work.cancel()
                await asyncio.gather(work, return_exceptions=True)
            if renewal is not None:
                renewal.cancel()
                await asyncio.gather(renewal, return_exceptions=True)
            try:
                if receipts is not None and claim_id is not None:
                    # With a reply: publish it to the other processes. Without
                    # one (the handler raised): free the claim so a retry can
                    # execute.
                    await _settle_claw_execute_receipt(
                        receipts, uid, key, claim_id, entry
                    )
            finally:
                _CLAW_EXECUTE_IDEMPOTENCY_INFLIGHT.discard(cache_key)

    return wrapped


async def _claw_manual_intake_validate(request: Request) -> tuple[JSONResponse | None, dict[str, object]]:
    """입력 검증·등급·경로 구간."""
    if getattr(getattr(request.app.state, "settings", None), "runtime_mode", None) != "mock":
        uid = current_user_id(request) if auth_ready(request) else None
        if uid is None:
            return _error(401, "login_required", "Claw를 사용하려면 로그인이 필요합니다."), None
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        return _error(415, "unsupported_media_type", "JSON 요청만 허용됩니다."), None

    try:
        raw_body = await read_bounded_request_body(
            request,
            max_bytes=MAX_MANUAL_INTAKE_BODY_BYTES,
        )
    except RequestBodyTooLarge:
        return _error(413, "request_too_large", "요청 크기가 너무 큽니다."), None
    if not raw_body:
        return _error(400, "empty_request_body", "요청 본문이 비어 있습니다."), None

    try:
        data = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _error(400, "invalid_json", "유효한 JSON 형식이 아닙니다."), None

    if not isinstance(data, dict):
        return _error(400, "invalid_payload", "요청 데이터는 객체여야 합니다."), None

    content = data.get("content")
    if not isinstance(content, str) or not content.strip():
        return _error(400, "invalid_content", "요청 원문을 입력해 주세요."), None
    content_clean = content.strip()

    raw_channel = str(data.get("channel") or "other").strip().lower()
    channel = _CHANNEL_MAP.get(raw_channel)
    if channel is None:
        return _error(400, "invalid_channel", "지원되지 않는 채널입니다."), None

    raw_action = str(data.get("action") or "quote").strip().lower()
    action = _ACTION_MAP.get(raw_action)
    if action is None:
        return _error(400, "invalid_action", "지원되지 않는 작업입니다."), None

    # Manual intake is an executable P01/tool task. Use its canonical task
    # limit on the FULL prefixed task, rather than the retired 4k source limit.
    # Validate before quota/session/Engine dispatch; do not silently truncate.
    if len(_build_execute_task(action, content_clean)) > MAX_EXECUTABLE_TASK_CHARS:
        return _error(400, "content_too_long", "Executable manual request is too long."), None

    sender_hint: str | None = None
    if "sender_hint" in data and data["sender_hint"] is not None:
        raw_sender = str(data["sender_hint"]).strip()
        cap = await _manual_sender_cap(request)
        if cap is not None and len(raw_sender) > cap:
            return _error(400, "sender_hint_too_long", f"보낸 사람 또는 거래처는 {MAX_SENDER_CHARS}자 이하로 입력해 주세요."), None
        sender_hint = raw_sender or None

    raw_tier = data.get("tier", "free")
    # #5223: the grade is resolved by the ONE shared authority, exactly like the
    # composer lane. A lane with its own copy of the grade map refused a valid
    # administrator with ``422 invalid_tier`` (#5229).
    grade = resolve_claw_execution_grade(raw_tier)
    if grade is None:
        return _error(422, "invalid_tier", "지원하지 않는 AI 등급입니다."), None
    product_tier = grade.product_tier
    # The administrator lane is not a member grade: its identity answer stays
    # neutral instead of claiming the PLUS transport profile as a membership.
    identity_tier_id = None if grade.admin_lane else grade.tier_id
    if "tier" in data:
        tier_denial = await claw_execution_tier_denial(
            request, current_user_id(request) if auth_ready(request) else None, grade
        )
        if tier_denial is not None:
            return tier_denial, None
    # #4428: resolve the central per-grade route before quota/dispatch. An
    # absent row preserves the historical static declaration.
    from .central_model_route_runtime import resolve_claw_tier_model

    if grade.admin_lane:
        # The administrator lane selects the administrator grade's current
        # primary (#10261), following the model server's stored order.
        from . import tier_order_runtime

        await tier_order_runtime.refresh_from_request(request)
        claw_route = SimpleNamespace(
            ok=True,
            model_id=current_admin_model_id(),
            fallback_model_id=None,
            source="admin",
        )
    else:
        claw_route = await resolve_claw_tier_model(request, grade.tier_id)
    if not claw_route.ok or not claw_route.model_id:
        return _error(503, "tier_unavailable", "선택한 AI 등급은 현재 준비 중입니다. 다른 등급을 선택해 주세요."), None
    return None, {
        "data": data,
        "content_clean": content_clean,
        "channel": channel,
        "action": action,
        "sender_hint": sender_hint,
        "grade": grade,
        "product_tier": product_tier,
        "identity_tier_id": identity_tier_id,
        "claw_route": claw_route,
    }


async def _claw_manual_intake_prepare(request: Request, data: dict, channel: object, action: object, content_clean: str, sender_hint: object) -> tuple[JSONResponse | None, dict[str, object]]:
    """intake 조립·세션·산출물·어댑터·quota 구간."""
    try:
        intake_req = ManualIntakeRequest(
            request_id=f"exec_{uuid.uuid4().hex[:12]}",
            workspace_id="execute_ephemeral_workspace",
            channel=channel,
            action=action,
            raw_content=content_clean,
            sender_hint=sender_hint,
            requested_format="md",
        )
        router = ManualIntakeRouter()
        router.process(intake_req)
    except ContractError as exc:
        return _error(400, "contract_violation", str(exc)), None
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="claw_manual_intake_prepare", exc=exc)
        # Unexpected router/runtime details are never browser-facing. Contract
        # violations above remain specific; everything else is an internal
        # execution failure with bounded product copy.
        return _error(
            500,
            "intake_generation_failed",
            "요청 처리 준비 중 오류가 발생했습니다. 다시 시도해 주세요.",
        ), None

    # Canonical session reference (#2829): resolved through the conversation
    # authority itself, and it fails closed before quota, tenant, or dispatch.
    session_conversation_id, session_error = await _resolve_intake_session_reference(
        request, data
    )
    if session_error is not None:
        return session_error, None

    # Artifact-producing actions require canonical tenant + storage authority
    # before quota consumption or any P01/Engine/B14 dispatch (#2583).
    artifact_tenant_id: str | None = None
    artifact_owner_id: str | None = None
    artifact_store: Any = None
    if action in (ManualIntakeAction.QUOTE_DRAFT, ManualIntakeAction.ORDER_DRAFT):
        # #6323: the document records its owner, so the same resolution yields
        # both the tenant and the id the row is bound to.
        artifact_owner = await _resolve_canonical_owner(request)
        if artifact_owner is None:
            return _error(
                503,
                "workspace_scope_unavailable",
                "문서 저장 권한을 확인할 수 없습니다.",
            ), None
        artifact_owner_id, artifact_tenant_id = artifact_owner
        artifact_store = getattr(request.app.state, "workspace_document_store", None)
        if artifact_store is None:
            return _error(
                503,
                "workspace_storage_unavailable",
                "문서 저장소가 설정되지 않았습니다.",
            ), None

    # #3382: the adapter is read BEFORE the usage gate because the canonical
    # USER lane check (subject identity) must happen BEFORE quota consumption.
    # The usage gate is still applied before the actual P01 dispatch, so the
    # contract intent is preserved.
    adapter: P01CoreOrchestrationAdapter | None = getattr(
        request.app.state, "claw_p01_adapter", None
    )

    # #3382: the canonical USER subject is resolved BEFORE the usage gate so a
    # failed revalidation never consumes quota. The subject is derived
    # SERVER-SIDE from the signed Padiem session (current_user_id → current B54
    # canonical session → canonical sub_*) and travels only on the P01 wire.
    # Nothing about the subject, product user, tenant or workspace is read from
    # the request, and the value is never returned to the browser. When the
    # identity authority is not bound (legacy/test composition), the lane is
    # off and the old subjectless contract applies — the Engine admission
    # rejects the request with 503 entitlement_unavailable.
    subject_id: str | None = None
    if adapter is not None and getattr(
        adapter, "subject_identity_lane", False
    ) is True:
        from .b54_canonical_session import resolve_current_b54_canonical_session

        b54_session = await resolve_current_b54_canonical_session(request)
        if b54_session is None:
            return _error(
                403,
                "canonical_b54_session_unavailable",
                "인증된 Claw 실행 권한을 확인할 수 없습니다.",
            ), None
        subject_id = b54_session.auth_session.subject.subject_id

    denial = await _usage_gate_denial(request)
    if denial is not None:
        return denial, None

    if adapter is None:
        # No composed transport exists, so the consumed authorization is
        # provably un-dispatched: compensate the exact receipt (#2226).
        await _refund_active_reservation()
        # Public code stays the generic ``engine_not_configured`` for existing
        # clients; the bounded non-secret ``detail`` distinguishes why the
        # composition failed closed (#2413).
        return JSONResponse(
            {
                "ok": False,
                "error": {
                    "code": "engine_not_configured",
                    "message": "Engine 클라이언트가 설정되지 않았습니다.",
                    "detail": _safe_composition_diagnostic(request),
                },
            },
            status_code=503,
            headers=_NO_STORE_HEADERS,
        ), None
    return None, {
        "session_conversation_id": session_conversation_id,
        "artifact_tenant_id": artifact_tenant_id,
        "artifact_owner_id": artifact_owner_id,
        "artifact_store": artifact_store,
        "adapter": adapter,
        "subject_id": subject_id,
    }


@_idempotent_claw_execute
async def claw_manual_intake_execute(request: Request) -> JSONResponse:
    # Owner decision 2026-11-05: Claw execution is signed-in only. Refuse a
    # guest before the body is read, before quota, and before any P01/Engine
    # dispatch. The mock runtime is the network-free CI harness.
    validate_error, validated = await _claw_manual_intake_validate(request)
    if validate_error is not None:
        return validate_error
    data = validated["data"]
    content_clean = validated["content_clean"]
    channel = validated["channel"]
    action = validated["action"]
    sender_hint = validated["sender_hint"]
    grade = validated["grade"]
    product_tier = validated["product_tier"]
    identity_tier_id = validated["identity_tier_id"]
    claw_route = validated["claw_route"]

    prepare_error, prepared = await _claw_manual_intake_prepare(
        request, data, channel, action, content_clean, sender_hint)
    if prepare_error is not None:
        return prepare_error
    session_conversation_id = prepared["session_conversation_id"]
    artifact_tenant_id = prepared["artifact_tenant_id"]
    artifact_owner_id = prepared["artifact_owner_id"]
    artifact_store = prepared["artifact_store"]
    adapter = prepared["adapter"]
    subject_id = prepared["subject_id"]

    task_text = _build_execute_task(action, content_clean)
    run = create_claw_run("padiem-chat", task_text)
    await record_for_request(request, CLAW_RUN)

    try:
        outcome = await adapter.execute(
            run, product_tier=product_tier, subject_id=subject_id,
            central_route_model_id=claw_route.model_id,
            identity_tier_id=identity_tier_id,
        )
    except P01AdapterError as exc:
        # Canonical #830 invariant: refund only when B62 can prove the Engine
        # call was never dispatched. Dispatched/ambiguous failures stay counted.
        if exc.dispatch_class == P01DispatchClass.NOT_DISPATCHED:
            await _refund_active_reservation()
        else:
            _clear_reservation()
        return JSONResponse(
            {
                "ok": False,
                "error": {
                    "code": "engine_execution_failed",
                    "message": "Engine 실행에 실패했습니다.",
                    "detail": _safe_engine_failure_detail(exc),
                },
            },
            status_code=502,
            headers=_NO_STORE_HEADERS,
        )
    except Exception:
        _clear_reservation()
        return JSONResponse(
            {
                "ok": False,
                "error": {
                    "code": "engine_execution_failed",
                    "message": "Engine 실행에 실패했습니다.",
                    "detail": P01_FAILURE_DETAIL_UNKNOWN,
                },
            },
            status_code=502,
            headers=_NO_STORE_HEADERS,
        )
    _clear_reservation()

    # #2946: bounded WAITING_APPROVAL projection. The Engine-issued
    # continuation_ref is opaque and is echoed only as that identity; no
    # terminal success claim, no fabricated answer, no approval decision, and
    # no resume/cancel side effect on this route.
    if outcome.projection.status.value == "waiting_approval":
        waiting_ref = getattr(outcome, "continuation_ref", None)
        if not isinstance(waiting_ref, str) or not waiting_ref:
            return JSONResponse(
                {
                    "ok": False,
                    "error": {
                        "code": "engine_execution_failed",
                        "message": "Engine 실행이 완료되지 않았습니다.",
                        "detail": P01_FAILURE_DETAIL_CONTRACT,
                    },
                },
                status_code=502,
                headers=_NO_STORE_HEADERS,
            )
        waiting_title = (
            f"[{channel.value.upper()}] {action.value}: {sender_hint or '미지정'}"
        )
        waiting_result: dict[str, Any] = {
            "request_id": run.run_id,
            "channel": channel.value,
            "action": action.value,
            "title": waiting_title,
            "result_text": None,
            "status": "waiting_approval",
            "approval_required": True,
            "continuation_ref": waiting_ref,
            "p01_run_id": outcome.p01_run_id,
            "p01_event_count": outcome.p01_event_count,
            "direct_kakao_send": False,
            "direct_sms_send": False,
            "connector_required": False,
        }
        if session_conversation_id is not None:
            waiting_result["conversation_id"] = session_conversation_id
        history_failure = await _record_claw_run_history(
            request,
            run_id=run.run_id,
            channel=channel.value,
            action=action.value,
            title=waiting_title,
            status="waiting_approval",
            result_text=None,
            artifact=None,
            conversation_id=session_conversation_id,
        )
        if history_failure is not None:
            return history_failure
        # #2956: one owner-scoped durable approval handoff after canonical
        # history success. Server-derived owner/workspace only; the browser
        # never supplies resume authority fields.
        handoff_failure = await _record_claw_approval_handoff(
            request,
            run_id=run.run_id,
            continuation_ref=waiting_ref,
            pause_id=getattr(outcome, "pause_id", None),
            pause_expires_at=getattr(outcome, "pause_expires_at", None),
            trusted_request=getattr(outcome, "trusted_request", None),
            conversation_id=session_conversation_id,
            p01_run_id=getattr(outcome, "p01_run_id", None),
        )
        if handoff_failure is not None:
            return handoff_failure
        return JSONResponse(
            {"ok": True, "result": waiting_result},
            status_code=200,
            headers=_NO_STORE_HEADERS,
        )

    if outcome.projection.status.value != "completed" or not outcome.answer:
        return JSONResponse(
            {
                "ok": False,
                "error": {
                    "code": "engine_execution_failed",
                    "message": "Engine 실행이 완료되지 않았습니다.",
                    "detail": P01_FAILURE_DETAIL_CONTRACT,
                },
            },
            status_code=502,
            headers=_NO_STORE_HEADERS,
        )

    title = f"[{channel.value.upper()}] {action.value}: {sender_hint or '미지정'}"

    # Artifact authority was preflighted before quota/P01 dispatch above.
    artifact_descriptor: dict[str, Any] | None = None
    if artifact_tenant_id is not None and artifact_store is not None:
        try:
            artifact = build_document_artifact(
                document_type=action.value.replace("_draft", ""),
                file_format="docx",
                title=title,
                metadata_fields=[
                    ("채널", channel.value),
                    ("작업", action.value),
                    ("발신자", sender_hint or "미지정"),
                ],
                section_title=f"실행 결과 — {action.value}",
                body_text=outcome.answer or "",
                items=[],
                total="",
                markdown_fallback_text=outcome.answer or "",
            )
            metadata = await artifact_store.put_generated_docx(
                tenant_id=artifact_tenant_id,
                user_id=artifact_owner_id,
                filename=artifact.filename,
                body=artifact.content_bytes(),
            )
            artifact_descriptor = metadata.public_projection()
        except DocumentExportError:
            return _error(
                500,
                "artifact_generation_failed",
                "문서 아티팩트 생성에 실패했습니다.",
            )
        except Exception as exc:
            log_swallowed_failure(_logger, event="claw_routes", stage="manual_intake_execute_artifact", exc=exc)
            return _error(
                500,
                "artifact_storage_failed",
                "문서 저장에 실패했습니다.",
            )

    result: dict[str, Any] = {
        "request_id": run.run_id,
        "channel": channel.value,
        "action": action.value,
        "title": title,
        "result_text": outcome.answer,
        "status": outcome.projection.status.value,
        "p01_run_id": outcome.p01_run_id,
        "p01_event_count": outcome.p01_event_count,
        "direct_kakao_send": False,
        "direct_sms_send": False,
        "connector_required": False,
    }
    if artifact_descriptor is not None:
        result["artifact"] = artifact_descriptor
    if session_conversation_id is not None:
        # Bounded canonical session handle for UI session routing only; a
        # validated conversation id, never an internal storage row/user id.
        result["conversation_id"] = session_conversation_id

    history_failure = await _record_claw_run_history(
        request,
        run_id=run.run_id,
        channel=channel.value,
        action=action.value,
        title=title,
        status=outcome.projection.status.value,
        result_text=outcome.answer,
        artifact=artifact_descriptor,
        conversation_id=session_conversation_id,
    )
    if history_failure is not None:
        return history_failure

    return JSONResponse(
        {"ok": True, "result": result},
        status_code=200,
        headers=_NO_STORE_HEADERS,
    )


async def claw_manual_intake_artifact(request: Request) -> JSONResponse | Response:
    document_id = request.path_params.get("document_id", "")
    if not document_id or not re.match(r"^doc_[A-Za-z0-9]{32}$", document_id):
        return _error(400, "invalid_document_id", "잘못된 문서 ID입니다.")

    owner = await _resolve_canonical_owner(request)
    if owner is None:
        return _error(401, "workspace_scope_unavailable", "인증 세션이 필요합니다.")
    product_user_id, tenant_id = owner

    # Tenant equality alone let a company-mate open another user's document
    # bytes by id (#2952). Ownership is proven before any storage read.
    if not await _owns_generated_document(request, product_user_id, document_id):
        return _error(404, "artifact_not_found", "아티팩트를 찾을 수 없습니다.")

    workspace_store: Any = getattr(request.app.state, "workspace_document_store", None)
    if workspace_store is None:
        return _error(503, "workspace_storage_unavailable", "문서 저장소가 설정되지 않았습니다.")

    try:
        result = await workspace_store.get_for_tenant(
            tenant_id=tenant_id,
            document_id=document_id,
            user_id=product_user_id,
        )
    except WorkspaceStorageAccessError:
        # #2308: a canonical-tenant denial must be observationally identical to
        # a missing artifact. Returning 503 here disclosed that a foreign
        # document id exists; the same 404 body removes that oracle. The store
        # still raises (tenant enforcement unchanged) — only the projection is
        # normalized.
        return _error(404, "artifact_not_found", "아티팩트를 찾을 수 없습니다.")
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="manual_intake_artifact", exc=exc)
        return JSONResponse(
            {
                "ok": False,
                "error": {
                    "code": "workspace_document_read_failed",
                    "message": "문서 읽기 중 오류가 발생했습니다.",
                    "detail": _safe_workspace_read_failure_detail(exc),
                },
            },
            status_code=503,
            headers=_NO_STORE_HEADERS,
        )

    if result is None:
        return _error(404, "artifact_not_found", "아티팩트를 찾을 수 없습니다.")

    metadata, content = result
    import urllib.parse as _urllib_parse

    return Response(
        content,
        status_code=200,
        headers={
            "Content-Type": metadata.media_type,
            "Content-Disposition": f"attachment; filename*=UTF-8''{_urllib_parse.quote(metadata.filename)}",
            "Cache-Control": "no-store, max-age=0",
            "Content-Length": str(len(content)),
            "X-Content-Type-Options": "nosniff",
        },
    )


async def _record_claw_run_history(
    request: Request,
    *,
    run_id: str,
    channel: str,
    action: str,
    title: str,
    status: str,
    result_text: str | None,
    artifact: dict[str, Any] | None,
    conversation_id: str | None = None,
) -> JSONResponse | None:
    """Persist a bounded owner-scoped run history row (#2317, #2829).

    Fail-closed: a store that advertises ``record_claw_run`` but raises is a
    storage failure and returns a stable public-safe 503 so the caller never
    sees a success that silently dropped history. A store that does not
    implement the capability (a presence-only auth stub) is a no-op, and an
    anonymous run has no owner to record against, so both return ``None``.

    #2829 Phase B: the optional ``conversation_id`` is the already-validated
    canonical conversation handle from ``_resolve_intake_session_reference``.
    It is persisted only when the caller carried a reference that passed the
    existing canonical conversation authority; otherwise ``None`` keeps legacy
    rows at ``session: null``. No new session authority is created.
    """
    uid = current_user_id(request) if auth_ready(request) else None
    if uid is None:
        return None
    history_store = getattr(request.app.state, "history_store", None)
    record = getattr(history_store, "record_claw_run", None)
    if record is None:
        return None
    summary = result_text[:MAX_RUN_RESULT_SUMMARY_CHARS] if result_text else None
    try:
        outcome_record = record(
            user_id=uid,
            run_id=run_id,
            channel=channel,
            action=action,
            title=title,
            status=status,
            result_summary=summary,
            artifact_document_id=artifact.get("document_id") if artifact else None,
            artifact_filename=artifact.get("filename") if artifact else None,
            artifact_media_type=artifact.get("media_type") if artifact else None,
            conversation_id=conversation_id,
        )
        if inspect.isawaitable(outcome_record):
            await outcome_record
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="record_claw_run_history", exc=exc)
        return _error(503, "run_history_write_failed", "실행 이력 저장에 실패했습니다.")
    return None


async def _record_claw_approval_handoff(
    request: Request,
    *,
    run_id: str,
    continuation_ref: str,
    pause_id: Any,
    pause_expires_at: Any,
    trusted_request: Any,
    conversation_id: str | None = None,
    p01_run_id: Any = None,
) -> JSONResponse | None:
    """Persist one owner-scoped approval handoff after WAITING history success (#2956).

    Fail-closed: a store that advertises ``record_claw_approval_handoff`` but
    raises is a storage failure and returns a stable public-safe 503. A store
    that does not implement the capability (a presence-only auth stub) is a
    no-op, and an anonymous run has no owner to record against, so both return
    ``None``. Missing pause identity or an incomplete trusted request fails
    closed before any write so a half-formed handoff never reaches storage.
    """
    uid = current_user_id(request) if auth_ready(request) else None
    if uid is None:
        return None
    history_store = getattr(request.app.state, "history_store", None)
    record = getattr(history_store, "record_claw_approval_handoff", None)
    if record is None:
        return None
    if (
        not isinstance(continuation_ref, str)
        or not continuation_ref
        or not isinstance(pause_id, str)
        or not pause_id
        or not isinstance(pause_expires_at, str)
        or not pause_expires_at
        or not isinstance(trusted_request, dict)
        or not trusted_request
    ):
        return JSONResponse(
            {
                "ok": False,
                "error": {
                    "code": "engine_execution_failed",
                    "message": "Engine 실행이 완료되지 않았습니다.",
                    "detail": P01_FAILURE_DETAIL_CONTRACT,
                },
            },
            status_code=502,
            headers=_NO_STORE_HEADERS,
        )
    workspace_id: str | None = None
    try:
        workspace_id = await _resolve_memory_workspace(request, uid)
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="record_approval_handoff_workspace", exc=exc)
        return _error(503, "approval_handoff_write_failed", "승인 인계 저장에 실패했습니다.")
    try:
        outcome_record = record(
            user_id=uid,
            run_id=run_id,
            continuation_ref=continuation_ref,
            pause_id=pause_id,
            pause_expires_at=pause_expires_at,
            trusted_request=trusted_request,
            workspace_id=workspace_id,
            conversation_id=conversation_id,
            **({"p01_run_id": p01_run_id} if isinstance(p01_run_id, str) and p01_run_id else {}),
        )
        if inspect.isawaitable(outcome_record):
            await outcome_record
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="record_approval_handoff_record", exc=exc)
        return _error(503, "approval_handoff_write_failed", "승인 인계 저장에 실패했습니다.")
    return None


MAX_APPROVAL_DECISION_BODY_BYTES = 8 * 1024  # 8 KiB: two bounded fields only
_APPROVAL_DECISION_BODY_KEYS = frozenset({"run_id", "decision"})
_APPROVAL_NOT_AVAILABLE_MESSAGE = "승인 요청을 확인할 수 없습니다."

# #9663 3단계: an approval-completed manual-intake run produces the same
# stored document as the immediate execute lane, so the decision response
# and the run-history row carry the artifact reference. The decision is
# already consumed by the time the document is built, so a document failure
# never fails the response: result_text is returned with artifact_error
# instead, and one bounded log line records run id + error kind only.
_DECISION_ARTIFACT_ACTIONS = frozenset({
    ManualIntakeAction.QUOTE_DRAFT.value,
    ManualIntakeAction.ORDER_DRAFT.value,
})
_DECISION_ARTIFACT_ERROR = "document_unavailable"


def _decision_artifact_unavailable(run_id: str, kind: str) -> tuple[None, str]:
    _logger.warning(
        "claw approval artifact unavailable run_id=%s error=%s", run_id, kind
    )
    return None, _DECISION_ARTIFACT_ERROR


async def _build_decision_artifact(
    request: Request,
    *,
    user_id: str,
    run_id: str,
    result_text: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Build and store the result document for one approval-completed run.

    Channel/action/title come from the run-history row recorded while the
    run waited (the trusted resume request carries no intake fields),
    read through the owner's bounded recent-runs list — the same public
    projection the history screen consumes. Returns ``(descriptor, None)``
    on success, ``(None, None)`` when this run/store composition never
    produces decision artifacts (legacy doubles without a run list, a run
    outside the recent page, non-document actions), and
    ``(None, "document_unavailable")`` when a document-producing run could
    not build or store its document.
    """
    history_store = getattr(request.app.state, "history_store", None)
    lister = getattr(history_store, "list_recent_claw_runs", None)
    if not callable(lister):
        return None, None
    try:
        rows = lister(user_id)
        if inspect.isawaitable(rows):
            rows = await rows
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="build_decision_artifact_rows", exc=exc)
        return _decision_artifact_unavailable(run_id, type(exc).__name__)
    if not isinstance(rows, list):
        return None, None
    row = next(
        (
            candidate
            for candidate in rows
            if isinstance(candidate, dict) and candidate.get("run_id") == run_id
        ),
        None,
    )
    if row is None:
        return None, None
    action = row.get("action")
    if action not in _DECISION_ARTIFACT_ACTIONS:
        return None, None
    channel = row.get("channel")
    title = row.get("title")
    if not isinstance(channel, str) or not channel or not isinstance(title, str) or not title:
        return _decision_artifact_unavailable(run_id, "run_row_incomplete")
    # The waiting title is "[{CHANNEL}] {action}: {sender_hint or 미지정}".
    sender_hint = title.split(": ", 1)[1] if ": " in title else "미지정"
    owner = await _resolve_canonical_owner(request)
    if owner is None:
        return _decision_artifact_unavailable(run_id, "owner_unavailable")
    artifact_owner_id, artifact_tenant_id = owner
    artifact_store = getattr(request.app.state, "workspace_document_store", None)
    if artifact_store is None or not callable(
        getattr(artifact_store, "put_generated_docx", None)
    ):
        return _decision_artifact_unavailable(run_id, "store_unavailable")
    try:
        artifact = build_document_artifact(
            document_type=str(action).replace("_draft", ""),
            file_format="docx",
            title=title,
            metadata_fields=[
                ("채널", channel),
                ("작업", str(action)),
                ("발신자", sender_hint),
            ],
            section_title=f"실행 결과 — {action}",
            body_text=result_text,
            items=[],
            total="",
            markdown_fallback_text=result_text,
        )
        metadata = await artifact_store.put_generated_docx(
            tenant_id=artifact_tenant_id,
            user_id=artifact_owner_id,
            filename=artifact.filename,
            body=artifact.content_bytes(),
        )
        descriptor = metadata.public_projection()
        if not isinstance(descriptor, dict) or not isinstance(
            descriptor.get("document_id"), str
        ) or not descriptor.get("document_id"):
            raise ValueError("invalid artifact descriptor")
    except DocumentExportError as exc:
        return _decision_artifact_unavailable(run_id, type(exc).__name__)
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="build_decision_artifact_export", exc=exc)
        return _decision_artifact_unavailable(run_id, type(exc).__name__)
    return descriptor, None


async def claw_approval_decision(request: Request) -> JSONResponse:
    """Consume one authenticated owner approve/deny through the canonical lane (#2961).

    The caller supplies exactly ``run_id`` + ``decision``. Owner and workspace
    are server-derived from the existing B54/B62 session authority, the trusted
    P01 request comes only from the #2956 durable handoff, and the Engine stays
    the only approval verifier and continuation authority. A foreign, expired,
    consumed, or malformed handoff is one bounded non-disclosing result, and no
    Engine call is attempted until the stored context reconstructs cleanly.
    """
    content_type = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        return _error(415, "unsupported_media_type", "JSON 요청만 허용됩니다.")
    uid = current_user_id(request) if auth_ready(request) else None
    if uid is None:
        return _error(401, "unauthorized", "로그인이 필요합니다.")

    try:
        raw_body = await read_bounded_request_body(
            request,
            max_bytes=MAX_APPROVAL_DECISION_BODY_BYTES,
        )
    except RequestBodyTooLarge:
        return _error(413, "request_too_large", "요청 크기가 너무 큽니다.")
    if not raw_body:
        return _error(400, "empty_request_body", "요청 본문이 비어 있습니다.")
    try:
        data = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _error(400, "invalid_json", "유효한 JSON 형식이 아닙니다.")
    if not isinstance(data, dict):
        return _error(400, "invalid_payload", "요청 데이터는 객체여야 합니다.")
    # Caller authority is exactly two fields. Anything else — a continuation_ref,
    # pause/app/session/trace/workspace/model/tool value, or a decision-evidence
    # field — is refused rather than merged, so it can never become authority.
    if set(data) - _APPROVAL_DECISION_BODY_KEYS:
        return _error(
            400,
            "unexpected_approval_authority_field",
            "승인 요청에 허용되지 않는 필드가 있습니다.",
        )
    run_id = data.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip() or len(run_id.strip()) > 128:
        return _error(400, "invalid_run_id", "run_id가 올바르지 않습니다.")
    run_id = run_id.strip()
    decision = data.get("decision")
    if not isinstance(decision, str) or decision not in OWNER_APPROVAL_DECISIONS:
        return _error(422, "invalid_approval_decision", "승인 결정이 올바르지 않습니다.")

    history_store = getattr(request.app.state, "history_store", None)
    load = getattr(history_store, "load_claw_approval_handoff", None)
    if load is None:
        return _error(503, "approval_handoff_unavailable", _APPROVAL_NOT_AVAILABLE_MESSAGE)
    try:
        workspace_id = await _resolve_memory_workspace(request, uid)
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="approval_decision_workspace", exc=exc)
        return _error(503, "approval_handoff_unavailable", _APPROVAL_NOT_AVAILABLE_MESSAGE)
    try:
        handoff = load(user_id=uid, run_id=run_id, workspace_id=workspace_id)
        if inspect.isawaitable(handoff):
            handoff = await handoff
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="approval_decision_load", exc=exc)
        return _error(503, "approval_handoff_unavailable", _APPROVAL_NOT_AVAILABLE_MESSAGE)
    if not isinstance(handoff, dict):
        return _error(404, "approval_not_available", _APPROVAL_NOT_AVAILABLE_MESSAGE)

    try:
        trusted = reconstruct_trusted_resume_request(
            trusted_request=handoff.get("trusted_request"),
            run_id=run_id,
            p01_run_id=handoff.get("p01_run_id"),
        )
        submission = build_first_party_decision_submission(
            pause_id=handoff.get("pause_id"),
            decision=decision,
            owner_id=uid,
        )
    except P01AdapterError:
        return _error(
            409,
            "approval_handoff_unusable",
            "승인 컨텍스트를 안전하게 복원할 수 없습니다.",
        )

    continuation_client = getattr(request.app.state, "claw_p01_continuation_client", None)
    if continuation_client is None:
        return JSONResponse(
            {
                "ok": False,
                "error": {
                    "code": "engine_not_configured",
                    "message": "Engine 클라이언트가 설정되지 않았습니다.",
                    "detail": _safe_composition_diagnostic(request),
                },
            },
            status_code=503,
            headers=_NO_STORE_HEADERS,
        )

    # Cross-Worker single-winner CAS before the first possible Engine side effect.
    # A stale preflight read never authorizes a second physical continuation.
    claim = getattr(history_store, "claim_claw_approval_handoff", None)
    release = getattr(history_store, "release_claw_approval_claim", None)
    finalize = getattr(history_store, "finalize_claw_approval_claim", None)
    if not all(callable(method) for method in (claim, release, finalize)):
        return _error(503, "approval_handoff_unavailable", _APPROVAL_NOT_AVAILABLE_MESSAGE)
    try:
        claim_token = claim(
            user_id=uid, run_id=run_id, workspace_id=workspace_id,
            continuation_ref=str(handoff.get("continuation_ref") or ""),
            pause_id=str(handoff.get("pause_id") or ""),
            trusted_request_fingerprint=str(handoff.get("trusted_request_fingerprint") or ""),
        )
        if inspect.isawaitable(claim_token):
            claim_token = await claim_token
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="approval_decision_claim", exc=exc)
        return _error(503, "approval_handoff_unavailable", _APPROVAL_NOT_AVAILABLE_MESSAGE)
    if not isinstance(claim_token, str) or not claim_token.startswith("decision_claim:"):
        return _error(409, "approval_decision_in_progress", _APPROVAL_NOT_AVAILABLE_MESSAGE)

    try:
        outcome = await P01ApprovalContinuationService(continuation_client).decide(
            run_id=run_id,
            continuation_ref=str(handoff.get("continuation_ref") or ""),
            request=trusted,
            submission=submission,
        )
    except P01AdapterError as exc:
        if exc.dispatch_class == P01DispatchClass.NOT_DISPATCHED:
            # Engine proved no dispatch: only the matching in-flight token may
            # release the row for a genuine user retry (never for timeouts).
            try:
                released = release(user_id=uid, run_id=run_id,
                                   workspace_id=workspace_id, claim_token=claim_token)
                if inspect.isawaitable(released):
                    released = await released
            except Exception:
                released = False
            if released is not True:
                return _error(503, "approval_handoff_unavailable", _APPROVAL_NOT_AVAILABLE_MESSAGE)
            return _error(
                409,
                "approval_decision_rejected",
                "승인 결정을 처리하지 못했습니다. 다시 시도해 주세요.",
            )
        return _error_with_detail(
            502,
            "engine_execution_failed",
            "Engine 승인 처리에 실패했습니다.",
            _safe_engine_failure_detail(exc),
        )
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="approval_decision_engine", exc=exc)
        return _error(502, "engine_execution_failed", "Engine 승인 처리에 실패했습니다.")

    # Engine returned a proven canonical outcome. Only this exact winning
    # pre-dispatch claim may be finalized; unknown outcomes remain claimed.
    try:
        consumed = finalize(user_id=uid, run_id=run_id,
                            workspace_id=workspace_id, claim_token=claim_token)
        if inspect.isawaitable(consumed):
            consumed = await consumed
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="approval_decision_consume", exc=exc)
        return _error(503, "approval_handoff_unavailable", "승인 상태를 저장하지 못했습니다.")
    if consumed is not True:
        return _error(503, "approval_handoff_unavailable", "승인 상태를 저장하지 못했습니다.")

    status = outcome.projection.status.value
    if outcome.next_continuation_ref is not None:
        handoff_failure = await _record_claw_approval_handoff(
            request,
            run_id=run_id,
            continuation_ref=outcome.next_continuation_ref,
            pause_id=outcome.next_pause_id,
            pause_expires_at=outcome.next_pause_expires_at,
            trusted_request=(
                dict(outcome.next_trusted_request)
                if outcome.next_trusted_request is not None
                else None
            ),
            conversation_id=handoff.get("conversation_id"),
            p01_run_id=outcome.next_p01_run_id,
        )
        if handoff_failure is not None:
            return handoff_failure

    result_text = outcome.answer
    if result_text is None and status == "cancelled":
        result_text = "승인이 거절되었습니다."
    # #9663 3단계: only an approval-completed run builds its document here;
    # deny/cancelled and re-waiting outcomes carry no artifact. A document
    # failure keeps result_text and reports artifact_error instead.
    artifact_descriptor: dict[str, Any] | None = None
    artifact_error: str | None = None
    if status == "completed" and isinstance(result_text, str) and result_text:
        artifact_descriptor, artifact_error = await _build_decision_artifact(
            request, user_id=uid, run_id=run_id, result_text=result_text,
        )
    update = getattr(history_store, "update_claw_run_status", None)
    if update is not None:
        try:
            update_kwargs: dict[str, Any] = {
                "user_id": uid,
                "run_id": run_id,
                "status": status,
                "result_summary": result_text,
            }
            if artifact_descriptor is not None:
                update_kwargs["artifact_document_id"] = artifact_descriptor.get("document_id")
                update_kwargs["artifact_filename"] = artifact_descriptor.get("filename")
                update_kwargs["artifact_media_type"] = artifact_descriptor.get("media_type")
            updated = update(**update_kwargs)
            if inspect.isawaitable(updated):
                updated = await updated
        except Exception as exc:
            log_swallowed_failure(_logger, event="claw_routes", stage="approval_decision_update_history", exc=exc)
            return _error(503, "run_history_write_failed", "실행 이력 저장에 실패했습니다.")
        if updated is False:
            return _error(404, "approval_not_available", _APPROVAL_NOT_AVAILABLE_MESSAGE)

    result: dict[str, Any] = {
        "run_id": run_id,
        "status": status,
        "approval_required": status == "waiting_approval",
        "result_text": result_text,
    }
    if outcome.next_continuation_ref is not None:
        result["continuation_ref"] = outcome.next_continuation_ref
    if artifact_descriptor is not None:
        result["artifact"] = artifact_descriptor
    elif artifact_error is not None:
        result["artifact_error"] = artifact_error
    conversation_id = handoff.get("conversation_id")
    if isinstance(conversation_id, str) and conversation_id:
        result["conversation_id"] = conversation_id
    return JSONResponse({"ok": True, "result": result}, status_code=200, headers=_NO_STORE_HEADERS)


def _is_resolvable_claw_run_id(run_id: object) -> bool:
    """#5015 — the run ids this route may resolve.

    The legacy Claw run grammar stays exactly as it was, and the canonical
    Chat PC run id (``chat_pcq_`` plus 32 lowercase hex) is accepted through
    the shared canonical id validator, so a run is addressable by its own id
    without widening the accepted pattern. The owner check below is unchanged:
    a run that is not this session's is simply not found.
    """

    if not isinstance(run_id, str) or not run_id:
        return False
    if re.fullmatch(r"run_[a-zA-Z0-9]{12,80}", run_id):
        return True
    try:
        validate_chat_pc_run_id(run_id)
    except ValueError:
        return False
    return True


async def claw_pending_result(request: Request) -> JSONResponse:
    """Only one session-owned pending run; never enumerate runs or dispatch PC."""
    uid = current_user_id(request) if auth_ready(request) else None
    if not uid:
        return _error(401, "unauthorized", "Authentication required")
    run_id = request.path_params.get("run_id", "")
    if not _is_resolvable_claw_run_id(run_id):
        return _error(404, "run_not_found", "Run not found")
    history = getattr(request.app.state, "history_store", None)
    if history is None:
        return _error(503, "run_history_unavailable", "Run history unavailable")
    try:
        asked_id = run_id
        run_id, row = await run_now(history, uid=uid, run_id=run_id, row=await history.get_claw_run(uid, run_id))
        if not isinstance(row, dict) or not row.get("conversation_id"):
            return _error(404, "run_not_found", "Run not found")
        cid = row["conversation_id"]
        status = row.get("status")
        if status in ("pending", "running"):
            await _reconcile_local_runner_runs(request, uid, [row])
            row = await history.get_claw_run(uid, run_id)
            status = row.get("status")
        # The existing queue has a hard dispatch expiry and a no_reply
        # settlement for claims that cannot be redelivered. Neither by itself
        # changes the Chat run-history row. On an owner-scoped result read,
        # project those facts as *unconfirmed*, never as a final PC failure:
        # a late verified completion may still arrive.
        uncertainty = None
        if status in ("pending", "running") and not answer_coming(row) and row.get("action") in (
            "pc_drive_query", "pc_files_query", "pc_browser_query",
        ):
            queue_state_reader = getattr(history, "get_oracle_mesh_run_open_state", None)
            if callable(queue_state_reader):
                try:
                    queue_state = await queue_state_reader(user_id=uid, run_id=run_id)
                except Exception:
                    queue_state = None
                if isinstance(queue_state, dict) and queue_state.get(
                    "result_unconfirmed_reason"
                ) in ("pc_dispatch_expired", "pc_result_unconfirmed"):
                    uncertainty = queue_state["result_unconfirmed_reason"]
        if status in ("pending", "running"):
            from .history_pc_run_state import settle_open_pc_run

            closed_status = await settle_open_pc_run(history, user_id=uid, run_id=run_id)
            if closed_status is not None:
                fresh = await history.get_claw_run(uid, run_id)
                if isinstance(fresh, dict):
                    row = fresh
                status = (
                    "result_unconfirmed"
                    if (uncertainty is not None and closed_status == "failed"
                        and row.get("result_summary") != "pc_read_failed")
                    else closed_status
                )
            elif uncertainty is not None:
                status = "result_unconfirmed"
        reader = run_result_reader(history, language=request_language(request))
        if status == "waiting_approval" and callable(reader):
            # A question to the member is this turn's answer, however late it came.
            asked = await reader(uid, run_id, cid)
            if isinstance(asked, dict) and not asked.get("unfinished"):
                status = "completed"
        result = {"run_id": asked_id, "conversation_id": cid, "status": status}
        if uncertainty is not None:
            result["reason"] = uncertainty
        if status == "failed" and row.get("result_summary") == "pc_result_window_expired":
            result["reason"] = "pc_result_window_expired"
        elif (status == "failed" and row.get("action") == "pc_files_query"
              and row.get("result_summary") == "pc_read_failed"):
            result["reason"] = "pc_read_failed"
        notice_reader = getattr(history, "get_pc_run_scope_notice", None)
        if callable(notice_reader):
            try:
                notice = await notice_reader(user_id=uid, run_id=run_id)
            except Exception:
                notice = None
            if isinstance(notice, str) and notice:
                # #5573: the pinned scope is a separate notice, never an answer.
                result["scope_notice"] = shown_notice(request, notice)
        if status in ("pending", "running"):
            # #9124: a run waiting for its PC tells its card where it stands in the line.
            waiting = await run_queue_block(history, user_id=uid, run_id=run_id)
            if waiting is not None:
                result["queue"] = waiting
        if status == "completed":
            # #5015: the owner's stored completion record and the actual
            # assistant message are compared inside the owner's run and
            # conversation scope. A model reply is reported as a model reply;
            # it is never presented as a verified PC execution result, and an
            # unverified run keeps the truthful unavailable state.
            resolved: object = None
            if callable(reader):
                resolved = await reader(uid, run_id, cid)
            else:
                legacy = getattr(history, "get_claw_run_result_message", None)
                if callable(legacy):
                    answer = await legacy(uid, run_id, cid)
                    if isinstance(answer, str) and answer:
                        resolved = {"answer": answer, "answer_source": "pc_command_result"}
            if not isinstance(resolved, dict) or not isinstance(resolved.get("answer"), str) \
                    or not resolved["answer"]:
                return _error(503, "run_result_unavailable", "Result unavailable")
            source = resolved.get("answer_source")
            result["answer"] = resolved["answer"]
            if resolved.get("unfinished"):
                result["status"] = "failed"  # the commands ended, the question was not answered
            result["answer_source"] = (
                source if source in ("pc_command_result", "model_reply") else "unknown"
            )
        elif status == "failed":
            # A failed PC turn can still carry its verified receipt body in the
            # run's own conversation message (for example not_executed). Show
            # that receipt instead of leaving only a bare failure; a missing
            # read never turns the failure into a 503.
            resolved = None
            if callable(reader):
                try:
                    resolved = await reader(uid, run_id, cid)
                except Exception:
                    resolved = None
            if (isinstance(resolved, dict)
                    and isinstance(resolved.get("answer"), str) and resolved["answer"]
                    and resolved.get("answer_source") == "pc_command_result"):
                result["answer"] = resolved["answer"]
                result["answer_source"] = "pc_command_result"
        return JSONResponse({"ok": True, "result": result},
                            headers=_NO_STORE_HEADERS)
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="pending_result_read", exc=exc)
        return _error(503, "run_result_unavailable", "Result unavailable")


async def claw_runs_history(request: Request) -> JSONResponse:
    """Owner-scoped bounded recent run history (#2317).

    Identity is server-derived only; a caller can never list another owner's
    runs because every read is filtered by the session user id, and a
    non-owner ``run_id`` is not distinguishable from a missing one.

    ``conversation_id`` and ``unfinished=1`` narrow the read to one
    conversation's runs and to runs that have not ended. Either may be given
    alone. A narrowed read without ``limit`` is one page; a call that names
    neither keeps its grade's list bound.
    """
    uid = current_user_id(request) if auth_ready(request) else None
    if uid is None:
        return _error(401, "unauthorized", "인증이 필요합니다.")

    history_store = getattr(request.app.state, "history_store", None)
    list_runs = getattr(history_store, "list_recent_claw_runs", None)
    if list_runs is None:
        return _error(503, "run_history_unavailable", "실행 이력을 사용할 수 없습니다.")

    raw_threads = request.query_params.get("claw_threads")
    if raw_threads is not None:
        return await _claw_thread_runs(request, uid, history_store, raw_threads)

    raw_limit = request.query_params.get("limit")
    try:
        limit = None if raw_limit is None else int(raw_limit)
    except (TypeError, ValueError):
        return _error(400, "invalid_limit", "limit 는 정수여야 합니다.")
    if limit is not None and limit < 1:
        return _error(400, "invalid_limit", "limit 는 1 이상이어야 합니다.")

    # A screen that needs one conversation's runs, or only the unfinished ones,
    # names that here instead of reading the owner's whole history and picking
    # from it. A call that names neither is the list it always was.
    narrowed: dict[str, Any] = {}
    raw_conversation = request.query_params.get("conversation_id")
    if raw_conversation is not None:
        try:
            conversation_id = validate_conversation_id(raw_conversation)
        except ValueError:
            conversation_id = None
        if conversation_id is None:
            return _error(400, "invalid_conversation_id", "conversation_id 형식이 올바르지 않습니다.")
        narrowed["conversation_id"] = conversation_id
    raw_unfinished = request.query_params.get("unfinished")
    if raw_unfinished is not None:
        if raw_unfinished != "1":
            return _error(400, "invalid_unfinished", "unfinished 는 1 이어야 합니다.")
        narrowed["unfinished"] = True
    if narrowed and limit is None:
        # The server owns the page size: a narrowed read is one page for every
        # grade, and ``has_more`` says when there is another.
        limit = MAX_CLAW_RUNS

    try:
        # Read one additional row to prove whether the current page has more.
        # The store applies member/admin limits before D1; no client role flag.
        runs = list_runs(uid, limit + 1 if limit is not None else None, **narrowed)
        if inspect.isawaitable(runs):
            runs = await runs
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="runs_history_list", exc=exc)
        return _error(503, "run_history_read_failed", "실행 이력 읽기에 실패했습니다.")
    if not isinstance(runs, list):
        return _error(503, "run_history_read_failed", "실행 이력 읽기에 실패했습니다.")
    has_more = limit is not None and len(runs) > limit
    if limit is not None:
        runs = runs[:limit]

    # #3139: opening the run history IS the product call site for the Local
    # Runner return leg. Each of the owner's own runs is reconciled against the
    # canonical broker here, so a result that became terminal while the user was
    # away lands in the conversation that started it — without the user doing
    # anything and without any caller choosing a destination.
    await _reconcile_local_runner_runs(request, uid, runs)

    from .history_pc_run_state import settle_open_pc_run
    from .pc_dispatch_ttl import answer_window_ended

    for run in runs:
        if not isinstance(run, dict) or run.get("status") not in ("pending", "running"):
            continue
        run_id = run.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            continue
        # A run whose answer window is still open is working, not ended: the
        # queue is not asked about it and the listed row is left as it is.
        if not answer_window_ended(run):
            continue
        closed = await settle_open_pc_run(
            history_store, user_id=uid, run_id=run_id, run_row=run,
        )
        if closed is not None:
            run["status"] = closed

    return JSONResponse({"ok": True, "runs": runs, "has_more": has_more}, status_code=200, headers=_NO_STORE_HEADERS)


async def _claw_thread_runs(request: Request, uid: str, history_store: Any, raw: str) -> JSONResponse:
    """Which of the named conversations are Claw threads: one read for all of them.

    ``claw_threads`` is a comma-separated list of the owner's conversation ids —
    the ones the sidebar has drawn. The answer holds, for each that is a Claw
    thread, the newest run that makes it one, in the usual run shape. It is its
    own question, so it takes no other argument.
    """
    read = getattr(history_store, "list_claw_thread_runs", None)
    if read is None:
        return _error(503, "run_history_unavailable", "실행 이력을 사용할 수 없습니다.")
    if any(name in request.query_params for name in ("limit", "conversation_id", "unfinished")):
        return _error(400, "invalid_claw_threads", "claw_threads 는 다른 인자와 함께 쓸 수 없습니다.")
    conversation_ids: list[str] = []
    for part in raw.split(","):
        try:
            conversation_id = validate_conversation_id(part)
        except ValueError:
            conversation_id = None
        if conversation_id is None:
            return _error(400, "invalid_claw_threads", "claw_threads 형식이 올바르지 않습니다.")
        if conversation_id not in conversation_ids:
            conversation_ids.append(conversation_id)
    if len(conversation_ids) > CONVERSATION_PAGE_MAX:
        return _error(400, "invalid_claw_threads", "claw_threads 는 한 번에 50개까지입니다.")
    try:
        runs = read(uid, conversation_ids)
        if inspect.isawaitable(runs):
            runs = await runs
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="claw_thread_runs", exc=exc)
        return _error(503, "run_history_read_failed", "실행 이력 읽기에 실패했습니다.")
    if not isinstance(runs, list):
        return _error(503, "run_history_read_failed", "실행 이력 읽기에 실패했습니다.")
    return JSONResponse({"ok": True, "runs": runs, "has_more": False}, status_code=200,
                        headers=_NO_STORE_HEADERS)


async def _reconcile_local_runner_runs(request: Request, uid: str, runs: list) -> None:
    """Project terminal Local Runner results into their own conversations.

    Fail-closed and side-effect-free from the caller's perspective: a missing or
    unconfigured source, or any single refusal, leaves the run history exactly as
    it was. The projection itself is idempotent, so this may run on every load.
    """

    source = getattr(request.app.state, "local_task_result_source", None)
    project = getattr(source, "project_local_runner_result", None)
    if project is None or getattr(source, "configured", True) is False:
        return
    for run in runs:
        if not isinstance(run, dict):
            continue
        run_id = run.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            continue
        try:
            projected = project(owner_id=uid, run_id=run_id)
            if inspect.isawaitable(projected):
                await projected
        except Exception as exc:
            log_swallowed_failure(_logger, event="claw_routes", stage="reconcile_local_runner_runs", exc=exc)
            # A single refused reconciliation must never break the history read.
            continue


def _build_execute_task(action: ManualIntakeAction, content: str) -> str:
    action_prompts: dict[ManualIntakeAction, str] = {
        ManualIntakeAction.QUOTE_DRAFT: f"다음 요청에 대한 견적서 초안을 작성하세요.\n\n{content}",
        ManualIntakeAction.ORDER_DRAFT: f"다음 요청에 대한 발주서 초안을 작성하세요.\n\n{content}",
        ManualIntakeAction.REPLY_DRAFT: f"다음 요청에 대한 답장을 작성하세요.\n\n{content}",
        ManualIntakeAction.SUMMARIZE_REQUEST: f"다음 요청을 요약하세요.\n\n{content}",
        ManualIntakeAction.EXTRACT_CANDIDATES: f"다음 요청에서 후보 정보를 추출하세요.\n\n{content}",
    }
    return action_prompts.get(action, content)


# ── #2812 deterministic supplier quote comparison + draft-only negotiation ───

_QUOTE_COMPARE_ARTIFACT_FORMATS = frozenset({"docx"})


async def claw_manual_intake_quote_compare(request: Request) -> JSONResponse:
    """Compare captured supplier quotes with the existing Claw Ops engine (#2812).

    This route closes the product-wiring gap found in the Claw Ops audit: the
    deterministic ``SupplierComparisonEngine`` already existed with no HTTP
    surface. Authority stays where it already is — the engine decides price,
    delivery and payment-terms ranking, and the negotiation target is bounded by
    another captured quote. Nothing here reaches a model, provider, quota
    reservation or outbound connector, and the comparison itself persists nothing:

    - no ``claw_p01_adapter`` / ``create_claw_run`` / Engine / B14 dispatch, and
      deliberately no usage-gate call because nothing is dispatched;
    - storing the result is opt-in. With no ``artifact`` field the route writes
      nothing at all; with ``artifact="docx"`` the route answers with the
      document bytes themselves (``Content-Type`` / ``Content-Disposition`` of
      the generated DOCX) and still writes nothing: the generated-document
      store, D1 metadata and R2 are never touched, so no stored object exists
      that another member of the same company could open by id (#2952
      follow-up). The filename rule is the one ``build_document_artifact``
      already produces. No new table, no migration and no Claw Ops ledger
      write, and the comparison itself stays unpersisted;
    - a value the caller did not capture stays ``null`` plus an engine
      ``unknown_fields`` entry; the flow never fills a price, date or term in.

    Malformed, empty and over-bound input fails closed with the flow's own
    bounded code vocabulary.
    """
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        return _error(415, "unsupported_media_type", "JSON 요청만 허용됩니다.")

    try:
        raw_body = await read_bounded_request_body(
            request,
            max_bytes=MAX_MANUAL_INTAKE_BODY_BYTES,
        )
    except RequestBodyTooLarge:
        return _error(413, "request_too_large", "요청 크기가 너무 큽니다.")
    if not raw_body:
        return _error(400, "empty_request_body", "요청 본문이 비어 있습니다.")

    try:
        data = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _error(400, "invalid_json", "유효한 JSON 형식이 아닙니다.")

    if not isinstance(data, dict):
        return _error(400, "invalid_payload", "요청 데이터는 객체여야 합니다.")

    raw_artifact = data.get("artifact")
    artifact_format: str | None = None
    if raw_artifact not in (None, False, ""):
        if not isinstance(raw_artifact, str) or raw_artifact.strip().lower() not in (
            _QUOTE_COMPARE_ARTIFACT_FORMATS
        ):
            return _error(400, "invalid_artifact_format", "저장 가능한 비교 문서 형식은 DOCX 입니다.")
        artifact_format = raw_artifact.strip().lower()

    try:
        outcome = compare_supplier_quotes(data)
    except OpsQuoteCompareFlowError as exc:
        return _error(400, exc.error_code, exc.public_message)
    except ContractError:
        return _error(400, "contract_violation", "견적 입력을 비교할 수 없습니다.")
    except Exception as exc:
        log_swallowed_failure(_logger, event="claw_routes", stage="manual_intake_quote_compare", exc=exc)
        return _error(500, "quote_compare_failed", "견적 비교에 실패했습니다.")

    comparison = outcome.safe_dict()
    projection = {"ok": True, "comparison": comparison}

    if artifact_format is not None:
        # #2952 follow-up: a comparison document is returned as these response
        # bytes and is never persisted. Nothing reaches the generated-document
        # store, so there is no stored object a company-mate could open by id,
        # and no run/ledger row is minted for it.
        try:
            document_text = build_comparison_document(outcome)
            artifact = build_document_artifact(
                document_type=COMPARISON_DOCUMENT_TYPE,
                file_format=artifact_format,
                title=outcome.document_title(),
                metadata_fields=[
                    ("비교 모드", comparison["mode"]),
                    (
                        "가중치",
                        "가격 {price} / 납기 {delivery} / 결제조건 {cashflow}".format(
                            **comparison["weights"]
                        ),
                    ),
                    ("통화", comparison["currency"]),
                    ("비교 공급업체 수", str(comparison["supplier_count"])),
                    ("추천 공급업체", comparison["recommended_supplier_label"]),
                    ("협상 초안", "작성됨 (DRAFT ONLY)" if comparison["negotiation"] else "미작성"),
                ],
                section_title="공급업체 견적 비교",
                body_text=document_text,
                items=outcome.document_table(),
                total=outcome.document_total(),
                markdown_fallback_text=document_text,
            )
            content = artifact.content_bytes()
        except DocumentExportError:
            return _error(500, "artifact_generation_failed", "문서 아티팩트 생성에 실패했습니다.")

        import urllib.parse as _urllib_parse

        return Response(
            content,
            status_code=200,
            media_type=artifact.media_type,
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''"
                + _urllib_parse.quote(artifact.filename, safe=""),
                "Cache-Control": "no-store, max-age=0",
                "Pragma": "no-cache",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "Content-Length": str(len(content)),
            },
        )

    return JSONResponse(projection, status_code=200, headers=_NO_STORE_HEADERS)
