from __future__ import annotations

from padiem_ai_core.conversation_options import ConversationTurnOptions

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import re
from typing import Any, Protocol

from padiem_ai_core import (
    AgentProfile,
    ExecutionContext,
    ExecutionRequest,
    OrchestrationEvent,
    OrchestrationEventKind,
    OrchestrationRequest,
    OrchestrationResult,
)
from padiem_ai_core.logical_execution_identity import agent_identity_payload
from padiem_ai_core.dispatch_preinstruction import render_product_identity_instruction
from padiem_control_plane.product_tier_routes import (
    ProductTierLabel,
    ProductTierRoutesError,
)
from padiem_control_plane.product_tier_routes_private import (
    effective_active_route_for,
    free_lane_model_ids,
)

from .contracts import (
    ClawRunStatus,
    ExecutionMode,
    RunProjection,
    SandboxLease,
    SandboxLeaseState,
)
from .p01_approval_pause_transport import (
    EngineApprovalPauseWire,
    P01PausedWireResult,
)
from .runs import ClawRun, RunStateError


P01_APP_ID = "b54-padiem-claw"
P01_AGENT_ID = "b54-padiem-claw"
PADIEM_CLAW_IDENTITY_INSTRUCTION = render_product_identity_instruction("claw", None)
# #4379: the P01 run carries no PADIEM execution budget. None declares no
# total, so the run is bounded by the platform and by cancellation.
DEFAULT_P01_TIMEOUT_SECONDS: float | None = None

# #3382: the canonical USER subject is CP-issued in the exact
# `sub_<32 lowercase hex>` form. The Engine's own `_parse_subject_id` accepts
# a broader safe-identifier shape, so this narrower grammar is the canonical
# lane's contract check. Both the factory and the Engine client reuse this
# validator, so a subject that bypasses the factory still fails closed.
_CANONICAL_SUBJECT_RE = re.compile(r"^sub_[0-9a-f]{32}$")
_EXPLICIT_B14_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")


def validate_explicit_b14_model_id(value: object) -> str:
    """Validate syntax only; the existing B14 catalog owns model availability.

    Explicit choice is per execution, never a product HOLD sentinel. Unknown
    model IDs fail closed in B14 rather than falling back to another route.
    """
    if (
        not isinstance(value, str)
        or not _EXPLICIT_B14_MODEL_ID_RE.fullmatch(value)
        or value.startswith("padiem-profile/")
    ):
        raise P01AdapterError(
            "invalid_selected_model",
            "Explicit model ID must identify a single registered B14 model.",
            dispatch_class=P01DispatchClass.NOT_DISPATCHED,
        )
    return value


def validate_canonical_subject_id(subject_id: object) -> str:
    """Validate a canonical USER subject: ``sub_`` + 32 lowercase hex.

    Raises ``P01AdapterError`` on any violation. Returns the subject id as a
    string on success.
    """
    if (
        not isinstance(subject_id, str)
        or not _CANONICAL_SUBJECT_RE.fullmatch(subject_id)
    ):
        raise P01AdapterError(
            "invalid_subject_id",
            "P01 subject identity must be a canonical sub_<32hex> identifier.",
            dispatch_class=P01DispatchClass.NOT_DISPATCHED,
        )
    return subject_id

P01_FAILURE_DETAIL_AUTHENTICATION = "engine_authentication_failed"
P01_FAILURE_DETAIL_AUTHORIZATION = "engine_authorization_failed"
P01_FAILURE_DETAIL_TRANSPORT = "engine_transport_or_response_failed"
P01_FAILURE_DETAIL_DOWNSTREAM = "engine_downstream_execution_failed"
P01_FAILURE_DETAIL_CONTRACT = "p01_contract_failure"
P01_FAILURE_DETAIL_UNKNOWN = "unknown_engine_failure"
# Bounded provider terminal classes (#3566 evidence rule). These mirror the
# closed Engine/B14 upstream_* transport vocabulary one-to-one so the exact
# application-level provider error class survives to the Claw terminal record
# instead of collapsing into a single downstream constant. Values are
# enumerated codes only — never messages, prompts, or provider payloads.
P01_FAILURE_DETAIL_PROVIDER_SERVER_ERROR = "engine_provider_server_error"
P01_FAILURE_DETAIL_PROVIDER_TIMEOUT = "engine_provider_timeout"
P01_FAILURE_DETAIL_PROVIDER_RATE_LIMITED = "engine_provider_rate_limited"
P01_FAILURE_DETAIL_PROVIDER_UNAVAILABLE = "engine_provider_unavailable"
P01_FAILURE_DETAIL_PROVIDER_AUTHORIZATION = "engine_provider_authorization_failed"
P01_FAILURE_DETAIL_PROVIDER_REQUEST_REJECTED = "engine_provider_request_rejected"
P01_FAILURE_DETAIL_PROVIDER_BAD_RESPONSE = "engine_provider_bad_response"
# #3566 evidence rule: the Engine's trusted-admission gate fails closed with
# enumerated entitlement/admission codes; retaining the admission class lets
# the final canary record ENGINE_ADMISSION_RESULT instead of collapsing it
# into the downstream bucket.
P01_FAILURE_DETAIL_ENGINE_ADMISSION = "engine_admission_denied"
# #5015: bounded tool-stage codes emitted by the Core tool runtime and the
# Claw PC-query handler. These are an already-closed, reviewed vocabulary.
# Preserving the exact stage is what lets the caller tell a missing
# verification owner (pc_query_admission_required / tool_owner_mismatch), an
# unconfigured integration (pc_query_unconfigured) and request-creation faults
# (pc_query_dispatch_missing / pc_query_dispatch_mismatch) apart instead of
# collapsing every tool failure into one constant.
P01_FAILURE_DETAIL_TOOL_STAGES = frozenset(
    {
        "tool_not_registered",
        "tool_agent_mismatch",
        "tool_not_allowed",
        "tool_owner_mismatch",
        "tool_auth_scope_missing",
        "tool_user_confirmation_required",
        "tool_external_authorization_required",
        "invalid_tool_arguments",
        "pc_query_unconfigured",
        "pc_query_unavailable",
        "pc_query_denied",
        "pc_query_admission_required",
        "pc_query_dispatch_mismatch",
        "pc_query_dispatch_missing",
        "pc_query_result_mismatch",
        "pc_query_result_unknown",
        "pc_query_execution_failed",
        "pc_query_output_missing",
        # #4976: preserve reviewed PC file-tool stages from the signed
        # Engine->Chat file lane instead of flattening to tool_failed.
        "pc_files_unconfigured",
        "pc_files_unavailable",
        "pc_files_denied",
        "pc_files_contract_invalid",
        "pc_files_owner_unavailable",
        "pc_files_run_unavailable",
        "pc_files_target_unverified",
        "pc_files_root_unavailable",
        "pc_files_path_invalid",
        "pc_files_call_invalid",
        "pc_files_workspace_unavailable",
        "pc_files_dispatch_unavailable",
        "pc_files_admission_required",
        "pc_file_arguments_invalid",
    }
)
P01_FAILURE_DETAILS = frozenset(
    {
        P01_FAILURE_DETAIL_AUTHENTICATION,
        P01_FAILURE_DETAIL_AUTHORIZATION,
        P01_FAILURE_DETAIL_TRANSPORT,
        P01_FAILURE_DETAIL_DOWNSTREAM,
        P01_FAILURE_DETAIL_CONTRACT,
        P01_FAILURE_DETAIL_UNKNOWN,
        P01_FAILURE_DETAIL_PROVIDER_SERVER_ERROR,
        P01_FAILURE_DETAIL_PROVIDER_TIMEOUT,
        P01_FAILURE_DETAIL_PROVIDER_RATE_LIMITED,
        P01_FAILURE_DETAIL_PROVIDER_UNAVAILABLE,
        P01_FAILURE_DETAIL_PROVIDER_AUTHORIZATION,
        P01_FAILURE_DETAIL_PROVIDER_REQUEST_REJECTED,
        P01_FAILURE_DETAIL_PROVIDER_BAD_RESPONSE,
        P01_FAILURE_DETAIL_ENGINE_ADMISSION,
    }
)


