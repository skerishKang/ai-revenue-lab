"""Cloudflare Worker entrypoint with identity-bound Engine composition.

All existing transport/auth/streaming behavior remains in ``worker.py``. This
canonical composition root adds the E5 trusted multimodal reference route and
the E5B trusted document context route while preserving the explicit named
service bundle introduced by #1792. Both routes are source-wired but remain
fail-closed until their trusted resolver/evidence authorities are injected by
a later Production activation gate.
"""

from __future__ import annotations

from app.pc_tools_turn import CatalogToolCapabilities

import asyncio
import inspect
import logging

from typing import Any, Mapping
from urllib.parse import urlparse

from padiem_ai_core import (
    B14ExecutionClient,
    B14StreamingClient,
    ExecutionRuntime,
    StreamingExecutionRuntime,
)
from padiem_ai_core.grounding_runtime import GroundedResearchRuntime
from padiem_ai_core.multimodal_execution_runtime import (
    MultimodalExecutionRuntime,
    MultimodalStreamingExecutionRuntime,
)
from padiem_ai_core.web_runtime import create_web_provider
from workers import Request

import worker as legacy_worker
from app.agent_preview_authority import (
    build_preview_agent_lane,
    preview_capability_overrides,
)
from app.agent_skill_service import AgentSkillEngineService
from app.agent_skill_authority import build_agent_skill_binding_resolver
from app.agent_durable_d1 import D1AgentRunLedger
from app.capability_manifest import set_posture_overrides
from app.approval_verifier import AuthenticatedFirstPartyApprovalDecisionVerifier
from app.approval_smoke_binding import with_approval_smoke_binding
from app.hark_office_p01_tool_binding import with_hark_office_p01_tool_binding
from app.web_xlsx_p01_tool_binding import with_web_xlsx_p01_tool_binding
from app.web_xlsx_p01_trusted_scope_d1 import D1WebXlsxTrustedScopeResolver
from app.web_xlsx_tool_pending_d1 import D1WebXlsxToolPendingStore
from app.web_xlsx_p01_owner_approval_d1 import D1WebXlsxOwnerApprovalGrant
from app.web_xlsx_quote_write_tool_binding import with_web_quote_write_tool_binding
from app.web_xlsx_quote_write_scope_d1 import D1WebQuoteWriteScopeResolver
from app.web_xlsx_quote_write_tool_pending_d1 import D1WebQuoteWriteToolPendingStore
from app.web_xlsx_dual_tool_pending_d1 import DualWebXlsxToolPendingStore
from app.web_xlsx_quote_write_owner_approval_d1 import D1WebQuoteOwnerWriteApprovalGrant
from app.attachment_byte_store import CloudflareD1ImageByteStore, ScopedImageByteStore
from app.attachment_admission_service import (
    ATTACHMENT_ADMISSION_PATH,
    MAX_ADMISSION_REQUEST_BODY_BYTES,
    AttachmentAdmissionEngineService,
)
from app.auth_session_scope_authority import AuthSessionScopeAuthority
from app.cloudflare_request_body import (
    RequestBodyReadError,
    RequestBodyTooLarge,
    read_bounded_worker_request_body,
)
from app.cloudflare_transport import (
    b14_upstream_from_bindings,
    build_b14_execution_configs,
    build_b14_transport,
)
from app.cloudflare_external_transport import (
    calendar_worker_transport,
    drive_worker_transport,
    gmail_worker_transport,
)
from app.connector_bindings import (
    build_tool_binding_resolver,
    CalendarGrant,
    DRIVE_REFERENCE_APP_ID,
    DriveGrant,
    GmailGrant,
    SlackGrant,
    TelegramGrant,
)
from app.connector_grants_d1 import CloudflareD1ConnectorGrantStore
from app.continuation_d1 import CloudflareD1IdentityBoundContinuationStore
from app.calendar_port_cp_lease import (
    ControlPlaneLeaseGoogleCalendarReadPort,
    parse_calendar_ids,
)
from app.gmail_port_cp_lease import ControlPlaneLeaseGmailReadPort
from app.slack_port_httpx import HttpxSlackReadPort, parse_slack_channel_ids
from app.telegram_port_httpx import HttpxTelegramReadPort, parse_paired_chat_ids
from app.drive_port_cp_lease import ControlPlaneLeaseDriveReadPort
from app.google_oauth_access_lease import (
    CloudflareControlPlaneGoogleOAuthAccessLeaseClient,
)
from app.document_admission_service import (
    DOCUMENT_ADMISSION_PATH,
    MAX_DOCUMENT_ADMISSION_REQUEST_BODY_BYTES,
    DocumentAdmissionEngineService,
)
from app.document_byte_store import (
    CloudflareD1DocumentByteStore,
    ScopedDocumentByteStore,
)
from app.document_context_service import (
    DOCUMENT_CONTEXT_PATH,
    DocumentContextEngineService,
)
from app.document_reference import DOCUMENT_STORE_BINDING_NAME
from app.file_lane_text_port import (
    FILE_LANE_ORIGIN_ENV,
    FileLaneTextPort,
    file_lane_worker_transport,
)
from app.engine_composition import EngineServices
from app.idempotency_replay_service import IdempotencyReplayEngineService
from app.authority_diagnostic import (
    AUTHORITY_DIAGNOSTIC_PATH,
    diagnostic_response,
)
from app.calendar_credential_presence import (
    CALENDAR_CREDENTIAL_PRESENCE_PATH,
    MAX_PRESENCE_BODY_BYTES,
    calendar_presence_response,
)
from app.calendar_read_activation import (
    CALENDAR_READ_ACTIVATION_PATH,
    CalendarReadActivationService,
    CloudflareCalendarBindingClient,
    CloudflareConnectorWorkspaceClient,
    parse_calendar_activation_request,
)
from app.calendar_read_state import (
    CALENDAR_READ_STATE_PATH,
    CalendarReadStateService,
)
from app.multimodal_attachment_service import (
    MULTIMODAL_EXECUTE_PATH,
    MULTIMODAL_STREAM_PATH,
    MultimodalAttachmentEngineService,
    MultimodalStreamingEngineService,
)
from app.orchestration_idempotency_service import (
    CanonicalIdempotencyOrchestrationEngineService,
)
from app.execution_admission import ExecutionAdmissionError
from app.execution_admission_service import (
    AdmissionBoundOrchestrationEngineService,
)
from app.control_plane_trust_client import (
    ControlPlaneTrustClientError,
    control_plane_trust_client_for_env,
)
from app.tenant_auth import (
    ControlPlaneTenantAdmissionAdapter,
    admission_combined_rpc_enabled,
    build_control_plane_admission_adapter,
)
from app.service import (
    MAX_REQUEST_BODY_BYTES,
    EngineService,
    ServiceContractError,
    ServiceResponse,
)
from app.streaming_service import StreamingEngineService
from app.swallowed_failure_log import log_swallowed_failure
from app.tool_execution_service import ToolExecutionEngineService
from app.tool_projection import (
    EngineToolProjectionError,
    TOOL_CANCEL_PATH,
    TOOL_EXECUTE_PATH,
    TOOL_RESUME_PATH,
)
from app.web_research_service import WebResearchEngineService
from app.auth_session_scope_authority import (
    AuthSessionScopeAuthority,
    CloudflareControlPlaneAuthSessionClient,
)
from app.evidence_storage_d1 import CloudflareD1EvidenceStoragePort
from app.trusted_document_resolver import DurableDocumentStoragePort, TrustedDocumentResolver

_LOG = logging.getLogger(__name__)

ENGINE_CONTINUATION_BINDING_NAME = "ENGINE_CONTINUATION"
# #2010: the canonical Calendar Production composition no longer reads
# Engine-owned Google long-lived credentials. The shared Google OAuth authority
# is the Control Plane Service Binding below
# (CALENDAR_ENGINE_DIRECT_REFRESH_PRODUCTION_FALLBACK=NO).
ENGINE_CONNECTOR_GRANTS_BINDING = "ENGINE_CONNECTOR_GRANTS"
ENGINE_IMAGE_STORE_BINDING = "ENGINE_IMAGE_STORE"
ENGINE_EVIDENCE_STORE_BINDING = "ENGINE_EVIDENCE_STORE"
CONTROL_PLANE_IDENTITY_BINDING_NAME = "CONTROL_PLANE_IDENTITY"
CONTROL_PLANE_GOOGLE_OAUTH_BINDING_NAME = "CONTROL_PLANE_GOOGLE_OAUTH"
CONTROL_PLANE_ENGINE_ADMISSION_BINDING_NAME = (
    "CONTROL_PLANE_ENGINE_ADMISSION"
)
# Telegram promotion (#2353): the bot token is a Worker secret; the paired-chat
# allowlist is server-derived configuration. Neither value is ever logged and
# no caller-provided chat id can widen the allowlist.
ENGINE_TELEGRAM_BOT_TOKEN_ENV = "ENGINE_TELEGRAM_BOT_TOKEN"
ENGINE_TELEGRAM_PAIRED_CHAT_IDS_ENV = "ENGINE_TELEGRAM_PAIRED_CHAT_IDS"
# Slack promotion (#2356): the bot token is a Worker secret; the channel
# allowlist is server-derived configuration. The optional private-channel
# subset must stay inside the allowlist. Nothing is ever logged and no
# caller-provided channel id can widen the allowlist.
ENGINE_SLACK_BOT_TOKEN_ENV = "ENGINE_SLACK_BOT_TOKEN"
ENGINE_SLACK_ALLOWED_CHANNELS_ENV = "ENGINE_SLACK_ALLOWED_CHANNELS"
ENGINE_SLACK_PRIVATE_CHANNELS_ENV = "ENGINE_SLACK_PRIVATE_CHANNELS"
# Calendar promotion (#2358): the port reuses the existing Google OAuth
# secrets above (no second OAuth stack, no new secret name); the calendar
# allowlist is server-derived configuration. Nothing is ever logged and no
# caller-provided calendar id can widen the allowlist.
ENGINE_CALENDAR_ALLOWED_CALENDARS_ENV = "ENGINE_CALENDAR_ALLOWED_CALENDARS"
_CALENDAR_READ_REQUEST_BODY_BYTES = 4_096


