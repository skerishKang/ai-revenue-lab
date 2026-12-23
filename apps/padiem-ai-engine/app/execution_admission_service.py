"""Trusted execution-admission enforcement for Engine orchestration runs.

This service is source-only and product-neutral. It composes the accepted
canonical idempotency/continuation service with the #1241 trusted admission gate,
persisting the validated run admission into any approval continuation issued by
that admitted execution and enforcing fresh non-widening resume admission before
any continuation claim or Core resume.

The canonical Worker source now wires this service through the reviewed
Control Plane private binding. Live Production availability is still a
separate activation gate: a missing/malformed adapter fails closed before Core
dispatch and the capability manifest remains DEFERRED until live evidence.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import re
import secrets
from collections.abc import Mapping
from contextvars import ContextVar, Token
from time import perf_counter
from typing import Any

from padiem_ai_core import (
    ExecutionContext,
    OrchestrationError,
    OrchestrationRequest,
    OrchestrationResumeRequest,
    OrchestrationRunner,
)
from padiem_ai_core.execution_runtime import (
    last_b14_duration_ms,
    reset_b14_duration_ms,
)
from padiem_ai_core.dispatch_evidence import (
    ExecutionDispatchEvidence,
    activate_execution_dispatch_evidence,
    reset_execution_dispatch_evidence,
)

from app.continuation_binding import IdentityBoundContinuationRecord
from app.continuation_identity import (
    build_continuation_execution_identity,
    continuation_identity_matches,
)
from app.engine_timing import EngineTiming
from app.execution_admission import ExecutionAdmissionError, ExecutionAdmissionRequest
from app.execution_admission_gate import resolve_and_require_trusted_admission
from app.execution_admission_resume import (
    ORCHESTRATION_RESUME_CAPABILITY,
    OriginalAdmissionBinding,
    require_non_widening_resume_admission,
)
from app.idempotency_identity import (
    reset_canonical_idempotency_fingerprint,
    set_canonical_idempotency_fingerprint,
)
from app.orchestration_idempotency_service import (
    CanonicalIdempotencyOrchestrationEngineService,
    _initial_execution_fingerprint,
)
from app.orchestration_identity_service import (
    _RESUME_ALLOWED_FIELDS,
    _reject_unknown_fields,
    _wire_allowed_fields,
)
from app.orchestration_service import (
    _canonical_pc_plan,
    _parse_agent_plan,
    _parse_approval_decision_submission,
    _parse_continuation_ref,
    _parse_orchestration_options,
    _parse_recovery_policy,
    _pc_outcome_fields,
    _pc_query_selected_device,
    _validated_pc_tool_arguments,
    bind_verified_approval_to_tool_authorization,
)
from app.service import (
    ServiceContractError,
    ServiceResponse,
    _service_error,
    build_execution_request,
)
from app.swallowed_failure_log import log_swallowed_failure
from app.tool_projection import EngineToolProjectionError
from app.usage_lifecycle import build_terminal_usage_receipt, is_idempotency_replay

_LOG = logging.getLogger(__name__)

ORCHESTRATION_RUN_CAPABILITY = "orchestration.run"


_ACTIVE_ORIGINAL_ADMISSION: ContextVar[OriginalAdmissionBinding | None] = ContextVar(
    "padiem_engine_active_original_admission",
    default=None,
)
_ACTIVE_TERMINAL_RESULT: ContextVar[Any | None] = ContextVar(
    "padiem_engine_active_terminal_result",
    default=None,
)


_SAFE_TIMING_TRACE = re.compile(r"^[A-Za-z0-9_.:-]{1,125}$")


def _timing_tokens(payload: Any) -> tuple[str, str]:
    """Bounded correlation tokens for the stage line; never request content."""

    if not isinstance(payload, Mapping):
        return "none", "none"
    session_id = payload.get("session_id")
    run_token = (
        hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:16]
        if isinstance(session_id, str) and session_id
        else "none"
    )
    trace = payload.get("trace_id")
    if trace is None:
        context = payload.get("execution_context")
        if isinstance(context, Mapping):
            trace = context.get("trace_id")
    if (
        not isinstance(trace, str)
        or not _SAFE_TIMING_TRACE.fullmatch(trace)
        or "chat_pcq_" in trace
    ):
        trace = "none"
    return run_token, trace


def _usage_reservation_identity(*, app_id: str, idempotency_key: str | None) -> str:
    """Return one server-owned usage occurrence identity.

    A validated Engine idempotency key keeps the usage reservation stable across
    replay. Without one, each request occurrence must reserve independently even
    when the material execution fingerprint is identical.
    """

    if idempotency_key is None:
        return f"occ-{secrets.token_hex(24)}"
    digest = hashlib.sha256(
        f"engine-usage-occurrence-v1|{app_id}|{idempotency_key}".encode("utf-8")
    ).hexdigest()
    return f"idem-{digest}"


def _run_admission_request(payload: Any) -> ExecutionAdmissionRequest | None:
    """Build a server-owned admission query only for an otherwise parseable run.

    The request fingerprint is the canonical material logical-execution identity
    from #1235/#1594. Client entitlement/plan/credit/allow fields are not inputs
    and remain rejected by the Engine orchestration wire contract.
    """

    if not isinstance(payload, Mapping):
        return None
    try:
        _reject_unknown_fields(payload, allowed=_wire_allowed_fields(payload))
        fingerprint = _initial_execution_fingerprint(payload)
        if fingerprint is None:
            return None
        _, _, _, subject_id, _, _ = _parse_orchestration_options(payload)
        app_id = payload.get("app_id")
        if not isinstance(app_id, str) or not app_id.strip():
            return None
        _, exec_req, ctx = build_execution_request(
            {
                k: payload[k]
                for k in (
                    "app_id",
                    "agent",
                    "messages",
                    "session_id",
                    "additional_system_context",
                    "trace_id",
                    "execution_context",
                )
                if k in payload
            }
        )
        return ExecutionAdmissionRequest(
            app_id=app_id,
            subject_id=subject_id,
            capability=ORCHESTRATION_RUN_CAPABILITY,
            trace_id=exec_req.trace_id,
            request_fingerprint=fingerprint,
            usage_reservation_identity=_usage_reservation_identity(
                app_id=app_id,
                idempotency_key=ctx.idempotency_key if ctx is not None else None,
            ),
        )
    except (ServiceContractError, ExecutionAdmissionError, TypeError, ValueError):
        return None


def _resume_admission_request(payload: Any) -> ExecutionAdmissionRequest | None:
    """Build a server-owned resume admission query from validated resume wire data."""

    if not isinstance(payload, Mapping):
        return None
    try:
        _reject_unknown_fields(payload, allowed=_RESUME_ALLOWED_FIELDS)
        fingerprint = _initial_execution_fingerprint(payload)
        if fingerprint is None:
            return None
        _, _, _, subject_id, _, _ = _parse_orchestration_options(payload)
        app_id = payload.get("app_id")
        if not isinstance(app_id, str) or not app_id.strip():
            return None
        return ExecutionAdmissionRequest(
            app_id=app_id,
            subject_id=subject_id,
            capability=ORCHESTRATION_RESUME_CAPABILITY,
            request_fingerprint=fingerprint,
        )
    except (ServiceContractError, ExecutionAdmissionError, TypeError, ValueError):
        return None


def _loose_run_would_execute(payload: Any) -> bool:
    """Detect whether the identity service would reach Core for this payload.

    The admission service uses strict parsing for its fingerprint, while the
    underlying identity service historically coerces ``max_retries`` via ``int()``
    and evidence flags via ``bool()`` without validating ``subject_id``. When
    strict admission binding cannot be built but loose validation would still
    execute Core, delegating to ``super()`` would bypass trusted admission.
    This helper detects that bypass case so the caller can fail closed.
    판정 오류는 실행될 요청으로 보고 막는다(#10034).
    """

    try:
        if not isinstance(payload, Mapping):
            return False
        _reject_unknown_fields(payload, allowed=_wire_allowed_fields(payload))
        app_id = payload.get("app_id")
        if not isinstance(app_id, str) or not app_id.strip():
            return False
        _, exec_req, ctx = build_execution_request(
            {
                k: payload[k]
                for k in (
                    "app_id",
                    "agent",
                    "messages",
                    "session_id",
                    "additional_system_context",
                    "trace_id",
                    "execution_context",
                )
                if k in payload
            }
        )
        if ctx is None:
            # Super fills a default context and continues toward Core.
            pass
        # Loose plan/recovery parsing mirrors IdentityBoundOrchestrationEngineService.
        _parse_agent_plan(payload.get("agent_plan"))
        _parse_recovery_policy(payload.get("recovery_policy"))
        int(payload.get("max_retries", 3))
        bool(payload.get("require_evidence", False))
        bool(payload.get("require_verification", False))
        # A PC target that fails the closed validation makes the identity
        # service answer 400 before Core, so it must not read as an admission
        # bypass. The shared validator is the only PC parser used here.
        _validated_pc_tool_arguments(payload)
        return True
    except ServiceContractError as exc:
        # A malformed request is a wire-validation error, not a failed check:
        # keep the existing contract response from super() instead of masking
        # it behind entitlement status.
        log_swallowed_failure(
            _LOG, event="execution_admission_service",
            stage="loose_run_check", exc=exc)
        return False
    except Exception as exc:
        # #10034: an error during this check must fail closed. Report the payload
        # as one that would execute so the caller refuses it with 403.
        log_swallowed_failure(
            _LOG, event="execution_admission_service",
            stage="loose_run_check", exc=exc)
        return True


class AdmissionBoundOrchestrationEngineService(CanonicalIdempotencyOrchestrationEngineService):
    """Require trusted server admission before orchestration run and resume."""

    def __init__(self, *args: Any, admission_adapter: Any | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._admission_adapter = admission_adapter

    async def _record_terminal_usage(
        self,
        original: OriginalAdmissionBinding,
        *,
        outcome: str,
        result: Any | None = None,
    ) -> None:
        if original.usage_reservation is None:
            return
        recorder = getattr(self._admission_adapter, "record_usage_receipt", None)
        if not callable(recorder):
            raise ExecutionAdmissionError(
                "entitlement_unavailable",
                "Control Plane usage receipt authority is unavailable.",
                status_code=503,
            )
        receipt = build_terminal_usage_receipt(original, outcome=outcome, result=result)
        pending = recorder(receipt)
        if inspect.isawaitable(pending):
            await pending

    async def _timed_record_terminal_usage(
        self,
        timing: EngineTiming,
        original: OriginalAdmissionBinding,
        *,
        outcome: str,
        result: Any | None = None,
    ) -> None:
        started_at = perf_counter()
        try:
            await self._record_terminal_usage(
                original, outcome=outcome, result=result
            )
        finally:
            timing.add_receipt_since(started_at)

    @staticmethod
    def _receipt_error(exc: ExecutionAdmissionError):
        return _service_error(
            exc.code,
            exc.safe_message,
            status_code=exc.status_code,
            retryable=exc.status_code >= 500,
        )

    async def _identity_orchestration_body(
        self,
        result: Any,
        *,
        request: OrchestrationRequest,
    ) -> dict[str, Any]:
        body = result.to_public_dict()
        body.update(_pc_outcome_fields(getattr(request, "agent_step_driver", None)))
        pause = result.approval_pause
        if pause is None:
            _ACTIVE_TERMINAL_RESULT.set(result)
            return body
        if self._approval_decision_verifier is None or not self._continuation_store_is_explicit:
            await self._abort_idempotency(
                app_id=request.app_id,
                context=result.context,
                reason="approval_continuation_unavailable",
            )
            raise ServiceContractError(
                "approval_verification_unavailable",
                "Approval continuation requires trusted verification and an explicit continuation store.",
                status_code=503,
            )
        if pause.trace_id is None:
            await self._abort_idempotency(
                app_id=request.app_id,
                context=result.context,
                reason="invalid_continuation",
            )
            raise ServiceContractError(
                "invalid_continuation",
                "Approval pause is missing trusted continuation identity.",
                status_code=500,
            )
        from app.continuation_identity import build_continuation_execution_identity as _build_identity

        identity = _build_identity(
            app_id=request.app_id,
            request=request.execution_request,
            context=result.context,
            subject_id=request.subject_id,
            plan=result.plan if result.plan is not None else request.agent_plan,
            recovery_policy=request.recovery_policy,
            max_retries=request.max_retries,
            require_evidence=request.require_evidence,
            require_verification=request.require_verification,
        )
        original = _ACTIVE_ORIGINAL_ADMISSION.get()
        if not isinstance(original, OriginalAdmissionBinding):
            # Admission-aware Worker activation must never issue a new unbound
            # approval continuation. Fail closed instead of silently dropping
            # required original-admission evidence.
            await self._abort_idempotency(
                app_id=request.app_id,
                context=result.context,
                reason="continuation_issue_failed",
            )
            raise ServiceContractError(
                "entitlement_unavailable",
                "Trusted execution admission is required to issue an approval continuation.",
                status_code=503,
            )
        try:
            body["continuation_ref"] = await self._continuation_call(
                "issue",
                app_id=request.app_id,
                pause=pause,
                execution_identity=identity,
                original_admission=original,
            )
        except ServiceContractError:
            await self._abort_idempotency(
                app_id=request.app_id,
                context=result.context,
                reason="continuation_issue_failed",
            )
            raise
        return body

    async def orchestrate_payload(self, payload: Any):
        # Preserve the existing wire-validation response for malformed/unsupported
        # requests rather than masking contract errors behind entitlement status.
        admission_request = _run_admission_request(payload)
        if admission_request is None:
            if _loose_run_would_execute(payload):
                # Strict admission binding failed but the underlying service
                # would still execute Core (e.g. non-bool evidence flag, bool
                # max_retries, or unsafe identifier). Fail closed instead of
                # running without trusted admission.
                return _service_error(
                    "entitlement_request_mismatch",
                    "Trusted execution admission is not bound to this orchestration request.",
                    status_code=403,
                )
            return await super().orchestrate_payload(payload)

        run_token, trace_token = _timing_tokens(payload)
        timing = EngineTiming()
        reset_b14_duration_ms()
        outcome = "error"
        try:
            timing.mark("admission_start")
            try:
                admission = await resolve_and_require_trusted_admission(
                    adapter=self._admission_adapter,
                    request=admission_request,
                )
                # The generic admission contract allows an unbound decision for less
                # sensitive capabilities. Engine orchestration does not: admission
                # must explicitly bind the canonical server-derived logical request.
                if (
                    admission_request.request_fingerprint is None
                    or admission.request_fingerprint != admission_request.request_fingerprint
                ):
                    raise ExecutionAdmissionError(
                        "entitlement_request_mismatch",
                        "Trusted execution admission is not bound to this orchestration request.",
                        status_code=403,
                    )
                try:
                    binding = OriginalAdmissionBinding.from_run_admission(admission)
                except ExecutionAdmissionError as exc:
                    raise exc
            except ExecutionAdmissionError as exc:
                outcome = "refused"
                return _service_error(
                    exc.code,
                    exc.safe_message,
                    status_code=exc.status_code,
                    retryable=exc.status_code >= 500,
                )
            finally:
                timing.mark("admission_end")

            # Subject is trusted Control Plane admission, run id belongs to its
            # admission-bound logical request. Neither comes from model arguments.
            from app.claw_desktop_step_driver import CLAW_APP_ID, _ENGINE_DESKTOP_OWNER
            from app.claw_pc_query_step_driver import CHAT_APP_ID, _PC_QUERY_OWNER
            from kagent.pc_query_adapter import PC_QUERY_RUN_SCOPE
            desktop_owner = None
            pc_query_owner = None
            if binding.app_id in (CLAW_APP_ID, CHAT_APP_ID) and binding.subject_id is not None:
                run_id = payload.get("session_id") if isinstance(payload, dict) else None
                if isinstance(run_id, str) and run_id:
                    desktop_owner = (binding.subject_id, run_id)
                    # The drive plan keys the target by query_drives; the file plan
                    # uses the shared files hint. Both carry one device, taken from
                    # the same closed validation the tool projection consumes.
                    pc_target = _validated_pc_tool_arguments(payload)
                    pc_query_owner = (
                        binding.subject_id, run_id, binding.app_id,
                        _pc_query_selected_device(pc_target),
                    )
            desktop_scope_token = _ENGINE_DESKTOP_OWNER.set(desktop_owner)
            pc_query_scope_token = _PC_QUERY_OWNER.set(pc_query_owner)
            pc_run_scope_token = PC_QUERY_RUN_SCOPE.set({} if pc_query_owner else None)
            original_token: Token[OriginalAdmissionBinding | None] = _ACTIVE_ORIGINAL_ADMISSION.set(binding)
            result_token = _ACTIVE_TERMINAL_RESULT.set(None)
            dispatch_evidence = ExecutionDispatchEvidence()
            dispatch_token = activate_execution_dispatch_evidence(dispatch_evidence)
            try:
                timing.mark("core_start")
                try:
                    response = await super().orchestrate_payload(payload)
                except asyncio.CancelledError:
                    outcome = "cancelled"
                    if dispatch_evidence.dispatched:
                        try:
                            await self._timed_record_terminal_usage(
                                timing, binding, outcome="cancelled"
                            )
                        except ExecutionAdmissionError as exc:
                            outcome = "refused"
                            return self._receipt_error(exc)
                    raise
                except Exception:
                    if dispatch_evidence.dispatched:
                        await self._timed_record_terminal_usage(
                            timing, binding, outcome="failed"
                        )
                    raise
                finally:
                    timing.mark("core_end")

                terminal_result = _ACTIVE_TERMINAL_RESULT.get()
                if terminal_result is not None and (
                    dispatch_evidence.dispatched or is_idempotency_replay(terminal_result)
                ):
                    try:
                        await self._timed_record_terminal_usage(
                            timing,
                            binding,
                            outcome="succeeded",
                            result=terminal_result,
                        )
                    except ExecutionAdmissionError as exc:
                        outcome = "refused"
                        return self._receipt_error(exc)
                elif response.status_code != 200 and dispatch_evidence.dispatched:
                    try:
                        await self._timed_record_terminal_usage(
                            timing, binding, outcome="failed"
                        )
                    except ExecutionAdmissionError as exc:
                        outcome = "refused"
                        return self._receipt_error(exc)
                outcome = "ok" if response.status_code == 200 else "refused"
                return response
            finally:
                reset_execution_dispatch_evidence(dispatch_token)
                _ACTIVE_TERMINAL_RESULT.reset(result_token)
                _ACTIVE_ORIGINAL_ADMISSION.reset(original_token)
                _ENGINE_DESKTOP_OWNER.reset(desktop_scope_token)
                _PC_QUERY_OWNER.reset(pc_query_scope_token)
                PC_QUERY_RUN_SCOPE.reset(pc_run_scope_token)
        finally:
            timing.emit(
                run_hash=run_token,
                trace_id=trace_token,
                b14_ms=last_b14_duration_ms(),
                outcome=outcome,
                combined=bool(
                    getattr(
                        getattr(self, "_admission_adapter", None),
                        "combined_rpc",
                        False,
                    )
                ),
            )


    async def prepare_stream(self, **options):
        """New PC-tool general turns reuse trusted admission and usage policy."""
        try:
            payload = json.loads(bytes(options.get("body", b"")).decode("utf-8"))
        except (ValueError, TypeError):
            return await super().prepare_stream(**options)
        if not isinstance(payload, Mapping) or "pc_tools" not in payload:
            return await super().prepare_stream(**options)
        query = _run_admission_request(payload)
        if query is None:
            return _service_error("invalid_pc_tools", "PC tools context is invalid.", status_code=422)
        try:
            admission = await resolve_and_require_trusted_admission(
                adapter=self._admission_adapter, request=query,
            )
            if query.request_fingerprint is None or admission.request_fingerprint != query.request_fingerprint:
                raise ExecutionAdmissionError(
                    "entitlement_request_mismatch", "Execution admission does not match the PC turn.", status_code=403,
                )
            binding = OriginalAdmissionBinding.from_run_admission(admission)
        except ExecutionAdmissionError as exc:
            return self._receipt_error(exc)
        original_token = _ACTIVE_ORIGINAL_ADMISSION.set(binding)
        fingerprint_token = set_canonical_idempotency_fingerprint(query.request_fingerprint)
        evidence = ExecutionDispatchEvidence()
        dispatch_token = activate_execution_dispatch_evidence(evidence)
        try:
            prepared = await super().prepare_stream(**options)
            from app.orchestration_service import PreparedOrchestrationStream
            if not isinstance(prepared, PreparedOrchestrationStream):
                return prepared
            underlying = prepared.task

            async def settle():
                try:
                    result = await underlying
                    if evidence.dispatched or is_idempotency_replay(result):
                        await self._record_terminal_usage(binding, outcome="succeeded", result=result)
                    return result
                except asyncio.CancelledError:
                    if evidence.dispatched:
                        await self._record_terminal_usage(binding, outcome="cancelled")
                    raise
                except ExecutionAdmissionError as exc:
                    raise ServiceContractError(exc.code, exc.safe_message, status_code=exc.status_code) from None
                except Exception:
                    if evidence.dispatched:
                        await self._record_terminal_usage(binding, outcome="failed")
                    raise
            from dataclasses import replace
            return replace(prepared, task=asyncio.create_task(settle()))
        finally:
            reset_execution_dispatch_evidence(dispatch_token)
            reset_canonical_idempotency_fingerprint(fingerprint_token)
            _ACTIVE_ORIGINAL_ADMISSION.reset(original_token)

    async def resume_payload(self, payload: Any):  # noqa: C901 - lifecycle gate must stay linear
        """Resume only with fresh non-widening trusted admission before claim."""
        if not isinstance(payload, Mapping):
            return _service_error("invalid_request", "Request body must be an object.", status_code=400)
        try:
            _reject_unknown_fields(payload, allowed=_RESUME_ALLOWED_FIELDS)
        except ServiceContractError as exc:
            return _service_error(exc.code, exc.safe_message, status_code=exc.status_code)
        app_id = payload.get("app_id")
        if not isinstance(app_id, str) or not app_id.strip():
            return _service_error("invalid_request", "app_id must be a non-empty string.", status_code=400)
        if not self._continuation_store_is_explicit:
            return _service_error(
                "continuation_store_unavailable",
                "Approval continuation storage is unavailable.",
                status_code=503,
            )
        try:
            continuation_ref = _parse_continuation_ref(payload.get("continuation_ref"))
            record = await self._continuation_call(
                "resolve", app_id=app_id, continuation_ref=continuation_ref
            )
            if not isinstance(record, IdentityBoundContinuationRecord):
                raise ServiceContractError(
                    "continuation_store_unavailable",
                    "Approval continuation storage returned an invalid identity-bound record.",
                    status_code=503,
                )
            # #7463: 저장소 조회(never-issued 409)가 B14 가드보다 먼저. 실제 모델 실행 경로만 503.
            if not self._b14_service_bound:
                return _service_error(
                    "b14_service_unavailable",
                    "Business 14 service binding is unavailable.",
                    status_code=503,
                    retryable=True,
                )
            submission = _parse_approval_decision_submission(payload.get("decision"))
            if submission.pause_id != record.pause.pause_id:
                raise ServiceContractError(
                    "continuation_identity_mismatch",
                    "Decision does not match the server-issued continuation.",
                    status_code=409,
                )
            _, exec_req, ctx = build_execution_request(
                {
                    k: payload[k]
                    for k in (
                        "app_id",
                        "agent",
                        "messages",
                        "session_id",
                        "additional_system_context",
                        "trace_id",
                        "execution_context",
                    )
                    if k in payload
                }
            )
            if ctx is None:
                ctx = ExecutionContext(
                    trace_id=exec_req.trace_id or record.pause.trace_id or "orch_resume_trace"
                )
            plan = _parse_agent_plan(payload.get("agent_plan"))
            rec_policy = _parse_recovery_policy(payload.get("recovery_policy"))
            try:
                max_retries = int(payload.get("max_retries", 3))
            except (TypeError, ValueError):
                raise ServiceContractError(
                    "invalid_max_retries", "max_retries must be an integer."
                ) from None
            if isinstance(max_retries, bool) or not 0 <= max_retries <= 10:
                raise ServiceContractError(
                    "invalid_max_retries", "max_retries must be between 0 and 10."
                )
            require_evidence = payload.get("require_evidence", False)
            require_verification = payload.get("require_verification", False)
            if not isinstance(require_evidence, bool) or not isinstance(require_verification, bool):
                raise ServiceContractError(
                    "invalid_request", "Resume evidence flags must be booleans.", status_code=400
                )
            candidate_identity = build_continuation_execution_identity(
                app_id=app_id,
                request=exec_req,
                context=ctx,
                subject_id=payload.get("subject_id"),
                plan=plan,
                recovery_policy=rec_policy,
                max_retries=max_retries,
                require_evidence=require_evidence,
                require_verification=require_verification,
            )
            if not continuation_identity_matches(record.execution_identity, candidate_identity):
                raise ServiceContractError(
                    "continuation_identity_mismatch",
                    "Resume execution identity does not match the server-issued continuation.",
                    status_code=409,
                )
        except ServiceContractError as exc:
            return _service_error(exc.code, exc.safe_message, status_code=exc.status_code)
        except (TypeError, ValueError):
            return _service_error("invalid_request", "Resume request is invalid.", status_code=400)

        # Admission-aware gate: stored original run admission is required.
        original = record.original_admission
        if not isinstance(original, OriginalAdmissionBinding):
            return _service_error(
                "missing_entitlement",
                "Trusted execution admission is required to resume this continuation.",
                status_code=403,
            )

        resume_request = _resume_admission_request(payload)
        if resume_request is None:
            return _service_error(
                "invalid_request", "Resume request fields are invalid.", status_code=400
            )

        try:
            current = await resolve_and_require_trusted_admission(
                adapter=self._admission_adapter,
                request=resume_request,
            )
            require_non_widening_resume_admission(
                original=original,
                current=current,
                expected_request_fingerprint=resume_request.request_fingerprint,  # type: ignore[arg-type]
            )
            # The non-widening rule already requires the current resume decision
            # to bind the same canonical fingerprint as the original run. Keep an
            # explicit guard so a future rule relaxation cannot silently widen the
            # paused execution via a mismatched stored binding.
            if original.request_fingerprint != resume_request.request_fingerprint:
                raise ExecutionAdmissionError(
                    "continuation_admission_mismatch",
                    "Paused execution admission does not match the continuation request identity.",
                    status_code=409,
                )
        except ExecutionAdmissionError as exc:
            return _service_error(
                exc.code,
                exc.safe_message,
                status_code=exc.status_code,
                retryable=exc.status_code >= 500,
            )

        # Pre-mutation validation for remaining resume fields and decision
        # verification happens before claim; failures leave ACTIVE unclaimed.
        try:
            decision = await self._verify_decision(submission, pause=record.pause, app_id=app_id)
            if (
                decision.decision_id != submission.decision_id
                or decision.pause_id != submission.pause_id
                or decision.outcome is not submission.outcome
                or decision.decided_at != submission.decided_at
            ):
                raise ServiceContractError(
                    "invalid_verified_decision",
                    "Verified decision does not match the submitted decision.",
                    status_code=422,
                )
        except ServiceContractError as exc:
            return _service_error(exc.code, exc.safe_message, status_code=exc.status_code)
        except EngineToolProjectionError as exc:
            return _service_error(exc.code, exc.safe_message, status_code=exc.status_code)

        resume_tool_kwargs: dict[str, Any] = {}
        pc_driver = None
        try:
            if _canonical_pc_plan(app_id, plan) is not None:
                resume_tool_kwargs = self._tool_request_kwargs(
                    app_id=app_id, plan=plan,
                    raw_tool_arguments=payload.get("tool_arguments"), resume=True,
                )
                auth = resume_tool_kwargs.get("tool_authorization")
                if auth is not None:
                    resume_tool_kwargs["tool_authorization"] = (
                        bind_verified_approval_to_tool_authorization(
                            auth, pause=record.pause, decision=decision,
                        )
                    )
                pc_driver = self._pc_resume_driver(
                    app_id=app_id, plan=plan, exec_req=exec_req, ctx=ctx,
                    subject_id=payload.get("subject_id"), payload=payload,
                    tool_kwargs=resume_tool_kwargs,
                )
                if isinstance(pc_driver, ServiceResponse):
                    return pc_driver
        except ServiceContractError as exc:
            return _service_error(exc.code, exc.safe_message, status_code=exc.status_code)
        except EngineToolProjectionError as exc:
            return _service_error(exc.code, exc.safe_message, status_code=exc.status_code)

        # Fingerprint-scoped Core idempotency (mirrors CanonicalIdempotency service).
        fingerprint_token: Token[str | None] | None = None
        try:
            if resume_request.request_fingerprint is not None:
                fingerprint_token = set_canonical_idempotency_fingerprint(
                    resume_request.request_fingerprint
                )
        except ValueError:
            return _service_error(
                "invalid_request", "Resume request fields are invalid.", status_code=400
            )

        try:
            try:
                claimed_record = await self._continuation_call(
                    "claim", app_id=app_id, continuation_ref=record.continuation_ref
                )
                if (
                    not isinstance(claimed_record, IdentityBoundContinuationRecord)
                    or claimed_record.claim_token is None
                ):
                    raise ServiceContractError(
                        "continuation_claim_failed",
                        "Continuation claim did not return a valid claim token.",
                        status_code=503,
                    )
                record = claimed_record
            except ServiceContractError as exc:
                return _service_error(exc.code, exc.safe_message, status_code=exc.status_code)

            claim_token = record.claim_token
            assert claim_token is not None
            original_token = _ACTIVE_ORIGINAL_ADMISSION.set(original)
            dispatch_evidence = ExecutionDispatchEvidence()
            dispatch_token = activate_execution_dispatch_evidence(dispatch_evidence)
            try:
                try:
                    resume_req = OrchestrationResumeRequest(
                        pause=record.pause,
                        decision=decision,
                        execution_request=exec_req,
                        context=ctx,
                        app_id=app_id,
                        subject_id=payload.get("subject_id"),
                        agent_plan=plan,
                        recovery_policy=rec_policy,
                        max_retries=max_retries,
                        require_evidence=require_evidence,
                        require_verification=require_verification,
                        agent_step_driver=pc_driver,
                        **resume_tool_kwargs,
                    )
                    runtime = self._runtime_factory(app_id)
                    runner = OrchestrationRunner(runtime=runtime, idempotency=self._idempotency_adapter)
                    result = await runner.resume(resume_req)
                except OrchestrationError as exc:
                    if dispatch_evidence.dispatched:
                        try:
                            await self._record_terminal_usage(original, outcome="failed")
                        except ExecutionAdmissionError as receipt_exc:
                            try:
                                await self._continuation_call(
                                    "release", app_id=app_id, continuation_ref=record.continuation_ref, claim_token=claim_token
                                )
                            except ServiceContractError:
                                pass
                            return self._receipt_error(receipt_exc)
                    method = "commit" if exc.code == "approval_denied" else "release"
                    try:
                        await self._continuation_call(
                            method,
                            app_id=app_id,
                            continuation_ref=record.continuation_ref,
                            claim_token=claim_token,
                        )
                    except ServiceContractError as state_exc:
                        return _service_error(
                            state_exc.code, state_exc.safe_message, status_code=state_exc.status_code
                        )
                    status_code = 409 if exc.code in {
                        "continuation_expired", "approval_denied", "continuation_identity_mismatch"
                    } else 422
                    return _service_error(exc.code, exc.safe_message, status_code=status_code)
                except asyncio.CancelledError:
                    receipt_error: ExecutionAdmissionError | None = None
                    if dispatch_evidence.dispatched:
                        try:
                            await self._record_terminal_usage(original, outcome="cancelled")
                        except ExecutionAdmissionError as exc:
                            receipt_error = exc
                    try:
                        await self._continuation_call(
                            "release",
                            app_id=app_id,
                            continuation_ref=record.continuation_ref,
                            claim_token=claim_token,
                        )
                    except ServiceContractError:
                        pass
                    if receipt_error is not None:
                        return self._receipt_error(receipt_error)
                    raise
                except Exception:
                    if dispatch_evidence.dispatched:
                        try:
                            await self._record_terminal_usage(original, outcome="failed")
                        except ExecutionAdmissionError as receipt_exc:
                            try:
                                await self._continuation_call(
                                    "release", app_id=app_id, continuation_ref=record.continuation_ref, claim_token=claim_token
                                )
                            except ServiceContractError:
                                pass
                            return self._receipt_error(receipt_exc)
                    try:
                        await self._continuation_call(
                            "release",
                            app_id=app_id,
                            continuation_ref=record.continuation_ref,
                            claim_token=claim_token,
                        )
                    except ServiceContractError as state_exc:
                        return _service_error(
                            state_exc.code, state_exc.safe_message, status_code=state_exc.status_code
                        )
                    return _service_error(
                        "engine_internal_error", "Orchestration resumption failed.", status_code=500
                    )

                if result.approval_pause is None and (
                    dispatch_evidence.dispatched or is_idempotency_replay(result)
                ):
                    try:
                        await self._record_terminal_usage(original, outcome="succeeded", result=result)
                    except ExecutionAdmissionError as receipt_exc:
                        try:
                            await self._continuation_call(
                                "release", app_id=app_id, continuation_ref=record.continuation_ref, claim_token=claim_token
                            )
                        except ServiceContractError:
                            pass
                        return self._receipt_error(receipt_exc)

                try:
                    await self._continuation_call(
                        "commit",
                        app_id=app_id,
                        continuation_ref=record.continuation_ref,
                        claim_token=claim_token,
                    )
                except ServiceContractError as exc:
                    return _service_error(exc.code, exc.safe_message, status_code=exc.status_code)

                try:
                    orchestration_body = await self._identity_orchestration_body(
                        result,
                        request=OrchestrationRequest(
                            execution_request=exec_req,
                            context=ctx,
                            app_id=app_id,
                            subject_id=payload.get("subject_id"),
                            agent_plan=plan,
                            recovery_policy=rec_policy,
                            max_retries=max_retries,
                            require_evidence=require_evidence,
                            require_verification=require_verification,
                            agent_step_driver=pc_driver,
                        ),
                    )
                except ServiceContractError as exc:
                    return _service_error(exc.code, exc.safe_message, status_code=exc.status_code)
                from app.service import ServiceResponse as _ServiceResponse

                return _ServiceResponse(
                    status_code=200, body={"ok": True, "orchestration": orchestration_body}
                )
            finally:
                reset_execution_dispatch_evidence(dispatch_token)
                _ACTIVE_ORIGINAL_ADMISSION.reset(original_token)
        finally:
            if fingerprint_token is not None:
                reset_canonical_idempotency_fingerprint(fingerprint_token)