class P01DispatchClass:
    """Authoritative dispatch classification for one P01 execution attempt (#2226).

    Canonical accounting policy (#830/#1230): a consumed B62 request-quota
    authorization may be compensated only when the failure is proven to have
    happened before any Engine/P01 transport attempt. ``DISPATCHED`` and
    ``UNKNOWN`` (ambiguous timeout/network, conservative default) are never
    refundable. Usage accounting stays in B62; this module only classifies
    where the execution chain failed.
    """

    NOT_DISPATCHED = "not_dispatched"
    DISPATCHED = "dispatched"
    UNKNOWN = "unknown"


class P01AdapterError(RuntimeError):
    def __init__(
        self,
        code: str,
        safe_message: str,
        *,
        dispatch_class: str = P01DispatchClass.UNKNOWN,
        failure_detail: str | None = None,
    ) -> None:
        super().__init__(safe_message)
        self.code = code
        self.safe_message = safe_message
        self.dispatch_class = dispatch_class
        self.failure_detail = (
            failure_detail
            if isinstance(failure_detail, str)
            and (
                failure_detail in P01_FAILURE_DETAILS
                or failure_detail in P01_FAILURE_DETAIL_TOOL_STAGES
            )
            else None
        )


class P01ProjectionError(P01AdapterError):
    pass


class P01OrchestrationPort(Protocol):
    async def run(
        self, request: OrchestrationRequest
    ) -> OrchestrationResult | P01PausedWireResult: ...


@dataclass(frozen=True, slots=True)
class P01RequestBundle:
    execution_request: ExecutionRequest
    context: ExecutionContext
    orchestration_request: OrchestrationRequest


@dataclass(frozen=True, slots=True)
class ClawOrchestrationOutcome:
    projection: RunProjection
    answer: str | None
    p01_run_id: str | None
    p01_event_count: int
    # #2946: Engine-issued opaque continuation reference when the run is
    # WAITING_APPROVAL; never minted, parsed, or stored by B54.
    continuation_ref: str | None = None
    # #2956: Engine-issued pause identity + server-derived trusted P01 request
    # snapshot for one owner-scoped durable handoff. None outside WAITING.
    pause_id: str | None = None
    pause_expires_at: str | None = None
    trusted_request: dict[str, object] | None = None
    # #3655 canary evidence: bounded refs threaded from the Engine result's
    # existing B14 route metadata (selected_route_id / attempt_count /
    # fallback_used). Server-side only — safe_dict does not project them —
    # and the chat route grammar-checks each value before any header emit.
    selected_route_id: str | None = None
    provider_attempt_count: int | None = None
    fallback_used: bool | None = None
    # #3930: post-execution, correlation-validated P01 event evidence only.
    # Not live streaming; never export raw message, metadata or tool arguments.
    p01_event_history: tuple[dict[str, object], ...] = ()

    def safe_dict(self) -> dict[str, object]:
        # pause_id / pause_expires_at / trusted_request stay server-side only;
        # the browser never receives resume authority or the trusted request.
        return {
            "projection": self.projection.safe_dict(),
            "answer": self.answer,
            "p01_run_id": self.p01_run_id,
            "p01_event_count": self.p01_event_count,
            "continuation_ref": self.continuation_ref,
        }


def _trace_id_for(run: ClawRun) -> str:
    if run.intent.trace_id is not None:
        return run.intent.trace_id
    digest = hashlib.sha256(run.run_id.encode("utf-8")).hexdigest()[:24]
    return f"claw_{digest}"