async def _read_bounded_post_body(
    request: Any,
    *,
    max_bytes: int,
    too_large_code: str = "request_too_large",
    too_large_message: str = "Request body exceeds the internal Engine safety limit.",
    too_large_status: int = 413,
    read_error_message: str = "Request body could not be read.",
) -> tuple[bytes | None, Any | None]:
    """Read one POST body while preserving the route's existing error contract."""

    if str(getattr(request, "method", "")).upper() != "POST":
        return b"", None
    try:
        body = await read_bounded_worker_request_body(request, max_bytes=max_bytes)
    except RequestBodyTooLarge:
        return None, legacy_worker._error_response(
            too_large_code,
            too_large_message,
            too_large_status,
        )
    except RequestBodyReadError:
        return None, legacy_worker._error_response(
            "invalid_request",
            read_error_message,
            400,
        )
    return body, None


def _continuation_store_for_env(
    env: Any,
) -> CloudflareD1IdentityBoundContinuationStore | None:
    """Resolve the explicit durable continuation authority; never fake Production state."""
    binding = legacy_worker._binding_value(env, ENGINE_CONTINUATION_BINDING_NAME)
    if binding is None:
        return None
    try:
        return CloudflareD1IdentityBoundContinuationStore(binding)
    except (TypeError, ValueError):
        return None


def _capture_device_id(tool_arguments: Any) -> str | None:
    """The owner-selected PC the Chat route already verified, if one was chosen.

    The custom desktop step driver decides every action itself, so the plan's
    ``tool_arguments`` never reach it; only the first capture's target pin is
    carried here. Chat re-verifies the account actually owns that device on
    every dispatch, so this value is a hint, not an authority.
    """
    if not isinstance(tool_arguments, Mapping):
        return None
    capture = tool_arguments.get("capture")
    if not isinstance(capture, Mapping):
        return None
    device_id = capture.get("device_id")
    if not isinstance(device_id, str) or not 0 < len(device_id) <= 128:
        return None
    return device_id


def _image_byte_store_for_env(env: Any) -> ScopedImageByteStore | None:
    """Resolve the deployment-owned scoped image byte store (#2182 S5).

    The D1 binding is Worker-owned and the ``0004_engine_attachment_images``
    schema is applied by the D1 provision gate; app code never creates or
    mutates schema. A missing or unusable binding yields ``None`` so the
    attachment route keeps failing closed instead of reading a fake store.
    """
    binding = legacy_worker._binding_value(env, ENGINE_IMAGE_STORE_BINDING)
    if binding is None:
        return None
    try:
        return ScopedImageByteStore(port=CloudflareD1ImageByteStore(binding))
    except (TypeError, ValueError):
        return None


def _multimodal_authorities_for_env(
    env: Any,
) -> tuple[ScopedImageByteStore | None, AuthSessionScopeAuthority | None]:
    return _image_byte_store_for_env(env), _scope_authority_for_env(env)


def _document_byte_store_for_env(env: Any) -> ScopedDocumentByteStore | None:
    """Resolve the deployment-owned scoped document byte store (#2764).

    Mirrors the image store boundary: the ``ENGINE_DOCUMENT_STORE`` D1 binding
    and the ``0006_engine_document_bytes`` schema are provisioned by the
    deployment owner; app code never creates or mutates schema. A missing or
    unusable binding yields ``None`` so the admission and context routes keep
    failing closed instead of reading an in-memory stand-in.
    """
    binding = legacy_worker._binding_value(env, DOCUMENT_STORE_BINDING_NAME)
    if binding is None:
        return None
    try:
        return ScopedDocumentByteStore(port=CloudflareD1DocumentByteStore(binding))
    except (TypeError, ValueError):
        return None


def _document_authorities_for_env(
    env: Any,
) -> tuple[ScopedDocumentByteStore | None, TrustedDocumentResolver | None]:
    """Compose the one canonical durable document lineage per request (#2764).

    ``ENGINE_DOCUMENT_STORE -> CloudflareD1DocumentByteStore ->
    ScopedDocumentByteStore -> DurableDocumentStoragePort -> TrustedDocumentResolver``
    is built exactly once and shared by document admission and document
    context; there is deliberately no second document store or resolver
    registry. Missing binding yields ``(None, None)``.
    """
    store = _document_byte_store_for_env(env)
    if store is None:
        return None, None
    try:
        resolver = TrustedDocumentResolver(storage=DurableDocumentStoragePort(store))
    except (TypeError, ValueError):
        return None, None
    return store, resolver


def _file_lane_text_port_for_env(env: Any) -> FileLaneTextPort | None:
    """Compose the COM2 file-lane text reader from ``FILE_LANE_ORIGIN`` (#5881).

    The origin is a deployment-owned plain Worker var, never a request field,
    and it must be a bare HTTPS origin. An absent or malformed value yields
    ``None``: document admission keeps the inline path and refuses a reference
    request fail closed. Engine holds no file-lane signing secret; Chat's
    ticket travels through the request unchanged.
    """
    origin = legacy_worker._env_text(env, FILE_LANE_ORIGIN_ENV)
    if origin is None:
        return None
    try:
        return FileLaneTextPort(
            origin=origin, transport=file_lane_worker_transport(origin)
        )
    except (TypeError, ValueError):
        return None


def _evidence_storage_for_env(env: Any) -> CloudflareD1EvidenceStoragePort | None:
    """Resolve the deployment-owned durable evidence storage port (#2954).

    The ``ENGINE_EVIDENCE_STORE`` D1 binding and the ``0007_engine_evidence``
    schema are provisioned by the deployment owner; app code never creates or
    mutates schema. A missing or unusable binding yields ``None`` so the
    document context route keeps failing closed with 503
    ``evidence_storage_unavailable`` instead of retaining evidence in memory.
    """
    binding = legacy_worker._binding_value(env, ENGINE_EVIDENCE_STORE_BINDING)
    if binding is None:
        return None
    try:
        return CloudflareD1EvidenceStoragePort(binding)
    except (TypeError, ValueError):
        return None


def _research_service_for_env(
    env: Any,
    execution_runtime_factory: Any,
    *,
    b14_service_bound: bool,
) -> WebResearchEngineService:
    def research_runtime_factory(_app_id: str) -> GroundedResearchRuntime:
        return GroundedResearchRuntime(
            legacy_worker._engine_web_provider_for_env(env)
        )

    return WebResearchEngineService(
        research_runtime_factory=research_runtime_factory,
        execution_runtime_factory=execution_runtime_factory,
        b14_service_bound=b14_service_bound,
    )


