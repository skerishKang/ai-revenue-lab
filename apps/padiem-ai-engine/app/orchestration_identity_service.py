"""Identity-bound orchestration service wiring for approval continuations.

This service keeps the existing Engine wire contract but replaces the legacy
partial continuation fingerprint with one canonical execution identity. Identity
comparison occurs before approval verification, continuation claim, or Core
resume execution.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

from padiem_ai_core import (
    ExecutionContext,
    IdempotencyConflictError,
    OrchestrationError,
    OrchestrationRequest,
    OrchestrationResumeRequest,
    OrchestrationRunner,
)
from padiem_ai_core.execution_runtime import ExecutionRuntimeError
from padiem_ai_core.agent_planner import AgentPlannerError

from app.continuation_binding import IdentityBoundContinuationRecord
from app.continuation_identity import (
    build_continuation_execution_identity,
    continuation_identity_matches,
)
from app.orchestration_service import (
    OrchestrationEngineService,
    _PC_PLAN_AGENT_IDS,
    bind_verified_approval_to_tool_authorization,
    _parse_agent_plan,
    _parse_approval_decision_submission,
    _parse_continuation_ref,
    _parse_recovery_policy,
    _pc_outcome_fields,
    _pc_tool_arguments_gate,
    _validated_pc_declared_plan,
    _validated_pc_action_context,
    _validated_pc_delegation,
    _validated_pc_gateway,
    _canonical_pc_plan,
)
from app.service import ServiceContractError, ServiceResponse, _service_error, build_execution_request
from app.tool_projection import EngineToolProjectionError


_ORCHESTRATE_ALLOWED_FIELDS = frozenset(
    {
        "app_id",
        "agent",
        "messages",
        "session_id",
        "additional_system_context",
        "trace_id",
        "execution_context",
        "subject_id",
        "agent_plan",
        "recovery_policy",
        "max_retries",
        "require_evidence",
        "require_verification",
    }
)
_RESUME_ALLOWED_FIELDS = _ORCHESTRATE_ALLOWED_FIELDS | {"continuation_ref", "decision"}


def _wire_allowed_fields(payload: Any) -> frozenset[str]:
    """The closed identity-bound run wire, plus ``tool_arguments`` for a PC run.

    The extra field is admitted from the gate's own product/plan test, never
    from a caller-declared flag, so every non-PC payload is rejected exactly as
    before.
    """
    allowed = _ORCHESTRATE_ALLOWED_FIELDS
    from app.pc_tools_turn import parse_pc_tools
    if parse_pc_tools(payload) is not None:
        allowed |= {"pc_tools"}
    if _pc_tool_arguments_gate(payload) is not None:
        allowed |= {"tool_arguments"}
    if _validated_pc_declared_plan(payload) is not None:
        allowed |= {"declared_plan"}
    if _validated_pc_action_context(payload) is not None:
        allowed |= {"pc_action_context"}
    if _validated_pc_delegation(payload) is not None:
        allowed |= {"pc_delegation"}
    if _validated_pc_gateway(payload) is not None:
        allowed |= {"pc_gateway"}
    return allowed


def _reject_unknown_fields(payload: Mapping[str, Any], *, allowed: frozenset[str]) -> None:
    unknown = set(payload) - allowed
    if unknown:
        raise ServiceContractError(
            "unsupported_orchestration_field",
            "Request contains unsupported orchestration fields.",
            status_code=400,
        )


class IdentityBoundOrchestrationEngineService(OrchestrationEngineService):
    """OrchestrationEngineService with full continuation execution binding."""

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
        identity = build_continuation_execution_identity(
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
        try:
            body["continuation_ref"] = await self._continuation_call(
                "issue",
                app_id=request.app_id,
                pause=pause,
                execution_identity=identity,
            )
        except ServiceContractError:
            await self._abort_idempotency(
                app_id=request.app_id,
                context=result.context,
                reason="continuation_issue_failed",
            )
            raise
        return body

    async def orchestrate_payload(self, payload: Any) -> ServiceResponse:
        if not self._b14_service_bound:
            return _service_error(
                "b14_service_unavailable",
                "Business 14 service binding is unavailable.",
                status_code=503,
                retryable=True,
            )
        if not isinstance(payload, Mapping):
            return _service_error("invalid_request", "Request body must be an object.", status_code=400)
        try:
            _reject_unknown_fields(payload, allowed=_wire_allowed_fields(payload))
        except ServiceContractError as exc:
            return _service_error(exc.code, exc.safe_message, status_code=exc.status_code)
        app_id = payload.get("app_id")
        if not isinstance(app_id, str) or not app_id.strip():
            return _service_error("invalid_request", "app_id must be a non-empty string.", status_code=400)
        try:
            _, exec_req, ctx = build_execution_request({
                k: payload[k]
                for k in (
                    "app_id", "agent", "messages", "session_id",
                    "additional_system_context", "trace_id", "execution_context",
                )
                if k in payload
            })
            if ctx is None:
                ctx = ExecutionContext(trace_id=exec_req.trace_id or "orch_trace")
            plan = _parse_agent_plan(payload.get("agent_plan"))
            rec_policy = _parse_recovery_policy(payload.get("recovery_policy"))
            max_retries = int(payload.get("max_retries", 3))
            require_evidence = bool(payload.get("require_evidence", False))
            require_verification = bool(payload.get("require_verification", False))
            # Trusted tool authority is attached for the canonical PC plan
            # only. Adding it for every registered app would widen what the
            # identity-bound lane executes beyond this fix's scope.
            #
            # The authority follows the plan, not the device hint: both product
            # adapters also send the canonical PC plan without a hint when the
            # owner has no explicit selection, and the Broker then resolves the
            # pinned target from the owner scope. Binding the authority to the
            # presence of the optional ``tool_arguments`` field left that
            # product-designed request with no tool authority at all, so the
            # plan started and then failed inside Core instead of running the
            # PC tool. The closed device grammar is unchanged: a hint that is
            # present is still validated by the shared PC plan validator.
            canonical_pc_plan = _canonical_pc_plan(app_id, plan)
            if (
                plan is not None
                and getattr(plan, "agent_id", None) in _PC_PLAN_AGENT_IDS
                and canonical_pc_plan is None
            ):
                # A canonical PC agent id was presented, but not under the
                # product that owns it, or with a plan shape that is not one of
                # the two canonical PC plans. That is a wrong product identity
                # or a wrong plan, so it is refused here, before any tool can
                # run. Without this the request carried no tool authority and
                # failed later inside Core as an opaque internal error.
                return _service_error(
                    "invalid_plan",
                    "The PC plan does not match the canonical PC plan for this product.",
                    status_code=400,
                )
            tool_kwargs = (
                {}
                if canonical_pc_plan is None
                else self._tool_request_kwargs(
                    app_id=app_id,
                    plan=canonical_pc_plan,
                    raw_tool_arguments=payload.get("tool_arguments"),
                )
            )
            orch_req = OrchestrationRequest(
                execution_request=exec_req,
                context=ctx,
                app_id=app_id,
                subject_id=payload.get("subject_id"),
                agent_plan=plan,
                recovery_policy=rec_policy,
                max_retries=max_retries,
                require_evidence=require_evidence,
                require_verification=require_verification,
                **tool_kwargs,
            )
            attached = self._attach_pc_query_step_driver(
                app_id=app_id, orch_req=orch_req, exec_req=exec_req,
                declared_plan=payload.get("declared_plan"),
                pc_action_context=_validated_pc_action_context(payload),
                pc_delegation=_validated_pc_delegation(payload),
                pc_gateway=_validated_pc_gateway(payload),
            )
            if isinstance(attached, ServiceResponse):
                return attached
            orch_req = attached
            runtime = self._runtime_for_payload(app_id, payload)
            runner = OrchestrationRunner(runtime=runtime, idempotency=self._idempotency_adapter)
            # 답변 시간 예산: execute the caller's total budget, not just publish it.
            # Cancelling here also ends the B14 chain inside the run, so Chat can
            # return the Korean timeout copy before the front door's 60s.
            if orch_req.context.timeout_seconds is None:
                result = await self._run_pc_measured(
                    runner, orch_req, self._pc_work_metrics(app_id, orch_req, payload),
                )
            else:
                async with asyncio.timeout(orch_req.context.timeout_seconds):
                    result = await self._run_pc_measured(
                        runner, orch_req, self._pc_work_metrics(app_id, orch_req, payload),
                    )
        except TimeoutError:
            return _service_error(
                "upstream_timeout",
                "AI response time exceeded the execution budget.",
                status_code=504,
                retryable=True,
            )
        except IdempotencyConflictError:
            return _service_error(
                "idempotency_conflict",
                "Idempotency key is already bound to a different execution request.",
                status_code=409,
            )
        except ServiceContractError as exc:
            return _service_error(exc.code, exc.safe_message, status_code=exc.status_code)
        except EngineToolProjectionError as exc:
            return _service_error(exc.code, exc.safe_message, status_code=exc.status_code)
        except OrchestrationError as exc:
            status_code = 422 if exc.code in {"invalid_plan", "authority_widening_rejected"} else 400
            return _service_error(exc.code, exc.safe_message, status_code=status_code)
        except ExecutionRuntimeError as exc:
            response = self._orchestration_run_error_response(exc)
            if response is not None:
                return response
            raise
        except AgentPlannerError as exc:
            # Log only the exception class and validated identifier; no values or paths.
            logging.getLogger(__name__).warning(
                "mcp_operation exception=%s code=%s", type(exc).__name__, exc.code,
            )
            return _service_error(exc.code, exc.code, status_code=400)
        except (TypeError, ValueError):
            return _service_error("invalid_request", "Orchestration request is invalid.", status_code=400)
        except Exception:
            return _service_error("engine_internal_error", "Orchestration execution failed.", status_code=500)
        try:
            orchestration_body = await self._identity_orchestration_body(result, request=orch_req)
        except ServiceContractError as exc:
            return _service_error(exc.code, exc.safe_message, status_code=exc.status_code)
        return ServiceResponse(status_code=200, body={"ok": True, "orchestration": orchestration_body})

    async def resume_payload(self, payload: Any) -> ServiceResponse:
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
            _, exec_req, ctx = build_execution_request({
                k: payload[k]
                for k in (
                    "app_id", "agent", "messages", "session_id",
                    "additional_system_context", "trace_id", "execution_context",
                )
                if k in payload
            })
            if ctx is None:
                ctx = ExecutionContext(
                    trace_id=exec_req.trace_id or record.pause.trace_id or "orch_resume_trace"
                )
            plan = _parse_agent_plan(payload.get("agent_plan"))
            rec_policy = _parse_recovery_policy(payload.get("recovery_policy"))
            max_retries = int(payload.get("max_retries", 3))
            require_evidence = bool(payload.get("require_evidence", False))
            require_verification = bool(payload.get("require_verification", False))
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
            resume_tool_kwargs: dict[str, Any] = {}
            pc_driver = None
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
        except EngineToolProjectionError as exc:
            return _service_error(exc.code, exc.safe_message, status_code=exc.status_code)
        except (TypeError, ValueError):
            return _service_error("invalid_request", "Resume request is invalid.", status_code=400)

        claim_token = record.claim_token
        assert claim_token is not None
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
            method = "commit" if exc.code == "approval_denied" else "release"
            try:
                await self._continuation_call(
                    method,
                    app_id=app_id,
                    continuation_ref=record.continuation_ref,
                    claim_token=claim_token,
                )
            except ServiceContractError as state_exc:
                return _service_error(state_exc.code, state_exc.safe_message, status_code=state_exc.status_code)
            status_code = 409 if exc.code in {
                "continuation_expired", "approval_denied", "continuation_identity_mismatch"
            } else 422
            return _service_error(exc.code, exc.safe_message, status_code=status_code)
        except asyncio.CancelledError:
            try:
                await self._continuation_call(
                    "release",
                    app_id=app_id,
                    continuation_ref=record.continuation_ref,
                    claim_token=claim_token,
                )
            except ServiceContractError:
                pass
            raise
        except Exception:
            try:
                await self._continuation_call(
                    "release",
                    app_id=app_id,
                    continuation_ref=record.continuation_ref,
                    claim_token=claim_token,
                )
            except ServiceContractError as state_exc:
                return _service_error(state_exc.code, state_exc.safe_message, status_code=state_exc.status_code)
            return _service_error("engine_internal_error", "Orchestration resumption failed.", status_code=500)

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
        return ServiceResponse(status_code=200, body={"ok": True, "orchestration": orchestration_body})