def _json_safe_handoff_value(value: object) -> object:
    """Return a deep JSON-compatible copy without weakening identity semantics.

    Core deliberately freezes AgentProfile mappings with MappingProxyType and
    tuple containers. The durable B54 handoff boundary owns only a thawed copy:
    Core identity objects stay immutable, keys stay unchanged, and unsupported
    values fail closed instead of being stringified lossily.
    """
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Mapping):
        thawed: dict[str, object] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("trusted P01 handoff mappings require string keys")
            thawed[key] = _json_safe_handoff_value(item)
        return thawed
    if isinstance(value, (tuple, list)):
        return [_json_safe_handoff_value(item) for item in value]
    raise TypeError(f"trusted P01 handoff value is not JSON-safe: {type(value).__name__}")


def _trusted_p01_request_snapshot(bundle: P01RequestBundle) -> dict[str, object]:
    """Server-derived trusted P01 request shape for one durable handoff (#2956).

    Mirrors the Engine ``execution_request_identity_payload`` closed shape so a
    later canonical Engine resume can reconstruct the original execution without
    the browser re-supplying authority fields. No credentials, tool arguments,
    provider tokens, or hidden reasoning are included.
    """
    execution_request = bundle.execution_request
    context = bundle.context
    snapshot = {
        "app_id": bundle.orchestration_request.app_id,
        "agent": agent_identity_payload(execution_request),
        "messages": execution_request.messages,
        "session_id": execution_request.session_id,
        "additional_system_context": execution_request.additional_system_context,
        "trace_id": execution_request.trace_id,
        "execution_context": {
            "trace_id": context.trace_id,
            "idempotency_key": context.idempotency_key,
            "timeout_seconds": context.timeout_seconds,
        },
    }
    json_safe = _json_safe_handoff_value(snapshot)
    if not isinstance(json_safe, dict):  # defensive: top-level shape is closed above
        raise TypeError("trusted P01 handoff snapshot must remain an object")
    return json_safe


def _agent_profile(
    product_tier: ProductTierLabel = ProductTierLabel.PLUS,
    *,
    selected_model_id: str | None = None,
    central_route_model_id: str | None = None,
    conversation_options: ConversationTurnOptions | None = None,
    identity_tier_id: str | None = None,
) -> AgentProfile:
    """Return the conservative B54 product profile consumed by P01.

    The model route is derived from the canonical Padiem v1 product-tier
    declaration (padiem_control_plane.product_tier_routes), shared with
    B62 Padiem Chat.  B14 remains provider/model execution authority.

    Plus without a requested model → HOLD (#3568).
    Plus with an explicit single B14 model → user-selected MVP lane (#3554);
    B14 retains registered-provider authorization. Pro/Max stay HOLD.
    """
    try:
        route = effective_active_route_for(product_tier)
    except ProductTierRoutesError as exc:
        raise P01AdapterError(
            "invalid_product_tier",
            f"제품 등급 라우트 계약이 무효합니다: {exc}",
            dispatch_class=P01DispatchClass.NOT_DISPATCHED,
        ) from exc

    if central_route_model_id is not None and selected_model_id is not None:
        raise P01AdapterError(
            "conflicting_model_selection",
            "A central route and a member model choice cannot be dispatched together.",
            dispatch_class=P01DispatchClass.NOT_DISPATCHED,
        )
    if selected_model_id is not None:
        if product_tier is ProductTierLabel.FREE:
            if selected_model_id not in free_lane_model_ids():
                raise P01AdapterError(
                    "model_not_available_for_tier",
                    "Free member cannot select a non-Free model.",
                    dispatch_class=P01DispatchClass.NOT_DISPATCHED,
                )
        elif product_tier is not ProductTierLabel.PLUS:
            raise P01AdapterError(
                "explicit_model_tier_unsupported",
                "Explicit model choice is not enabled for this tier.",
                dispatch_class=P01DispatchClass.NOT_DISPATCHED,
            )
    # #4428: a central route is server-resolved against the live B14 catalog by
    # the product before this call. It is not a member choice and cannot grant
    # a tier; the verified product_tier still travels for B14 routing options.
    if central_route_model_id is not None:
        chosen_model = validate_explicit_b14_model_id(central_route_model_id)
    else:
        chosen_model = (
            validate_explicit_b14_model_id(selected_model_id)
            if selected_model_id is not None
            else (route.model_id if route is not None else None)
        )
    if chosen_model is None:
        code = "max_tier_hold" if product_tier is ProductTierLabel.MAX else "tier_hold"
        raise P01AdapterError(
            code,
            f"{product_tier.value}은(는) 현재 실행 가능한 라우트가 없습니다 (HOLD).",
            dispatch_class=P01DispatchClass.NOT_DISPATCHED,
        )

    return AgentProfile(
        id=P01_AGENT_ID,
        title="Padiem Claw",
        description="B54 repository task execution consumer",
        system_instruction=render_product_identity_instruction(
            "claw",
            identity_tier_id
            if identity_tier_id
            else product_tier.value.removeprefix("Padiem ").lower(),
        ),
        # Core is the only authority for these two enums (see
        # padiem_ai_core.b14_execution.B14RoutingOptions). Values outside the
        # Core sets are rejected while the B14 routing options are built, i.e.
        # before any provider/model request is made.
        task_type="coding",
        optimize_for="balanced",
        max_tokens=None,
        allowed_tools=(),
        required_capabilities=(),
        context_policy={},
        # max_retries=0 disables a repeated attempt to the SAME model.
        # It does not disable B14 owner-designated primary -> tier backup
        # recovery, which retains the grade and per-attempt evidence.
        model_policy={
            "model": chosen_model, "max_retries": 0,
            "product_tier": product_tier.value.removeprefix("Padiem ").lower(),
            **({"conversation_options": conversation_options.to_dict()} if conversation_options is not None else {}),
        },
        max_steps=1,
        output_contract={},
    )