async def _tool_binding_resolver_for_env(env: Any):
    """Compose the Engine Gmail + Drive + Telegram + Slack + Calendar tool binding resolver.

    Gmail and Drive are canonicalized through the private
    ``CONTROL_PLANE_GOOGLE_OAUTH`` Service Binding: the Engine receives only
    short-lived access leases and never a long-lived Google refresh credential.
    Telegram (#2353) uses its own bot-token secret plus a
    server-derived paired-chat allowlist and has no Google OAuth dependency.
    Slack (#2356) uses its own bot-token secret plus a server-derived channel
    allowlist and is READ-only: outbound posting stays behind the P01
    approval authority in the reference product. Calendar (#2358) reuses the
    existing Gmail/Drive Google OAuth authority (same secrets, no second
    stack) plus a server-derived calendar allowlist and is READ-only: event
    create/update/delete/respond authority is never minted here. All
    connectors continue to share the trusted ENGINE_CONNECTOR_GRANTS D1
    binding. Missing authorities fail closed.
    """
    gmail_port = _gmail_port_for_env(env)
    drive_port = _drive_port_for_env(env)
    telegram_port = _telegram_port_for_env(env)
    slack_port = _slack_port_for_env(env)
    calendar_port = _calendar_port_for_env(env)
    if (
        gmail_port is None
        and drive_port is None
        and telegram_port is None
        and slack_port is None
        and calendar_port is None
    ):
        # Preserve a bounded Drive-specific activation diagnostic instead of
        # collapsing the canonical Drive app into generic
        # tool_runtime_unavailable. This resolver performs no provider call.
        def no_provider_resolver(app_id: str):
            if app_id == DRIVE_REFERENCE_APP_ID:
                raise EngineToolProjectionError(
                    "drive_port_unavailable",
                    "The Engine Drive provider port is not provisioned.",
                    status_code=503,
                )
            return None

        return no_provider_resolver
    try:
        (
            gmail_grants,
            drive_grants,
            telegram_grants,
            slack_grants,
            calendar_grants,
        ) = await asyncio.gather(
            _gmail_grants_for_env(env),
            _drive_grants_for_env(env),
            _telegram_grants_for_env(env),
            _slack_grants_for_env(env),
            _calendar_grants_for_env(env),
        )
    except ServiceContractError as exc:
        grant_error = exc

        def unavailable(_app_id: str) -> None:
            raise grant_error

        return unavailable
    resolver = build_tool_binding_resolver(
        gmail_port=gmail_port,
        grants=gmail_grants or None,
        drive_port=drive_port,
        drive_grants=drive_grants or None,
        telegram_port=telegram_port,
        telegram_grants=telegram_grants or None,
        slack_port=slack_port,
        slack_grants=slack_grants or None,
        calendar_port=calendar_port,
        calendar_grants=calendar_grants or None,
    )

    def production_resolver(app_id: str):
        # The canonical Drive app has enough deployment-owned identity to
        # distinguish activation stages without exposing any binding value,
        # grant reference, actor reference, OAuth material, or user data.
        # An unregistered-tool probe can therefore prove composition with
        # zero provider calls.
        if app_id == DRIVE_REFERENCE_APP_ID:
            if drive_port is None:
                raise EngineToolProjectionError(
                    "drive_port_unavailable",
                    "The Engine Drive provider port is not provisioned.",
                    status_code=503,
                )
            if not drive_grants or DRIVE_REFERENCE_APP_ID not in drive_grants:
                raise EngineToolProjectionError(
                    "drive_grant_unavailable",
                    "The Engine Drive capability grant is not provisioned.",
                    status_code=503,
                )
        if resolver is None:
            return None
        return resolver(app_id)

    def subject_for_app(app_id: str) -> str | None:
        for grants in (
            gmail_grants,
            drive_grants,
            telegram_grants,
            slack_grants,
            calendar_grants,
        ):
            grant = grants.get(app_id)
            actor_ref = getattr(grant, "actor_ref", None)
            if isinstance(actor_ref, str):
                return actor_ref
        return None

    production_resolver.subject_for_app = subject_for_app  # type: ignore[attr-defined]

    return production_resolver


def _gmail_port_for_env(env: Any) -> ControlPlaneLeaseGmailReadPort | None:
    """Resolve canonical Gmail READ via the private CP OAuth authority.

    There is deliberately no Production fallback to Engine-owned Google
    client-secret or refresh-token values. Missing/malformed CP authority keeps
    Gmail unavailable rather than silently widening credential ownership.
    """
    binding = legacy_worker._binding_value(env, CONTROL_PLANE_GOOGLE_OAUTH_BINDING_NAME)
    if binding is None:
        return None
    try:
        lease_client = CloudflareControlPlaneGoogleOAuthAccessLeaseClient(binding)
        return ControlPlaneLeaseGmailReadPort(
            lease_client=lease_client,
            transport=gmail_worker_transport(),
        )
    except (RuntimeError, TypeError, ValueError):
        return None


async def _gmail_grants_for_env(env: Any) -> dict[str, GmailGrant]:
    binding = legacy_worker._binding_value(env, ENGINE_CONNECTOR_GRANTS_BINDING)
    if binding is None:
        return {}
    try:
        store = CloudflareD1ConnectorGrantStore(binding)
        return await store.load_gmail_grants()
    except ServiceContractError:
        raise
    except Exception:
        raise ServiceContractError(
            "connector_grants_unavailable",
            "Connector grant storage could not be loaded.",
            status_code=503,
        ) from None


def _drive_port_for_env(env: Any) -> ControlPlaneLeaseDriveReadPort | None:
    """Resolve canonical Drive execution via the private CP OAuth authority.

    There is deliberately no fallback to the Engine's legacy client-secret /
    refresh-token compatibility values. If the private CP OAuth Service
    Binding is absent or malformed, Drive remains unavailable.
    """
    binding = legacy_worker._binding_value(env, CONTROL_PLANE_GOOGLE_OAUTH_BINDING_NAME)
    if binding is None:
        return None
    try:
        lease_client = CloudflareControlPlaneGoogleOAuthAccessLeaseClient(binding)
        return ControlPlaneLeaseDriveReadPort(
            lease_client=lease_client,
            transport=drive_worker_transport(),
        )
    except (RuntimeError, TypeError, ValueError):
        return None


def _drive_workspace_grant_provider_for_env(env: Any):
    """B67 workspace-scoped Drive grant provider (#3193).

    Reuses the existing ``CONTROL_PLANE_GOOGLE_OAUTH`` Service Binding; no new
    binding is declared. A missing binding yields ``None`` (fail closed) - it
    never falls back to the global ``ENGINE_CONNECTOR_GRANTS`` Drive grant.
    """

    from app.drive_workspace_grant import (
        CloudflareControlPlaneDriveBindingClient,
        WorkspaceScopedDriveGrantProvider,
    )

    binding = legacy_worker._binding_value(env, CONTROL_PLANE_GOOGLE_OAUTH_BINDING_NAME)
    if binding is None or not callable(getattr(binding, "select_drive_binding", None)):
        return None
    return WorkspaceScopedDriveGrantProvider(
        client=CloudflareControlPlaneDriveBindingClient(binding)
    )


def _drive_case_folder_dependencies_for_env(env: Any):
    """Resolve the one canonical dependency set for B67 selected-folder reads.

    Both folder-management and PDF-acquisition services consume these same
    server authorities. No product-local Drive grant, OAuth stack, folder store
    or provider client is introduced.
    """

    from app.drive_case_folder_binding import (
        CloudflareD1DriveCaseFolderBindingStore,
        DriveCaseFolderBindingAuthority,
    )

    binding = legacy_worker._binding_value(env, DOCUMENT_STORE_BINDING_NAME)
    if binding is None:
        return None
    try:
        store = CloudflareD1DriveCaseFolderBindingStore(binding)
    except (RuntimeError, TypeError, ValueError):
        return None
    return (
        _drive_workspace_grant_provider_for_env(env),
        _drive_port_for_env(env),
        DriveCaseFolderBindingAuthority(store=store),
    )


def _drive_case_folder_service_for_env(env: Any):
    """B67 private Drive case-folder Engine service (#3190).

    Reuses the existing CONTROL_PLANE_GOOGLE_OAUTH binding for the
    workspace-scoped grant and trusted Drive port, plus the canonical Engine D1
    selected-folder store. Any missing dependency fails closed.
    """

    from app.drive_case_folder_service import DriveCaseFolderEngineService

    dependencies = _drive_case_folder_dependencies_for_env(env)
    if dependencies is None:
        return None
    grant_provider, drive_port, binding_authority = dependencies
    return DriveCaseFolderEngineService(
        grant_provider=grant_provider,
        drive_port=drive_port,
        binding_authority=binding_authority,
    )


def _drive_case_pdf_service_for_env(env: Any):
    """B67 private selected-folder PDF acquisition composition (#3350).

    Source-only composition. It reuses exactly the same workspace-scoped grant,
    CP access-lease Drive port, and durable selected-folder authority as the
    existing B67 folder service. No new binding or public route is created.
    """

    from app.drive_case_pdf_service import DriveCasePdfService

    dependencies = _drive_case_folder_dependencies_for_env(env)
    if dependencies is None:
        return None
    grant_provider, drive_port, binding_authority = dependencies
    return DriveCasePdfService(
        grant_provider=grant_provider,
        drive_port=drive_port,
        binding_authority=binding_authority,
    )


async def _drive_grants_for_env(env: Any) -> dict[str, DriveGrant]:
    binding = legacy_worker._binding_value(env, ENGINE_CONNECTOR_GRANTS_BINDING)
    if binding is None:
        return {}
    try:
        store = CloudflareD1ConnectorGrantStore(binding)
        return await store.load_drive_grants()
    except ServiceContractError:
        raise
    except Exception:
        raise ServiceContractError(
            "connector_grants_unavailable",
            "Connector grant storage could not be loaded.",
            status_code=503,
        ) from None


def _telegram_port_for_env(env: Any) -> HttpxTelegramReadPort | None:
    """Resolve the promoted Telegram read port (#2353).

    Requires both the bot-token secret and a non-empty server-derived
    paired-chat allowlist. Missing or malformed authorities fail closed by
    returning ``None``; there is no caller-side override and no Google OAuth
    dependency.
    """
    bot_token = legacy_worker._binding_value(env, ENGINE_TELEGRAM_BOT_TOKEN_ENV)
    paired_raw = legacy_worker._binding_value(env, ENGINE_TELEGRAM_PAIRED_CHAT_IDS_ENV)
    if not bot_token or not paired_raw:
        return None
    try:
        paired_chat_ids = parse_paired_chat_ids(str(paired_raw))
        if not paired_chat_ids:
            return None
        return HttpxTelegramReadPort(bot_token=bot_token, paired_chat_ids=paired_chat_ids)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="worker_identity",
            stage="telegram_port", exc=exc)
        return None


async def _telegram_grants_for_env(env: Any) -> dict[str, TelegramGrant]:
    binding = legacy_worker._binding_value(env, ENGINE_CONNECTOR_GRANTS_BINDING)
    if binding is None:
        return {}
    try:
        store = CloudflareD1ConnectorGrantStore(binding)
        return await store.load_telegram_grants()
    except ServiceContractError:
        raise
    except Exception:
        raise ServiceContractError(
            "connector_grants_unavailable",
            "Connector grant storage could not be loaded.",
            status_code=503,
        ) from None


def _slack_port_for_env(env: Any) -> HttpxSlackReadPort | None:
    """Resolve the promoted Slack read port (#2356).

    Requires both the bot-token secret and non-empty server-derived public
    and private channel partitions. The two partitions are disjoint; missing,
    overlapping, or malformed authorities fail closed by returning ``None``.
    There is no caller-side override and no Google OAuth dependency.
    """
    bot_token = legacy_worker._binding_value(env, ENGINE_SLACK_BOT_TOKEN_ENV)
    allowed_raw = legacy_worker._binding_value(env, ENGINE_SLACK_ALLOWED_CHANNELS_ENV)
    private_raw = legacy_worker._binding_value(env, ENGINE_SLACK_PRIVATE_CHANNELS_ENV)
    if not bot_token or not allowed_raw:
        return None
    try:
        allowed_channel_ids = parse_slack_channel_ids(str(allowed_raw))
        if not allowed_channel_ids:
            return None
        private_channel_ids = (
            parse_slack_channel_ids(str(private_raw)) if private_raw else frozenset()
        )
        return HttpxSlackReadPort(
            bot_token=bot_token,
            allowed_channel_ids=allowed_channel_ids,
            explicitly_private_channel_ids=private_channel_ids,
        )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="worker_identity",
            stage="slack_port", exc=exc)
        return None


async def _slack_grants_for_env(env: Any) -> dict[str, SlackGrant]:
    binding = legacy_worker._binding_value(env, ENGINE_CONNECTOR_GRANTS_BINDING)
    if binding is None:
        return {}
    try:
        store = CloudflareD1ConnectorGrantStore(binding)
        return await store.load_slack_grants()
    except ServiceContractError:
        raise
    except Exception:
        raise ServiceContractError(
            "connector_grants_unavailable",
            "Connector grant storage could not be loaded.",
            status_code=503,
        ) from None


def _calendar_port_for_env(env: Any) -> ControlPlaneLeaseGoogleCalendarReadPort | None:
    """Resolve canonical Google Calendar READ via the private CP OAuth authority.

    #2010 convergence: the canonical Production Calendar path is the same
    short-lived Control Plane access-lease architecture already used by Gmail
    and Drive. There is deliberately NO Production fallback to Engine-owned
    Google client-secret or refresh-token values
    (``CALENDAR_ENGINE_DIRECT_REFRESH_PRODUCTION_FALLBACK=NO``); the legacy
    direct-secret port (``calendar_port_httpx.py``) is no longer imported or
    selected by this canonical composition root.

    The server-derived calendar allowlist stays a separate authority: a missing
    or malformed ``ENGINE_CALENDAR_ALLOWED_CALENDARS`` keeps Calendar
    unavailable rather than widening credential or calendar scope.
    """
    binding = legacy_worker._binding_value(env, CONTROL_PLANE_GOOGLE_OAUTH_BINDING_NAME)
    if binding is None:
        return None
    allowed_raw = legacy_worker._binding_value(env, ENGINE_CALENDAR_ALLOWED_CALENDARS_ENV)
    if not allowed_raw:
        return None
    try:
        allowed_calendar_ids = parse_calendar_ids(str(allowed_raw))
        if not allowed_calendar_ids:
            return None
        lease_client = CloudflareControlPlaneGoogleOAuthAccessLeaseClient(binding)
        return ControlPlaneLeaseGoogleCalendarReadPort(
            lease_client=lease_client,
            allowed_calendar_ids=allowed_calendar_ids,
            allowlist_configured=True,
            transport=calendar_worker_transport(),
        )
    except (RuntimeError, TypeError, ValueError):
        return None


async def _calendar_grants_for_env(env: Any) -> dict[str, CalendarGrant]:
    binding = legacy_worker._binding_value(env, ENGINE_CONNECTOR_GRANTS_BINDING)
    if binding is None:
        return {}
    try:
        store = CloudflareD1ConnectorGrantStore(binding)
        return await store.load_calendar_grants()
    except ServiceContractError:
        raise
    except Exception:
        raise ServiceContractError(
            "connector_grants_unavailable",
            "Connector grant storage could not be loaded.",
            status_code=503,
        ) from None


def _calendar_read_activation_service_for_env(
    env: Any,
) -> CalendarReadActivationService | None:
    """Compose the private Calendar READ activation authority from served bindings."""

    identity = legacy_worker._binding_value(env, CONTROL_PLANE_IDENTITY_BINDING_NAME)
    oauth = legacy_worker._binding_value(env, CONTROL_PLANE_GOOGLE_OAUTH_BINDING_NAME)
    grants = legacy_worker._binding_value(env, ENGINE_CONNECTOR_GRANTS_BINDING)
    if identity is None or oauth is None or grants is None:
        return None
    try:
        return CalendarReadActivationService(
            workspace_client=CloudflareConnectorWorkspaceClient(identity),
            binding_client=CloudflareCalendarBindingClient(oauth),
            grant_store=CloudflareD1ConnectorGrantStore(grants),
        )
    except (TypeError, ValueError):
        return None


def _calendar_read_state_service_for_env(
    env: Any,
) -> CalendarReadStateService | None:
    """Compose the read-only persisted READ-grant state projection.

    Reuses the activation composition's own authorities — the same Control
    Plane identity binding, the same private Google OAuth binding selector and
    the same canonical D1 grant store — so no second selector, grant store or
    OAuth authority exists. Missing bindings fail closed to None (the route
    then answers 503, never a fabricated state).
    """

    identity = legacy_worker._binding_value(env, CONTROL_PLANE_IDENTITY_BINDING_NAME)
    oauth = legacy_worker._binding_value(env, CONTROL_PLANE_GOOGLE_OAUTH_BINDING_NAME)
    grants = legacy_worker._binding_value(env, ENGINE_CONNECTOR_GRANTS_BINDING)
    if identity is None or oauth is None or grants is None:
        return None
    try:
        return CalendarReadStateService(
            workspace_client=CloudflareConnectorWorkspaceClient(identity),
            binding_client=CloudflareCalendarBindingClient(oauth),
            grant_store=CloudflareD1ConnectorGrantStore(grants),
        )
    except (TypeError, ValueError):
        return None


def _scope_authority_for_env(env: Any) -> AuthSessionScopeAuthority | None:
    """Resolve the CP auth-session scope authority via private Service Binding.

    Reads the ``CONTROL_PLANE_IDENTITY`` private Service Binding from the
    deployment env and constructs the ``CloudflareControlPlaneAuthSessionClient``
    adapter. Missing or malformed binding fails closed by returning ``None``;
    the Engine composition then leaves the authority absent so every request
    fails closed before any scope can be minted.
    """
    binding = legacy_worker._binding_value(env, CONTROL_PLANE_IDENTITY_BINDING_NAME)
    if binding is None:
        return None
    try:
        client = CloudflareControlPlaneAuthSessionClient(binding)
    except (TypeError, ValueError):
        return None
    try:
        return AuthSessionScopeAuthority(session_client=client)
    except (TypeError, ValueError):
        return None


def _admission_adapter_for_env(
    env: Any,
) -> ControlPlaneTenantAdmissionAdapter | None:
    """Compose canonical E7 admission authority or fail closed.

    Missing or malformed private Control Plane authority never falls back to
    unguarded orchestration. The caller composes AdmissionBound orchestration
    whenever B14 execution is available; a None adapter then produces the
    reviewed entitlement_unavailable response before Core dispatch.
    """

    try:
        client = control_plane_trust_client_for_env(
            env
        )
        return build_control_plane_admission_adapter(
            client,
            combined_rpc=admission_combined_rpc_enabled(env),
        )
    except (
        ControlPlaneTrustClientError,
        ExecutionAdmissionError,
        TypeError,
        ValueError,
    ):
        return None