class P01RequestFactory:
    def __init__(
        self,
        *,
        timeout_seconds: float | None = DEFAULT_P01_TIMEOUT_SECONDS,
        clock: Callable[[], datetime] | None = None,
        product_tier: ProductTierLabel = ProductTierLabel.PLUS,
        allow_subject_identity: bool = False,
    ) -> None:
        if timeout_seconds is not None and (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
        ):
            raise P01AdapterError(
                "invalid_timeout",
                "P01 timeout must be numeric or None.",
                dispatch_class=P01DispatchClass.NOT_DISPATCHED,
            )
        if not isinstance(allow_subject_identity, bool):
            raise P01AdapterError(
                "invalid_subject_lane",
                "P01 subject identity lane must be a boolean.",
                dispatch_class=P01DispatchClass.NOT_DISPATCHED,
            )
        normalized_timeout = (
            None if timeout_seconds is None else float(timeout_seconds)
        )
        # Validate against the canonical public P01 contract instead of importing
        # private/internal timeout constants. This makes Core the single authority
        # for the accepted execution budget.
        try:
            ExecutionContext(
                trace_id="claw_timeout_contract_probe",
                timeout_seconds=normalized_timeout,
            )
        except ValueError:
            raise P01AdapterError(
                "invalid_timeout",
                "P01 timeout is outside the canonical Core execution-context bounds.",
                dispatch_class=P01DispatchClass.NOT_DISPATCHED,
            ) from None
        self._timeout_seconds = normalized_timeout
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._product_tier = product_tier
        # #3382: only the reviewed canonical USER lane may carry a subject
        # identity on the P01 wire. The default lane keeps the historical
        # subjectless contract; a subject passed here without the lane opt-in
        # is a hard error, never a silent drop.
        self._allow_subject_identity = allow_subject_identity

    def build(
        self,
        run: ClawRun,
        *,
        lease: SandboxLease | None = None,
        product_tier: ProductTierLabel | None = None,
        subject_id: str | None = None,
        selected_model_id: str | None = None,
        central_route_model_id: str | None = None,
        conversation_options: ConversationTurnOptions | None = None,
        additional_system_context: str | None = None,
        pc_action_context: Sequence[Mapping[str, Any]] | None = None,
        pc_delegation: Mapping[str, Any] | None = None,
        desktop_capture: bool = False,
        desktop_device_id: str | None = None,
        pc_drive_query: bool = False,
        pc_files_query: bool = False,
        pc_files_device_id: str | None = None,
        pc_browser_query: bool = False,
        pc_browser_device_id: str | None = None,
        identity_tier_id: str | None = None,
    ) -> P01RequestBundle:
        if run.terminal:
            raise P01AdapterError(
                "terminal_run",
                "Terminal Claw run cannot start P01 execution.",
                dispatch_class=P01DispatchClass.NOT_DISPATCHED,
            )

        if subject_id is not None:
            if not self._allow_subject_identity:
                raise P01AdapterError(
                    "p01_authority_field_unsupported",
                    "P01 subject identity requires the reviewed canonical USER lane.",
                    dispatch_class=P01DispatchClass.NOT_DISPATCHED,
                )
            # #3382: the canonical USER subject is CP-issued in the exact
            # `sub_<32 lowercase hex>` form. The Engine's own
            # `_parse_subject_id` accepts a broader safe-identifier shape, so
            # this narrower grammar is the canonical lane's contract check.
            validate_canonical_subject_id(subject_id)

        if run.intent.execution_mode is ExecutionMode.CLOUD:
            self._validate_cloud_lease(run, lease)
            if run.status is not ClawRunStatus.PREPARING:
                raise P01AdapterError(
                    "cloud_run_not_prepared",
                    "Cloud Claw run must be in PREPARING after workspace allocation.",
                    dispatch_class=P01DispatchClass.NOT_DISPATCHED,
                )
        else:
            if lease is not None:
                raise P01AdapterError(
                    "unexpected_cloud_lease",
                    "Local Claw run must not receive a cloud sandbox lease.",
                    dispatch_class=P01DispatchClass.NOT_DISPATCHED,
                )
            if run.status is ClawRunStatus.QUEUED:
                run.transition(ClawRunStatus.PREPARING, summary="P01 실행 준비")
            elif run.status is not ClawRunStatus.PREPARING:
                raise P01AdapterError(
                    "local_run_not_preparable",
                    f"Local Claw run cannot prepare P01 from {run.status.value}.",
                    dispatch_class=P01DispatchClass.NOT_DISPATCHED,
                )

        trace_id = _trace_id_for(run)
        execution_request = ExecutionRequest(
            agent=_agent_profile(
                product_tier or self._product_tier,
                selected_model_id=selected_model_id,
                central_route_model_id=central_route_model_id,
                conversation_options=conversation_options,
                identity_tier_id=identity_tier_id,
            ),
            messages=({"role": "user", "content": run.intent.task},),
            session_id=run.run_id,
            additional_system_context=additional_system_context,
            trace_id=trace_id,
        )
        context = ExecutionContext(
            trace_id=trace_id,
            idempotency_key=None,
            timeout_seconds=self._timeout_seconds,
        )
        desktop_plan = None
        desktop_arguments = None
        if sum(bool(flag) for flag in (pc_drive_query, pc_files_query, desktop_capture, pc_browser_query)) > 1:
            raise P01AdapterError(
                "conflicting_pc_observation",
                "PC drive query, PC file tools and desktop capture cannot run in one turn.",
                dispatch_class=P01DispatchClass.NOT_DISPATCHED,
            )
        if pc_browser_query:
            from padiem_ai_core.agent_planner import AgentPlan, AgentPlanStep
            from padiem_ai_core.pc_device_identity import is_pc_device_id
            if not subject_id or not is_pc_device_id(pc_browser_device_id):
                raise P01AdapterError(
                    "pc_browser_owner_required", "Browser tools require the verified owner PC.",
                    dispatch_class=P01DispatchClass.NOT_DISPATCHED,
                )
            desktop_plan = AgentPlan(
                agent_id="agent:padiem:claw-pc-query@1",
                steps=tuple(AgentPlanStep(step_id=op, objective="Use the owner PC browser: " + op,
                                         tool_id="claw.pc." + op)
                            for op in ("browser_open", "browser_read", "browser_screenshot", "browser_act")),
            )
            desktop_arguments = {"browser": {"device_id": pc_browser_device_id}}
        elif pc_files_query:
            if not subject_id:
                raise P01AdapterError(
                    "pc_files_owner_required",
                    "PC file tools require a verified canonical owner.",
                    dispatch_class=P01DispatchClass.NOT_DISPATCHED,
                )
            if pc_files_device_id is not None and (
                not isinstance(pc_files_device_id, str)
                or not 0 < len(pc_files_device_id) <= 128
                or any(ord(ch) < 33 or ord(ch) > 126 for ch in pc_files_device_id)
            ):
                raise P01AdapterError(
                    "pc_files_device_invalid",
                    "PC file tools received an invalid selected device.",
                    dispatch_class=P01DispatchClass.NOT_DISPATCHED,
                )
            from padiem_ai_core.agent_planner import AgentPlan, AgentPlanStep
            desktop_plan = AgentPlan(
                agent_id="agent:padiem:claw-pc-query@1",
                steps=(
                    AgentPlanStep(
                        step_id="list_files",
                        objective="List the approved folder on the verified owner PC",
                        tool_id="claw.pc.list_files",
                    ),
                    AgentPlanStep(
                        step_id="read_file",
                        objective="Read the requested UTF-8 text file",
                        tool_id="claw.pc.read_file",
                    ),
                ),
            )
            if pc_files_device_id is not None:
                desktop_arguments = {"files": {"device_id": pc_files_device_id}}
        if pc_drive_query:
            if not subject_id:
                raise P01AdapterError(
                    "pc_query_owner_required",
                    "PC drive query requires a verified canonical owner.",
                    dispatch_class=P01DispatchClass.NOT_DISPATCHED,
                )
            from padiem_ai_core.agent_planner import AgentPlan, AgentPlanStep
            desktop_plan = AgentPlan(
                agent_id="agent:padiem:claw-pc-query@1",
                steps=(AgentPlanStep(
                    step_id="query_drives", objective="Query verified PC filesystem drives",
                    tool_id="claw.pc.query_drives",
                ),),
            )
            if desktop_device_id is not None:
                # The route already verified this selection against the Mesh
                # execution target; the plan carries it unchanged so the Engine
                # dispatches to exactly the PC the answer context named.
                desktop_arguments = {
                    "query_drives": {"device_id": desktop_device_id},
                }
        if desktop_capture:
            if not subject_id:
                raise P01AdapterError(
                    "desktop_owner_required",
                    "Desktop capture requires a verified canonical owner.",
                    dispatch_class=P01DispatchClass.NOT_DISPATCHED,
                )
            from padiem_ai_core.agent_planner import AgentPlan, AgentPlanStep
            desktop_plan = AgentPlan(
                agent_id="agent:padiem:claw-desktop@1",
                steps=(AgentPlanStep(
                    step_id="capture", objective="Observe the verified PC screen",
                    tool_id="claw.desktop.capture",
                ),),
            )
            desktop_arguments = {"capture": (
                {"device_id": desktop_device_id}
                if desktop_device_id is not None else {"use_pinned_device": True}
            )}
        orchestration_request = OrchestrationRequest(
            execution_request=execution_request,
            context=context,
            app_id=P01_APP_ID,
            subject_id=subject_id,
            agent_plan=desktop_plan,
            tool_arguments=desktop_arguments,
            pc_action_context=tuple(dict(item) for item in (pc_action_context or ())),
            pc_delegation=pc_delegation,
        )
        return P01RequestBundle(
            execution_request=execution_request,
            context=context,
            orchestration_request=orchestration_request,
        )

    def _validate_cloud_lease(self, run: ClawRun, lease: SandboxLease | None) -> None:
        if lease is None:
            raise P01AdapterError(
                "cloud_lease_required",
                "Cloud Claw run requires an active sandbox lease before P01 handoff.",
                dispatch_class=P01DispatchClass.NOT_DISPATCHED,
            )
        if lease.run_id != run.run_id:
            raise P01AdapterError(
                "cloud_lease_run_mismatch",
                "Sandbox lease does not belong to this Claw run.",
                dispatch_class=P01DispatchClass.NOT_DISPATCHED,
            )
        if lease.execution_mode is not ExecutionMode.CLOUD:
            raise P01AdapterError(
                "cloud_lease_mode_mismatch",
                "Sandbox lease is not a cloud execution lease.",
                dispatch_class=P01DispatchClass.NOT_DISPATCHED,
            )
        if lease.state is not SandboxLeaseState.RESERVED:
            raise P01AdapterError(
                "cloud_lease_inactive",
                "Sandbox lease must be active before P01 handoff.",
                dispatch_class=P01DispatchClass.NOT_DISPATCHED,
            )
        now = self._clock()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise P01AdapterError(
                "invalid_clock",
                "Sandbox lease validation clock must be timezone-aware.",
                dispatch_class=P01DispatchClass.NOT_DISPATCHED,
            )
        if now.astimezone(timezone.utc) >= lease.expires_at:
            raise P01AdapterError(
                "cloud_lease_expired",
                "Sandbox lease expired before P01 handoff.",
                dispatch_class=P01DispatchClass.NOT_DISPATCHED,
            )