def _agent_skill_service_for_env(
    env: Any,
    *,
    runtime_factory: Any,
    binding_resolver: Any = None,
    idempotency_adapter: Any | None = None,
    approval_decision_verifier: Any | None = None,
    continuation_store: Any | None = None,
) -> AgentSkillEngineService:
    """Compose the Agent/Skill service: preview lane, or the passed authority.

    An explicitly marked non-production isolate gets the synthetic preview lane.
    Every other isolate -- Production included -- gets exactly the authority this
    composition already passed in (the real bound resolver, its verifier and its
    continuation store), so an unmarked deployment is byte-for-byte unchanged.
    """
    preview = build_preview_agent_lane(env)
    if preview is not None:
        return preview.service
    durable_enabled = legacy_worker._binding_value(env, "PADIEM_ENGINE_AGENT_DURABLE_ENABLED") == "true"
    agent_run_ledger = None
    if durable_enabled:
        # Engine's *existing* identity-bound D1 database, no new binding scope.
        # Migration 0011 must be provisioned first; missing D1 fails closed.
        db = legacy_worker._binding_value(env, ENGINE_CONTINUATION_BINDING_NAME)
        if db is None:
            raise ServiceContractError(
                "agent_run_lease_unavailable",
                "Trusted Agent run storage is unavailable.",
                status_code=503,
            )
        agent_run_ledger = D1AgentRunLedger(db)
    # #4194 B: the expired-lease sweep is a maintenance call. It stays off
    # unless the deployment explicitly enables it, so an unmarked isolate can
    # never mutate run records through the recovery route.
    recovery_enabled = (
        legacy_worker._binding_value(env, "PADIEM_ENGINE_AGENT_RECOVERY_ENABLED") == "true"
    )
    return AgentSkillEngineService(
        runtime_factory=runtime_factory,
        binding_resolver=binding_resolver,
        idempotency_adapter=idempotency_adapter,
        approval_decision_verifier=approval_decision_verifier,
        continuation_store=continuation_store,
        agent_run_ledger=agent_run_ledger,
        agent_run_recovery_enabled=recovery_enabled,
    )


def _with_web_xlsx_trusted_scope_for_env(env: Any, base_resolver: Any) -> Any:
    """#3580 optional Engine-only B62 D1 read authority, never browser claims.

    The deployment binding must be a read-only connection to the canonical
    B62 metadata database, not the Engine D1 continuation database. This
    composition is OFF by default and does not itself enable tool resume.
    """
    if legacy_worker._binding_value(
        env, "PADIEM_WEB_XLSX_P01_ENGINE_SCOPE_ENABLED"
    ) != "true":
        return base_resolver
    binding = legacy_worker._binding_value(env, "WEB_XLSX_PRIVATE_B62_D1")
    try:
        source = D1WebXlsxTrustedScopeResolver(binding)
    except (TypeError, ValueError):
        return base_resolver
    approved_source = D1WebXlsxTrustedScopeResolver(
        binding, required_status="waiting_p01",
    )
    return with_web_xlsx_p01_tool_binding(
        base_resolver, enabled=True, selection_resolver=source,
        approved_selection_resolver=approved_source,
    )


def _web_xlsx_tool_pending_for_env(env: Any) -> D1WebXlsxToolPendingStore | None:
    """Enable only after operator-specified exact-source Engine scope and D1.

    Generic Engine tool continuations remain disabled. Never fall back to
    isolate memory when this separately enabled durable store is unavailable.
    """
    if (legacy_worker._binding_value(env, "PADIEM_WEB_XLSX_P01_DURABLE_TOOL_ENABLED") != "true"
            or legacy_worker._binding_value(env, "PADIEM_WEB_XLSX_P01_ENGINE_SCOPE_ENABLED") != "true"
            or legacy_worker._binding_value(env, "WEB_XLSX_PRIVATE_B62_D1") is None):
        return None
    db = legacy_worker._binding_value(env, ENGINE_CONTINUATION_BINDING_NAME)
    try:
        return D1WebXlsxToolPendingStore(db)
    except (ValueError, TypeError):
        return None


async def _resolve_b14_proof_secret(env: Any) -> str | None:
    """Resolve the deployment-owned B14 caller proof secret, or None.

    The value lives only in Cloudflare Secrets Store. It is never logged and
    never falls back to another credential. An unconfigured proof makes B14
    fail closed on the platform-credential lane.
    """
    binding = legacy_worker._binding_value(env, "PADIEM_B14_SERVICE_PROOF_SECRET")
    if isinstance(binding, str):
        return binding or None
    getter = getattr(binding, "get", None)
    if not callable(getter):
        return None
    try:
        resolved = getter()
        if hasattr(resolved, "__await__"):
            resolved = await resolved
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="worker_identity",
            stage="resolve_b14_proof_secret", exc=exc)
        # Never chain or publish the binding exception: it may carry secret
        # material, account identifiers, or internal endpoints.
        return None
    if isinstance(resolved, str) and resolved:
        return resolved
    return None


async def _engine_services_for_env(env: Any) -> EngineServices:
    # Preview-lane posture only. Every other isolate clears the override, so the
    # declared capability truth is untouched outside a marked pilot isolate.
    set_posture_overrides(preview_capability_overrides(env))
    scope_authority = _scope_authority_for_env(env)
    binding = legacy_worker._binding_value(env, legacy_worker.B14_SERVICE_BINDING_NAME)
    image_byte_store, scope_authority = _multimodal_authorities_for_env(env)
    document_byte_store, document_resolver = _document_authorities_for_env(env)
    file_lane_text_port = _file_lane_text_port_for_env(env)
    evidence_storage = _evidence_storage_for_env(env)
    if binding is None:
        unavailable = lambda app_id: (_ for _ in ()).throw(
            RuntimeError("unreachable without B14 service binding")
        )
        unbound_continuation_store = _continuation_store_for_env(env)
        return EngineServices(
            completed=EngineService(
                runtime_factory=unavailable, b14_service_bound=False
            ),
            streaming=StreamingEngineService(
                runtime_factory=unavailable, b14_service_bound=False
            ),
            orchestration=CanonicalIdempotencyOrchestrationEngineService(
                runtime_factory=unavailable,
                b14_service_bound=False,
                # #7463: B14 미연결이어도 이어하기 저장소는 연결한다. resume·cancel이
                # never-issued ref를 저장소 조회로 409 거부하는 성질을 유지한다(모델 실행 경로만 503).
                continuation_store=unbound_continuation_store,
            ),
            research=_research_service_for_env(
                env,
                unavailable,
                b14_service_bound=False,
            ),
            memory=legacy_worker._memory_service_for_env(env),
            multimodal=MultimodalAttachmentEngineService(
                runtime_factory=unavailable,
                image_byte_store=image_byte_store,
                scope_authority=scope_authority,
            ),
            multimodal_streaming=MultimodalStreamingEngineService(
                runtime_factory=unavailable,
                image_byte_store=image_byte_store,
                scope_authority=scope_authority,
            ),
            attachment_admission=AttachmentAdmissionEngineService(
                image_byte_store=image_byte_store,
                scope_authority=scope_authority,
            ),
            # #2764/#2954 durable document lineage: the context service consumes the
            # composed resolver, the admission service the same scoped store,
            # and context retains durable evidence via CloudflareD1EvidenceStoragePort.
            # All fail closed on every missing authority.
            documents=DocumentContextEngineService(
                scope_authority=scope_authority,
                document_resolver=document_resolver,
                evidence_storage=evidence_storage,
            ),
            document_admission=DocumentAdmissionEngineService(
                document_byte_store=document_byte_store,
                scope_authority=scope_authority,
                file_lane_text_port=file_lane_text_port,
            ),
            # E7 tool execution/continuation: the resolver factory below composes
            # the real CP-OAuth/D1-backed tool binding resolver (A3 re-activated,
            # #2738). With no port/grant every request still fails closed: the
            # Drive reference app raises `drive_port_unavailable` /
            # `drive_grant_unavailable`, every other tool stays
            # `tool_runtime_unavailable`.
            tool_execution=ToolExecutionEngineService(
                tool_binding_resolver=await _tool_binding_resolver_for_env(env),
                continuation_store=unbound_continuation_store,
                approval_decision_verifier=(
                    AuthenticatedFirstPartyApprovalDecisionVerifier()
                    if unbound_continuation_store is not None else None
                ),
            ),
            # Agent authority reuses the trusted Tool binding; Skill authority remains deferred.
            agent_skill=_agent_skill_service_for_env(
                env,
                runtime_factory=unavailable,
                binding_resolver=None,
            ),
            scope_authority=scope_authority,
        )

    b14_upstream = b14_upstream_from_bindings(env)
    proof_secret = await _resolve_b14_proof_secret(env)
    transport = build_b14_transport(
        binding=binding,
        request_factory=Request,
        # B14 spends platform-owned Provider credentials on its catalog
        # execution lane. The deployment-owned proof secret lets B14 verify
        # this server-to-server caller before it resolves one.
        proof_secret=proof_secret,
        upstream=b14_upstream,
    )
    completed_config, stream_config = build_b14_execution_configs(
        timeout_seconds=legacy_worker._b14_timeout_seconds_for_env(env),
        upstream=b14_upstream,
    )
    b14_client = B14ExecutionClient(completed_config, transport=transport)
    b14_stream_client = B14StreamingClient(stream_config, transport=transport)
    from app.pc_work_metrics_reporter import reporter_for
    pc_work_metrics_reporter = reporter_for(
        env, request_factory=Request, proof_secret=proof_secret,
    )
    continuation_store = _continuation_store_for_env(env)
    idempotency_adapter = legacy_worker._idempotency_adapter_for_env(env)
    admission_adapter = _admission_adapter_for_env(
        env
    )

    def runtime_factory(app_id: str) -> ExecutionRuntime:
        return ExecutionRuntime(app_id=app_id, b14_client=b14_client)

    def streaming_runtime_factory(app_id: str) -> StreamingExecutionRuntime:
        return StreamingExecutionRuntime(
            app_id=app_id,
            b14_stream_client=b14_stream_client,
        )

    def multimodal_runtime_factory(app_id: str) -> MultimodalExecutionRuntime:
        return MultimodalExecutionRuntime(app_id=app_id, b14_client=b14_client)

    def multimodal_streaming_runtime_factory(app_id: str) -> MultimodalStreamingExecutionRuntime:
        return MultimodalStreamingExecutionRuntime(
            app_id=app_id,
            b14_stream_client=b14_stream_client,
        )

    tool_binding_resolver = await _tool_binding_resolver_for_env(env)
    # Only the admitted Claw Agent may reach the signed Chat desktop transport.
    # All other app tool registrations remain unchanged.
    from app.claw_desktop_step_driver import (
        CLAW_APP_ID, build_claw_desktop_tool_binding,
        build_live_desktop_driver,
    )
    chat_service = legacy_worker._binding_value(env, "PADIEM_CHAT_SERVICE")
    # Secrets Store bindings resolve to an object with an async .get(); a
    # plain Worker secret is already a string. Never log or persist the value.
    desktop_secret_binding = legacy_worker._binding_value(
        env, "CLAW_ENGINE_DESKTOP_SECRET"
    )
    desktop_secret: str | None = None
    if isinstance(desktop_secret_binding, str):
        desktop_secret = desktop_secret_binding
    elif desktop_secret_binding is not None:
        secret_getter = getattr(desktop_secret_binding, "get", None)
        if callable(secret_getter):
            try:
                resolved_secret = secret_getter()
                if hasattr(resolved_secret, "__await__"):
                    resolved_secret = await resolved_secret
            except Exception:
                resolved_secret = None
            if isinstance(resolved_secret, str):
                desktop_secret = resolved_secret
    if chat_service is not None and isinstance(desktop_secret, str) and len(desktop_secret) >= 32:
        desktop_binding = build_claw_desktop_tool_binding(
            service=chat_service, request_factory=Request, secret=desktop_secret,
        )
        from app.pc_context_budget import catalog_compaction_budget
        from app.compaction_d1 import D1ContextArchive
        from app.claw_pc_query_step_driver import (
            build_chat_pc_query_tool_binding,
            build_claw_pc_query_tool_binding, build_live_pc_query_driver,
        )
        from kagent.pc_query_adapter import CHAT_APP_ID
        pc_binding = build_claw_pc_query_tool_binding(
            service=chat_service, request_factory=Request, secret=desktop_secret,
            runtime=desktop_binding.tool_runtime,
        )
        # Chat product thin binding: the same canonical drive-query tool under
        # the Chat Engine caller identity ("padiem-chat", the exact app_id the
        # existing B62 Chat Engine bridge presents) with its own agent and
        # authorization, on its own ToolRuntime so no Claw desktop tool leaks
        # into the Chat product. Deployment caller-registry allow-lists still
        # decide whether the Chat caller may actually invoke it.
        chat_pc_binding = build_chat_pc_query_tool_binding(
            service=chat_service, request_factory=Request, secret=desktop_secret,
        )
        from app.tool_projection import EngineToolBinding
        from padiem_ai_core.tool_registry import ToolRegistrySnapshot
        claw_binding = EngineToolBinding(
            app_id=CLAW_APP_ID,
            tool_runtime=desktop_binding.tool_runtime,
            registry=ToolRegistrySnapshot.from_entries(
                desktop_binding.registry.entries + pc_binding.registry.entries
            ),
            authorities={**desktop_binding.authorities, **pc_binding.authorities},
            authorization_provider=None, resource_policy=desktop_binding.resource_policy,
        )
        previous_resolver = tool_binding_resolver

        def resolve_with_desktop(app_id: str):
            if app_id == CLAW_APP_ID:
                return claw_binding
            if app_id == CHAT_APP_ID:
                return chat_pc_binding
            return previous_resolver(app_id) if previous_resolver is not None else None

        tool_binding_resolver = resolve_with_desktop
    # #3317: source-only approval smoke fixture. The wrapper returns the exact
    # original resolver object while the deployment-owned enable flag is absent
    # (the default/current Production state), so no ordinary product/connector
    # authority changes merely because this source exists.
    tool_binding_resolver = with_approval_smoke_binding(
        env,
        tool_binding_resolver,
    )
    # #3580 registered, explicit Engine LIST/READ confirmation only.
    # The absent deployment-owned flag retains the original resolver identity.
    # No Bridge/Resident/file authority is created by enabling this tool.
    tool_binding_resolver = with_hark_office_p01_tool_binding(
        env, tool_binding_resolver,
    )
    # #3580 Engine independently re-reads the SAME private B62 D1 tables.
    # A configured but missing/invalid D1 binding NEVER enables XLSX P01.
    # Operator must prove actual B62 D1 identity before setting this flag;
    # merely trusting browser-supplied owner/hash is forbidden.
    tool_binding_resolver = _with_web_xlsx_trusted_scope_for_env(
        env, tool_binding_resolver,
    )
    web_xlsx_pending_store = _web_xlsx_tool_pending_for_env(env)
    web_quote_write_owner_grant = None
    # Both sides require independent private D1 authority and existing
    # durable READ ToolRuntime. Without all operator flags, WRITE is absent.
    if (web_xlsx_pending_store is not None
            and legacy_worker._binding_value(
                env, "PADIEM_WEB_XLSX_QUOTE_WRITE_ENGINE_ENABLED") == "true"
            and legacy_worker._binding_value(
                env, "PADIEM_WEB_XLSX_QUOTE_WRITE_DURABLE_ENABLED") == "true"
            and legacy_worker._binding_value(
                env, "PADIEM_WEB_XLSX_QUOTE_WRITE_OWNER_DECISION_ENABLED") == "true"):
        try:
            b62_db = legacy_worker._binding_value(env, "WEB_XLSX_PRIVATE_B62_D1")
            engine_db = legacy_worker._binding_value(env, ENGINE_CONTINUATION_BINDING_NAME)
            write_resolver = D1WebQuoteWriteScopeResolver(b62_db)
            write_pending = D1WebQuoteWriteToolPendingStore(engine_db)
            write_grant = D1WebQuoteOwnerWriteApprovalGrant(b62_db)
            tool_binding_resolver = with_web_quote_write_tool_binding(
                tool_binding_resolver, enabled=True,
                scope_resolver=write_resolver,
            )
            web_xlsx_pending_store = DualWebXlsxToolPendingStore(
                web_xlsx_pending_store, write_pending,
            )
            web_quote_write_owner_grant = write_grant
        except (ValueError, TypeError, KeyError):
            web_quote_write_owner_grant = None
    web_xlsx_owner_grant = None
    if (web_xlsx_pending_store is not None
            and legacy_worker._binding_value(
                env, "PADIEM_WEB_XLSX_P01_OWNER_DECISION_ENABLED"
            ) == "true"):
        # The Engine must read the canonical B62 owner decision receipt
        # independently. The Service Binding credential is not owner consent.
        try:
            web_xlsx_owner_grant = D1WebXlsxOwnerApprovalGrant(
                legacy_worker._binding_value(env, "WEB_XLSX_PRIVATE_B62_D1")
            )
        except (ValueError, TypeError):
            web_xlsx_owner_grant = None
    pc_catalog = CatalogToolCapabilities(binding, Request, proof_secret=proof_secret)
    # #6460 5-1: archived context originals live on the Engine's existing
    # ENGINE_CONTINUATION D1 surface. No new binding or store location.
    compaction_db = legacy_worker._binding_value(env, ENGINE_CONTINUATION_BINDING_NAME)
    return EngineServices(
        completed=EngineService(
            runtime_factory=runtime_factory,
            b14_service_bound=True,
        ),
        streaming=StreamingEngineService(
            runtime_factory=streaming_runtime_factory,
            b14_service_bound=True,
            idempotency_adapter=idempotency_adapter,
        ),
        orchestration=AdmissionBoundOrchestrationEngineService(
            runtime_factory=runtime_factory,
            pc_work_metrics_reporter=pc_work_metrics_reporter,
            pc_streaming_runtime_factory=streaming_runtime_factory,
            pc_tools_capability=pc_catalog,
            b14_service_bound=True,
            idempotency_adapter=idempotency_adapter,
            continuation_store=continuation_store,
            approval_decision_verifier=AuthenticatedFirstPartyApprovalDecisionVerifier(),
            tool_binding_resolver=tool_binding_resolver,
            admission_adapter=admission_adapter,
            usage_receipt_outbox=legacy_worker._binding_value(env, "USAGE_RECEIPT_OUTBOX"),
            desktop_step_driver_factory=(
                (lambda model_id, model_policy, task_type, optimize_for,
                        tool_arguments=None:
                    build_live_desktop_driver(
                        b14_client=b14_client, chat_service=chat_service,
                        request_factory=Request, secret=desktop_secret,
                        model_id=model_id, model_policy=model_policy,
                        task_type=task_type, optimize_for=optimize_for,
                        capture_device_id=_capture_device_id(tool_arguments),
                    ))
                if chat_service is not None
                and isinstance(desktop_secret, str)
                and len(desktop_secret) >= 32 else None
            ),
            pc_query_step_driver_factory=(
                (lambda model_id, model_policy, task_type, optimize_for, tool_arguments=None, initial_decision=None:
                    build_live_pc_query_driver(
                        b14_client=b14_client, b14_stream_client=b14_stream_client, model_id=model_id,
                        model_policy=model_policy, task_type=task_type,
                        optimize_for=optimize_for,
                        service=chat_service, request_factory=Request,
                        secret=desktop_secret,
                        tool_arguments=tool_arguments,
                        initial_decision=initial_decision,
                        compaction_budget_resolver=(
                            lambda model_id: catalog_compaction_budget(pc_catalog, model_id)
                        ),
                        compaction_store_factory=(
                            (lambda owner: D1ContextArchive(compaction_db, owner=owner))
                            if compaction_db is not None else None
                        ),
                    ))
                if chat_service is not None and isinstance(desktop_secret, str)
                and len(desktop_secret) >= 32 else None
            ),
        ),
        research=_research_service_for_env(
            env,
            runtime_factory,
            b14_service_bound=True,
        ),
        memory=legacy_worker._memory_service_for_env(env),
        multimodal=MultimodalAttachmentEngineService(
            runtime_factory=multimodal_runtime_factory,
            # #2182 S5: the resolver is no longer a caller-supplied object. It
            # is built per request from the deployment D1 image store plus the
            # per-request server-minted TrustedCallerScope. Either authority is
            # absent until its own gate, and the route fails closed 503.
            image_byte_store=image_byte_store,
            scope_authority=scope_authority,
        ),
        multimodal_streaming=MultimodalStreamingEngineService(
            runtime_factory=multimodal_streaming_runtime_factory,
            image_byte_store=image_byte_store,
            scope_authority=scope_authority,
        ),
        attachment_admission=AttachmentAdmissionEngineService(
            image_byte_store=image_byte_store,
            scope_authority=scope_authority,
        ),
        # #2764/#2954 durable document lineage: the context service consumes the
        # composed resolver and the admission service the same scoped store;
        # both fail closed on every missing authority. Evidence retention is
        # wired via the deployment-owned ENGINE_EVIDENCE_STORE (#2954).
        documents=DocumentContextEngineService(
            scope_authority=scope_authority,
            document_resolver=document_resolver,
            evidence_storage=evidence_storage,
        ),
        document_admission=DocumentAdmissionEngineService(
            document_byte_store=document_byte_store,
            scope_authority=scope_authority,
            file_lane_text_port=file_lane_text_port,
        ),
        # E7 tool execution/continuation: the resolver factory below composes
        # the real CP-OAuth/D1-backed tool binding resolver (A3 re-activated,
        # #2738). With no port/grant every request still fails closed: the
        # Drive reference app raises `drive_port_unavailable` /
        # `drive_grant_unavailable`, every other tool stays
        # `tool_runtime_unavailable`.
        tool_execution=ToolExecutionEngineService(
            tool_binding_resolver=tool_binding_resolver,
            continuation_store=web_xlsx_pending_store or continuation_store,
            general_continuation_store=(
                continuation_store if web_xlsx_pending_store is not None else None
            ),
            approval_decision_verifier=(
                AuthenticatedFirstPartyApprovalDecisionVerifier()
                if (web_xlsx_pending_store is not None or continuation_store is not None)
                else None
            ),
            web_xlsx_owner_approval_grant=web_xlsx_owner_grant,
            web_quote_write_approval_grant=web_quote_write_owner_grant,
        ),
        # #1964 source slice: replay composes only the same trusted durable
        # adapter as execution; without it the route fails closed (503).
        idempotency_replay=IdempotencyReplayEngineService(
            idempotency_adapter=idempotency_adapter,
        ),
        agent_skill=_agent_skill_service_for_env(
            env,
            runtime_factory=runtime_factory,
            # Trusted registry/session/entitlement and continuation authority for
            # Production; an explicitly marked non-production pilot isolate
            # substitutes the synthetic preview lane instead.
            binding_resolver=build_agent_skill_binding_resolver(
                tool_binding_resolver,
                getattr(tool_binding_resolver, "subject_for_app", None),
            ),
            idempotency_adapter=idempotency_adapter,
            approval_decision_verifier=AuthenticatedFirstPartyApprovalDecisionVerifier(),
            continuation_store=continuation_store,
        ),
        scope_authority=scope_authority,
    )