class ClawOrchestrationProjector:
    """Project canonical P01 events into B54 product lifecycle state.

    P01 event semantics stay authoritative. B54 only projects a small set of
    user-visible states and rejects mismatched, out-of-order, or resurrecting
    events.
    """

    def __init__(self, run: ClawRun, *, trace_id: str, app_id: str = P01_APP_ID) -> None:
        if run.status is not ClawRunStatus.PREPARING:
            raise P01ProjectionError(
                "run_not_preparing",
                "Claw run must be PREPARING before P01 event projection.",
                dispatch_class=P01DispatchClass.NOT_DISPATCHED,
            )
        self._run = run
        self._trace_id = trace_id
        self._app_id = app_id
        self._p01_run_id: str | None = None
        self._last_sequence = 0
        self._seen_events: dict[str, tuple[object, ...]] = {}

    @property
    def p01_run_id(self) -> str | None:
        return self._p01_run_id

    @property
    def event_count(self) -> int:
        return len(self._seen_events)

    def consume(self, event: OrchestrationEvent) -> RunProjection:
        # consume() is only reached after the Engine returned a result, so every
        # projection failure here is post-dispatch and never refundable (#2226).
        if not isinstance(event, OrchestrationEvent):
            raise P01ProjectionError(
                "invalid_event",
                "Expected canonical P01 OrchestrationEvent.",
                dispatch_class=P01DispatchClass.DISPATCHED,
            )
        if event.trace_id != self._trace_id or event.app_id != self._app_id:
            raise P01ProjectionError(
                "event_correlation_mismatch",
                "P01 event does not match the Claw trace/app correlation.",
                dispatch_class=P01DispatchClass.DISPATCHED,
            )

        fingerprint = self._event_fingerprint(event)
        seen = self._seen_events.get(event.event_id)
        if seen is not None:
            if seen != fingerprint:
                raise P01ProjectionError(
                    "event_id_reuse_conflict",
                    "P01 event_id was reused with different lifecycle data.",
                    dispatch_class=P01DispatchClass.DISPATCHED,
                )
            return self._run.projection()

        if self._p01_run_id is None:
            if event.kind is not OrchestrationEventKind.RUN_STARTED or event.sequence != 1:
                raise P01ProjectionError(
                    "missing_run_started",
                    "First P01 event must be RUN_STARTED at sequence 1.",
                    dispatch_class=P01DispatchClass.DISPATCHED,
                )
            self._p01_run_id = event.run_id
        elif event.run_id != self._p01_run_id:
            raise P01ProjectionError(
                "p01_run_mismatch",
                "P01 event belongs to a different orchestration run.",
                dispatch_class=P01DispatchClass.DISPATCHED,
            )

        expected_sequence = self._last_sequence + 1
        if event.sequence != expected_sequence:
            raise P01ProjectionError(
                "event_sequence_gap",
                "P01 event sequence must be contiguous and monotonic.",
                dispatch_class=P01DispatchClass.DISPATCHED,
            )

        try:
            self._project_kind(event)
        except RunStateError:
            raise P01ProjectionError(
                "invalid_event_transition",
                "P01 event is incompatible with the current Claw lifecycle state.",
                dispatch_class=P01DispatchClass.DISPATCHED,
            ) from None
        self._last_sequence = event.sequence
        self._seen_events[event.event_id] = fingerprint
        return self._run.projection()

    @staticmethod
    def _event_fingerprint(event: OrchestrationEvent) -> tuple[object, ...]:
        return (
            event.run_id,
            event.trace_id,
            event.app_id,
            event.kind.value,
            event.sequence,
            event.timestamp_iso,
            event.message,
            tuple(sorted(event.metadata.items())),
        )

    def _project_kind(self, event: OrchestrationEvent) -> None:
        kind = event.kind
        if self._run.terminal:
            raise P01ProjectionError(
                "terminal_run_event",
                "Late P01 event cannot resurrect or mutate a terminal Claw run.",
                dispatch_class=P01DispatchClass.DISPATCHED,
            )

        if kind is OrchestrationEventKind.RUN_STARTED:
            self._run.transition(ClawRunStatus.RUNNING, summary="P01 실행 시작")
        elif kind is OrchestrationEventKind.APPROVAL_PAUSED:
            self._run.transition(
                ClawRunStatus.WAITING_APPROVAL,
                summary=(event.message or "사용자 승인 대기"),
            )
        elif kind is OrchestrationEventKind.RUN_RESUMED:
            self._run.transition(
                ClawRunStatus.RUNNING,
                summary=(event.message or "승인 후 실행 재개"),
            )
        elif kind is OrchestrationEventKind.RUN_COMPLETED:
            self._run.transition(
                ClawRunStatus.COMPLETED,
                summary=(event.message or "작업 완료"),
            )
        elif kind is OrchestrationEventKind.RUN_FAILED:
            self._run.transition(
                ClawRunStatus.FAILED,
                summary=(event.message or "P01 실행 실패"),
            )
        elif kind is OrchestrationEventKind.RUN_CANCELLED:
            self._run.transition(
                ClawRunStatus.CANCELLED,
                summary=(event.message or "작업 취소"),
            )