class Default(legacy_worker.Default):
    """Canonical Worker entrypoint with one additional E5/E5B source route.

    Existing routes remain inherited unchanged. The multimodal route repeats
    only the same body-read/service-auth boundary before invoking its named
    service; no storage resolver or alternate authentication mechanism lives
    here.
    """

    engine_services_factory = staticmethod(_engine_services_for_env)

    async def fetch(self, request: Any) -> Any:
        from app.stack_telemetry import start_trace, finish_trace
        path = urlparse(str(request.url)).path
        observe = path.startswith("/internal/")
        if observe:
            state, token = start_trace(request, "padiem-ai-engine", "/internal/*")
        response = None
        try:
            path = urlparse(str(request.url)).path
            if path == AUTHORITY_DIAGNOSTIC_PATH:
                response = self._fetch_authority_diagnostic(request)
                return response
            if path == CALENDAR_CREDENTIAL_PRESENCE_PATH:
                response = await self._fetch_calendar_credential_presence(request)
                return response
            if path == CALENDAR_READ_ACTIVATION_PATH:
                response = await self._fetch_calendar_read_activation(request)
                return response
            if path == CALENDAR_READ_STATE_PATH:
                response = await self._fetch_calendar_read_state(request)
                return response
            if path == DOCUMENT_CONTEXT_PATH:
                response = await self._fetch_document_context(request, path)
                return response
            if path == MULTIMODAL_EXECUTE_PATH:
                response = await self._fetch_multimodal(request, path)
                return response
            if path == MULTIMODAL_STREAM_PATH:
                response = await self._fetch_multimodal_stream(request, path)
                return response
            if path == ATTACHMENT_ADMISSION_PATH:
                response = await self._fetch_attachment_admission(request, path)
                return response
            if path == DOCUMENT_ADMISSION_PATH:
                response = await self._fetch_document_admission(request, path)
                return response
            if path in {TOOL_EXECUTE_PATH, TOOL_RESUME_PATH, TOOL_CANCEL_PATH}:
                response = await self._fetch_tool(request, path)
                return response
            response = await super().fetch(request)
            return response
        finally:
            if observe:
                finish_trace(state, token, response, getattr(self, "ctx", None), self.env)

    def _fetch_authority_diagnostic(self, request: Any) -> Any:
        """Content-blind caller-authority diagnostic (#2439), token-gated.

        Registry-independent by construction: it must keep answering when the
        caller registry itself is the broken component, so it never enters the
        service-auth composition path, reads no storage, and is authenticated
        only by the dedicated operator-token binding.
        """
        method = str(getattr(request, "method", ""))
        headers = getattr(request, "headers", None)
        status, body = diagnostic_response(self.env, method, headers)
        return legacy_worker._json_response(
            ServiceResponse(status_code=status, body=body)
        )

    async def _fetch_calendar_credential_presence(self, request: Any) -> Any:
        """Private read-only Calendar credential-presence surface (#2010).

        Same operator-token gate as the authority diagnostic, and the same
        closed-projection discipline: the caller supplies only a server-trusted
        workspace reference, the connector is fixed in code, and the answer is
        the bounded four-fact presence projection. No storage resolver, no
        caller-registry path, no access lease and no token unseal are involved.
        """
        method = str(getattr(request, "method", ""))
        headers = getattr(request, "headers", None)

        raw = b""
        if method.upper() == "POST":
            try:
                raw = await read_bounded_worker_request_body(
                    request,
                    max_bytes=MAX_PRESENCE_BODY_BYTES,
                )
            except RequestBodyTooLarge:
                # Preserve the existing token-auth-first projection: the
                # presence service receives only a bounded oversize sentinel,
                # never the attacker-controlled remainder of the stream.
                raw = bytes(MAX_PRESENCE_BODY_BYTES + 1)
            except RequestBodyReadError:
                raw = b""

        status, body = await calendar_presence_response(self.env, method, headers, raw)
        return legacy_worker._json_response(
            ServiceResponse(status_code=status, body=body)
        )

    async def _fetch_calendar_read_activation(self, request: Any) -> Any:
        """Activate only the canonical Calendar READ grant for a trusted session."""

        method = str(getattr(request, "method", "")).upper()
        if method != "POST":
            return legacy_worker._error_response(
                "method_not_allowed",
                "Calendar READ activation requires POST.",
                405,
            )
        headers = getattr(request, "headers", None)
        body, body_error = await _read_bounded_post_body(
            request,
            max_bytes=_CALENDAR_READ_REQUEST_BODY_BYTES,
            too_large_code="invalid_request",
            too_large_message="Calendar activation request is too large.",
            too_large_status=400,
            read_error_message="Calendar activation request could not be read.",
        )
        if body_error is not None:
            return body_error
        assert body is not None

        auth_error = legacy_worker._authenticate_non_health_request(
            self.env,
            headers,
            body,
        )
        if auth_error is not None:
            return auth_error

        try:
            session_id = parse_calendar_activation_request(body)
        except ServiceContractError as exc:
            return legacy_worker._error_response(
                exc.code,
                exc.safe_message,
                exc.status_code,
            )

        service = _calendar_read_activation_service_for_env(self.env)
        if service is None:
            return legacy_worker._error_response(
                "calendar_activation_unavailable",
                "Calendar READ activation authority is unavailable.",
                503,
            )
        try:
            result = await service.activate(session_id=session_id)
        except ServiceContractError as exc:
            return legacy_worker._error_response(
                exc.code,
                exc.safe_message,
                exc.status_code,
            )
        return legacy_worker._json_response(result)

    async def _fetch_calendar_read_state(self, request: Any) -> Any:
        """Read-only persisted Calendar READ grant state for a trusted session.

        Same caller credential, same closed request body and the same
        fail-closed surface discipline as the activation route. A failed check
        is an error response (the chat projection maps it to ``unavailable``),
        never an ``inactive`` state.
        """

        method = str(getattr(request, "method", "")).upper()
        if method != "POST":
            return legacy_worker._error_response(
                "method_not_allowed",
                "Calendar READ state requires POST.",
                405,
            )
        headers = getattr(request, "headers", None)
        body, body_error = await _read_bounded_post_body(
            request,
            max_bytes=_CALENDAR_READ_REQUEST_BODY_BYTES,
            too_large_code="invalid_request",
            too_large_message="Calendar state request is too large.",
            too_large_status=400,
            read_error_message="Calendar state request could not be read.",
        )
        if body_error is not None:
            return body_error
        assert body is not None

        auth_error = legacy_worker._authenticate_non_health_request(
            self.env,
            headers,
            body,
        )
        if auth_error is not None:
            return auth_error

        try:
            session_id = parse_calendar_activation_request(body)
        except ServiceContractError as exc:
            return legacy_worker._error_response(
                exc.code,
                exc.safe_message,
                exc.status_code,
            )

        service = _calendar_read_state_service_for_env(self.env)
        if service is None:
            return legacy_worker._error_response(
                "calendar_activation_unavailable",
                "Calendar READ state authority is unavailable.",
                503,
            )
        try:
            result = await service.state(session_id=session_id)
        except ServiceContractError as exc:
            return legacy_worker._error_response(
                exc.code,
                exc.safe_message,
                exc.status_code,
            )
        return legacy_worker._json_response(result)

    async def _fetch_multimodal(self, request: Any, path: str) -> Any:
        """E5A trusted multimodal reference route: source-wired, fail-closed.

        This repeats only the same body-read/service-auth boundary before
        invoking its named service; no storage resolver or alternate
        authentication mechanism lives here.
        """
        method = str(getattr(request, "method", ""))
        headers = getattr(request, "headers", None)
        content_type = headers.get("content-type") if headers is not None else None

        body, body_error = await _read_bounded_post_body(
            request,
            max_bytes=MAX_REQUEST_BODY_BYTES,
        )
        if body_error is not None:
            return body_error
        assert body is not None

        auth_error = legacy_worker._authenticate_non_health_request(
            self.env,
            headers,
            body,
        )
        if auth_error is not None:
            return auth_error

        services = await self.engine_services_factory(self.env)
        if services.multimodal is None:
            return legacy_worker._error_response(
                "attachment_resolver_unavailable",
                "Trusted attachment resolver is unavailable.",
                503,
            )
        result = await services.multimodal.handle(
            method=method,
            path=path,
            content_type=content_type,
            body=body,
        )
        return legacy_worker._json_response(result)

    async def _fetch_attachment_admission(self, request: Any, path: str) -> Any:
        """E5C trusted admission route: source-wired, fail-closed.

        This repeats only the same body-read/service-auth boundary before
        invoking the named admission service; the canonical scoped byte store
        remains the sole size/media/receipt authority and no storage resolver
        or alternate authentication mechanism lives here.
        """
        method = str(getattr(request, "method", ""))
        headers = getattr(request, "headers", None)
        content_type = headers.get("content-type") if headers is not None else None

        body, body_error = await _read_bounded_post_body(
            request,
            max_bytes=MAX_ADMISSION_REQUEST_BODY_BYTES,
        )
        if body_error is not None:
            return body_error
        assert body is not None

        auth_error = legacy_worker._authenticate_non_health_request(
            self.env,
            headers,
            body,
        )
        if auth_error is not None:
            return auth_error

        services = await self.engine_services_factory(self.env)
        if services.attachment_admission is None:
            return legacy_worker._error_response(
                "attachment_admission_unavailable",
                "Trusted attachment admission authority is unavailable.",
                503,
            )
        result = await services.attachment_admission.handle(
            method=method,
            path=path,
            content_type=content_type,
            body=body,
        )
        return legacy_worker._json_response(result)

    async def _fetch_document_admission(self, request: Any, path: str) -> Any:
        """E8C-B trusted document admission route (#2764): source-wired, fail-closed.

        Same body-read/service-auth boundary as attachment admission; the
        canonical scoped document byte store remains the sole size/media/
        receipt authority and no storage resolver or alternate authentication
        mechanism lives here.
        """
        method = str(getattr(request, "method", ""))
        headers = getattr(request, "headers", None)
        content_type = headers.get("content-type") if headers is not None else None

        body, body_error = await _read_bounded_post_body(
            request,
            max_bytes=MAX_DOCUMENT_ADMISSION_REQUEST_BODY_BYTES,
        )
        if body_error is not None:
            return body_error
        assert body is not None

        auth_error = legacy_worker._authenticate_non_health_request(
            self.env,
            headers,
            body,
        )
        if auth_error is not None:
            return auth_error

        services = await self.engine_services_factory(self.env)
        if services.document_admission is None:
            return legacy_worker._error_response(
                "document_admission_unavailable",
                "Trusted document admission authority is unavailable.",
                503,
            )
        result = await services.document_admission.handle(
            method=method,
            path=path,
            content_type=content_type,
            body=body,
        )
        return legacy_worker._json_response(result)

    async def _fetch_multimodal_stream(self, request: Any, path: str) -> Any:
        method = str(getattr(request, "method", ""))
        headers = getattr(request, "headers", None)
        content_type = headers.get("content-type") if headers is not None else None
        body, body_error = await _read_bounded_post_body(
            request,
            max_bytes=MAX_REQUEST_BODY_BYTES,
        )
        if body_error is not None:
            return body_error
        assert body is not None
        auth_error = legacy_worker._authenticate_non_health_request(self.env, headers, body)
        if auth_error is not None:
            return auth_error
        services = await self.engine_services_factory(self.env)
        if services.multimodal_streaming is None:
            return legacy_worker._error_response(
                "multimodal_streaming_unavailable",
                "Multimodal streaming service is unavailable.",
                503,
            )
        prepared = await services.multimodal_streaming.prepare(
            method=method, path=path, content_type=content_type, body=body
        )
        if isinstance(prepared, ServiceResponse):
            return legacy_worker._json_response(prepared)
        return legacy_worker._ndjson_response(services.multimodal_streaming, prepared)

    async def _fetch_tool(self, request: Any, path: str) -> Any:
        """E7 tool execution/continuation route: source-wired, fail-closed.

        The canonical composition leaves the whole service uninjected with any
        trusted tool registry or continuation authority until a later
        Production activation gate, so every request fails closed before any
        tool handler can run.
        """
        method = str(getattr(request, "method", ""))
        headers = getattr(request, "headers", None)
        content_type = headers.get("content-type") if headers is not None else None

        body, body_error = await _read_bounded_post_body(
            request,
            max_bytes=MAX_REQUEST_BODY_BYTES,
            too_large_message="Request body exceeds the safety limit.",
        )
        if body_error is not None:
            return body_error
        assert body is not None

        auth_error = legacy_worker._authenticate_non_health_request(
            self.env,
            headers,
            body,
        )
        if auth_error is not None:
            return auth_error

        services = await self.engine_services_factory(self.env)
        if services.tool_execution is None:
            return legacy_worker._error_response(
                "tool_runtime_unavailable",
                "The Engine Tool runtime is not provisioned for this deployment.",
                503,
            )
        result = await services.tool_execution.handle(
            method=method,
            path=path,
            content_type=content_type,
            body=body,
        )
        return legacy_worker._json_response(result)

    async def _fetch_document_context(self, request: Any, path: str) -> Any:
        """E5B trusted document context route: source-wired, fail-closed.

        This uses the same body-app authentication boundary as multimodal and
        attachment admission. The request's app id is authenticated before
        the named document service is reached; its opaque session id is passed
        only to the server-side Control Plane scope authority. Document
        resolver/evidence activation remains separately gated.
        """
        method = str(getattr(request, "method", ""))
        headers = getattr(request, "headers", None)
        content_type = headers.get("content-type") if headers is not None else None
        body, body_error = await _read_bounded_post_body(
            request,
            max_bytes=MAX_REQUEST_BODY_BYTES,
        )
        if body_error is not None:
            return body_error
        assert body is not None

        auth_error = legacy_worker._authenticate_non_health_request(
            self.env,
            headers,
            body,
        )
        if auth_error is not None:
            return auth_error

        services = await self.engine_services_factory(self.env)
        if services.documents is None:
            return legacy_worker._error_response(
                "document_context_unavailable",
                "Trusted document context service is unavailable.",
                503,
            )
        result = await services.documents.handle(
            method=method,
            path=path,
            content_type=content_type,
            body=body,
        )
        return legacy_worker._json_response(result)