class P01CoreOrchestrationAdapter:
    def __init__(
        self,
        runner: P01OrchestrationPort,
        *,
        request_factory: P01RequestFactory | None = None,
        allow_subject_identity: bool = False,
    ) -> None:
        run_method = getattr(runner, "run", None)
        if not callable(run_method):
            raise P01AdapterError(
                "invalid_runner",
                "P01 runner must expose async run(request).",
                dispatch_class=P01DispatchClass.NOT_DISPATCHED,
            )
        if not isinstance(allow_subject_identity, bool):
            raise P01AdapterError(
                "invalid_subject_lane",
                "P01 subject identity lane must be a boolean.",
                dispatch_class=P01DispatchClass.NOT_DISPATCHED,
            )
        self._runner = runner
        self._factory = request_factory or P01RequestFactory(
            allow_subject_identity=allow_subject_identity
        )
        # #3382: the canonical USER lane must reach the wire serializer too —
        # the Engine client's blanket subject rejection is relaxed only when
        # this same flag is on, so factory and client can never disagree.
        enable_subject_identity = getattr(runner, "enable_subject_identity", None)
        if callable(enable_subject_identity):
            enable_subject_identity(allow_subject_identity)
        self._allow_subject_identity = allow_subject_identity

    @property
    def subject_identity_lane(self) -> bool:
        """True when this adapter may carry a canonical USER subject (#3382)."""

        return self._allow_subject_identity

    async def execute(
        self,
        run: ClawRun,
        *,
        lease: SandboxLease | None = None,
        product_tier: ProductTierLabel | None = None,
        subject_id: str | None = None,
        selected_model_id: str | None = None,
        central_route_model_id: str | None = None,
        conversation_options: ConversationTurnOptions | None = None,
        additional_system_context: str | None = None,
        pc_action_context: Sequence[Mapping[str, Any]] | None = None,
        pc_delegation: Mapping[str, Any] | None = None,
        desktop_capture: bool = False,
        desktop_device_id: str | None = None,
        pc_drive_query: bool = False,
        pc_files_query: bool = False,
        pc_files_device_id: str | None = None,
        pc_browser_query: bool = False,
        pc_browser_device_id: str | None = None,
        identity_tier_id: str | None = None,
        on_event: Callable[[OrchestrationEvent], Awaitable[None]] | None = None,
        on_pc_progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> ClawOrchestrationOutcome:
        try:
            bundle = self._factory.build(
                run,
                lease=lease,
                product_tier=product_tier,
                subject_id=subject_id,
                selected_model_id=selected_model_id,
                central_route_model_id=central_route_model_id,
                conversation_options=conversation_options,
                additional_system_context=additional_system_context,
                pc_action_context=pc_action_context,
                pc_delegation=pc_delegation,
                desktop_capture=desktop_capture,
                desktop_device_id=desktop_device_id,
                pc_drive_query=pc_drive_query,
                pc_files_query=pc_files_query,
                pc_files_device_id=pc_files_device_id,
                pc_browser_query=pc_browser_query,
                pc_browser_device_id=pc_browser_device_id,
                identity_tier_id=identity_tier_id,
            )
            projector = ClawOrchestrationProjector(
                run,
                trace_id=bundle.context.trace_id,
                app_id=bundle.orchestration_request.app_id,
            )
            # #3930: live events are opt-in. Existing execute()/run() remains
            # byte-for-byte compatible when no observer was provided.
            live_terminal: OrchestrationEvent | None = None
            if on_event is None:
                port_result = await self._runner.run(bundle.orchestration_request)
            else:
                run_stream = getattr(self._runner, "run_stream", None)
                if not callable(run_stream):
                    raise P01AdapterError(
                        "p01_stream_unavailable",
                        "The canonical P01 runner has no live stream capability.",
                        dispatch_class=P01DispatchClass.NOT_DISPATCHED,
                    )
                terminal_kinds = {
                    OrchestrationEventKind.RUN_COMPLETED,
                    OrchestrationEventKind.RUN_FAILED,
                    OrchestrationEventKind.RUN_CANCELLED,
                    OrchestrationEventKind.APPROVAL_PAUSED,
                }

                async def project_live_event(event: OrchestrationEvent) -> None:
                    nonlocal live_terminal
                    # Source-only Core event: never expose its message/metadata
                    # directly from this server-owned observer boundary.
                    projector.consume(event)
                    if event.kind in terminal_kinds:
                        live_terminal = event
                    else:
                        await on_event(event)

                stream_options = {"on_event": project_live_event}
                if on_pc_progress is not None:
                    stream_options["on_pc_progress"] = on_pc_progress
                port_result = await run_stream(bundle.orchestration_request, **stream_options)
            approval_pause_wire: EngineApprovalPauseWire | None = None
            if isinstance(port_result, P01PausedWireResult):
                approval_pause_wire = port_result.wire
                port_result = port_result.result
            result = port_result
            if not isinstance(result, OrchestrationResult):
                raise P01AdapterError(
                    "invalid_p01_result",
                    "P01 runner returned an invalid orchestration result.",
                    dispatch_class=P01DispatchClass.DISPATCHED,
                )
            self._validate_result_correlation(run, bundle, result)
            for event in result.events:
                projector.consume(event)
            # A completed Engine response carries only retrospectively available
            # canonical events. Never call these live stages; bound the export and
            # erase free-form event text/metadata at this server trust boundary.
            history: tuple[dict[str, object], ...] = ()
            if 0 < len(result.events) <= 128:
                seen_ids: set[str] = set()
                clean_events: list[dict[str, object]] = []
                for event in result.events:
                    if event.event_id in seen_ids:
                        continue  # projector already validated identical replay
                    seen_ids.add(event.event_id)
                    clean_events.append({
                        "event_id": event.event_id,
                        "run_id": event.run_id,
                        "trace_id": event.trace_id,
                        "app_id": event.app_id,
                        "kind": event.kind.value,
                        "sequence": event.sequence,
                        "timestamp_iso": event.timestamp_iso,
                    })
                history = tuple(clean_events)

            if not run.terminal and run.status is not ClawRunStatus.WAITING_APPROVAL:
                raise P01AdapterError(
                    "incomplete_p01_lifecycle",
                    "P01 result ended without terminal or approval-paused lifecycle evidence.",
                    dispatch_class=P01DispatchClass.DISPATCHED,
                )
            if run.status is ClawRunStatus.WAITING_APPROVAL:
                if approval_pause_wire is None or not approval_pause_wire.continuation_ref:
                    # A paused Claw run without the Engine-issued continuation
                    # identity cannot be resumed truthfully; fail closed (#2946).
                    raise P01AdapterError(
                        "missing_continuation_ref",
                        "P01 approval pause arrived without an Engine-issued continuation reference.",
                        dispatch_class=P01DispatchClass.DISPATCHED,
                        failure_detail=P01_FAILURE_DETAIL_CONTRACT,
                    )
                pause_id = approval_pause_wire.approval_pause.get("continuation_id")
                pause_expires_at = approval_pause_wire.approval_pause.get("expires_at")
                if not isinstance(pause_id, str) or not pause_id:
                    # #2956: a pause without its Engine-issued identity cannot
                    # form a durable owner-scoped handoff; fail closed.
                    raise P01AdapterError(
                        "missing_pause_id",
                        "P01 approval pause arrived without an Engine-issued pause identity.",
                        dispatch_class=P01DispatchClass.DISPATCHED,
                        failure_detail=P01_FAILURE_DETAIL_CONTRACT,
                    )
                if not isinstance(pause_expires_at, str) or not pause_expires_at:
                    raise P01AdapterError(
                        "missing_pause_expires_at",
                        "P01 approval pause arrived without an Engine-issued expiry.",
                        dispatch_class=P01DispatchClass.DISPATCHED,
                        failure_detail=P01_FAILURE_DETAIL_CONTRACT,
                    )
            elif approval_pause_wire is not None:
                raise P01AdapterError(
                    "continuation_without_pause",
                    "P01 returned Engine continuation identity without WAITING_APPROVAL lifecycle state.",
                    dispatch_class=P01DispatchClass.DISPATCHED,
                    failure_detail=P01_FAILURE_DETAIL_CONTRACT,
                )

            if on_event is not None:
                if live_terminal is None or not result.events or result.events[-1] != live_terminal:
                    raise P01AdapterError(
                        "p01_live_terminal_mismatch",
                        "Live P01 event did not match the verified terminal result.",
                        dispatch_class=P01DispatchClass.DISPATCHED,
                        failure_detail=P01_FAILURE_DETAIL_CONTRACT,
                    )
                await on_event(live_terminal)

            answer = (
                result.execution_result.answer
                if run.status is ClawRunStatus.COMPLETED
                else None
            )
            if run.status is ClawRunStatus.WAITING_APPROVAL:
                assert approval_pause_wire is not None
                return ClawOrchestrationOutcome(
                    projection=run.projection(),
                    answer=answer,
                    p01_run_id=projector.p01_run_id,
                    p01_event_count=projector.event_count,
                    continuation_ref=approval_pause_wire.continuation_ref,
                    pause_id=str(approval_pause_wire.approval_pause.get("continuation_id")),
                    pause_expires_at=str(approval_pause_wire.approval_pause.get("expires_at")),
                    trusted_request=_trusted_p01_request_snapshot(bundle),
                )
            return ClawOrchestrationOutcome(
                projection=run.projection(),
                answer=answer,
                p01_run_id=projector.p01_run_id,
                p01_event_count=projector.event_count,
                continuation_ref=None,
                # #3655: thread the existing B14 route metadata through for
                # the canary evidence seam; None values stay None.
                selected_route_id=result.execution_result.route.selected_route_id,
                provider_attempt_count=result.execution_result.route.attempt_count,
                fallback_used=result.execution_result.route.fallback_used,
                p01_event_history=history,
            )
        except asyncio.CancelledError:
            self._cancel_run_if_possible(run)
            raise
        except P01AdapterError:
            self._fail_run_if_possible(run)
            raise
        except (RunStateError, ValueError):
            self._fail_run_if_possible(run)
            raise P01AdapterError(
                "p01_contract_failure",
                "P01 orchestration contract could not be safely projected.",
                failure_detail=P01_FAILURE_DETAIL_CONTRACT,
            ) from None
        except Exception:
            self._fail_run_if_possible(run)
            raise P01AdapterError(
                "p01_execution_failed",
                "P01 orchestration failed without a safe product result.",
                failure_detail=P01_FAILURE_DETAIL_UNKNOWN,
            ) from None

    @staticmethod
    def _validate_result_correlation(
        run: ClawRun,
        bundle: P01RequestBundle,
        result: OrchestrationResult,
    ) -> None:
        expected_trace = bundle.context.trace_id
        expected_app = bundle.orchestration_request.app_id
        metadata = result.execution_result.metadata
        if (
            result.context.trace_id != expected_trace
            or result.app_id != expected_app
            or metadata.trace_id != expected_trace
            or metadata.app_id != expected_app
            or metadata.agent_id != P01_AGENT_ID
            or metadata.session_id != run.run_id
        ):
            raise P01AdapterError(
                "p01_result_correlation_mismatch",
                "P01 result does not match the trusted Claw run correlation.",
                dispatch_class=P01DispatchClass.DISPATCHED,
            )

    @staticmethod
    def _cancel_run_if_possible(run: ClawRun) -> None:
        if run.terminal:
            return
        if run.status in {
            ClawRunStatus.QUEUED,
            ClawRunStatus.PREPARING,
            ClawRunStatus.RUNNING,
            ClawRunStatus.WAITING_APPROVAL,
        }:
            try:
                run.transition(
                    ClawRunStatus.CANCELLED,
                    summary="P01 실행이 취소되었습니다.",
                )
            except RunStateError:
                pass

    @staticmethod
    def _fail_run_if_possible(run: ClawRun) -> None:
        if run.terminal:
            return
        if run.status in {
            ClawRunStatus.QUEUED,
            ClawRunStatus.PREPARING,
            ClawRunStatus.RUNNING,
            ClawRunStatus.WAITING_APPROVAL,
        }:
            try:
                run.transition(
                    ClawRunStatus.FAILED,
                    summary="P01 실행을 안전하게 완료하지 못했습니다.",
                )
            except RunStateError:
                pass
