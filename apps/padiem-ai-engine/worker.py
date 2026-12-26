"""Cloudflare Python Worker entrypoint for the internal Padiem AI Engine.

The Worker is intentionally Service-Binding-only (`workers_dev = false`). It
contains the Cloudflare adapter while all execution semantics stay in the
shared Padiem AI Core.
"""

from __future__ import annotations

from app.pc_tools_turn import CatalogToolCapabilities

import json
import logging
import re
from functools import partial
from typing import Any, Callable
from urllib.parse import urlparse

from workers import Request, Response, WorkerEntrypoint

from padiem_ai_core import (
    B14ExecutionClient,
    B14StreamingClient,
    ExecutionRuntime,
    StreamingExecutionRuntime,
)
from padiem_ai_core.grounding_runtime import GroundedResearchRuntime
from padiem_ai_core.web_runtime import WebRuntimeConfig, create_web_provider
from padiem_ai_core.web_priority import TinyFishDaumPriorityWebProvider
from app.cloudflare_external_transport import public_web_worker_transport

from app.agent_preview_authority import (
    build_preview_agent_lane,
    preview_capability_overrides,
)
from app.agent_skill_service import (
    AGENT_SKILL_CANCEL_PATH,
    AGENT_SKILL_RESUME_PATH,
    AGENT_SKILL_RUN_CANCEL_PATH,
    AGENT_SKILL_RUN_PATH,
    AGENT_SKILL_RUN_RECOVERY_PATH,
    AGENT_SKILL_RUN_STATUS_PATH,
    AgentSkillEngineService,
)
from app.capability_manifest import set_posture_overrides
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
from app.drive_case_pdf_binary import B67_CASE_PDF_BINARY_PATH
from app.engine_composition import EngineServices
from app.idempotency_binding import CloudflareD1IdempotencyAdapter
from app.idempotency_replay_service import (
    IDEMPOTENCY_COMPLETED_REPLAY_PATH,
    IdempotencyReplayEngineService,
)
from app.identity_enforcement import authenticate_request
from app.memory_service import (
    MAX_MEMORY_REQUEST_BODY_BYTES,
    MEMORY_PATH,
    MEMORY_WRITE_PATH,
    MemoryRetrievalEngineService,
)
from app.orchestration_service import (
    ORCHESTRATE_CANCEL_PATH,
    ORCHESTRATE_PATH,
    ORCHESTRATE_RESUME_PATH,
    ORCHESTRATION_STREAM_PATH,
    OrchestrationEngineService,
    PreparedOrchestrationStream,
)
from app.pc_answer_stream import ANSWER_CONTENT_TYPE, LiveAnswer, answer_live
from app.service import (
    MAX_REQUEST_BODY_BYTES,
    MAX_MODEL_EXECUTE_REQUEST_BODY_BYTES,
    EngineService,
    EXECUTE_PATH,
    HEALTH_PATH,
    ServiceResponse,
)
from app.service_identity import ServiceIdentityError
from app.streaming_service import (
    NDJSON_CONTENT_TYPE,
    STREAM_PATH,
    PreparedStream,
    StreamingEngineService,
)
from app.swallowed_failure_log import log_swallowed_failure
from app.tool_execution_service import ToolExecutionEngineService
from app.tool_projection import (
    TOOL_CANCEL_PATH,
    TOOL_EXECUTE_PATH,
    TOOL_RESUME_PATH,
)
from app.web_research_service import RESEARCH_PATH, WebResearchEngineService

B14_SERVICE_BINDING_NAME = "B14_SERVICE"
ENGINE_IDEMPOTENCY_BINDING_NAME = "ENGINE_IDEMPOTENCY"
ENGINE_WEB_PROVIDER_ENV = "PADIEM_ENGINE_WEB_PROVIDER"
ENGINE_FIRECRAWL_API_KEY_ENV = "PADIEM_ENGINE_FIRECRAWL_API_KEY"
ENGINE_DAUM_REST_API_KEY_ENV = "PADIEM_ENGINE_DAUM_REST_API_KEY"
ENGINE_TINYFISH_API_KEY_ENV = "PADIEM_ENGINE_TINYFISH_API_KEY"
ENGINE_DAUM_SEARCH_SORT_ENV = "PADIEM_ENGINE_DAUM_SEARCH_SORT"
ENGINE_WEB_TIMEOUT_SECONDS_ENV = "PADIEM_ENGINE_WEB_TIMEOUT_SECONDS"
# #4194/#4442: B14 transport respects the model first-response/read idle
# budget (default 600s) rather than the retired 45s first-model wall cap.
# Core enforces the 1-3600s bound on B14ExecutionConfig.timeout_seconds.
# The B14 45s limit applies only to subsequent retry/fallback budget.
ENGINE_B14_TIMEOUT_SECONDS_ENV = "PADIEM_ENGINE_B14_TIMEOUT_SECONDS"
B14_TIMEOUT_DEFAULT_SECONDS = 600.0


def _binding_value(env: Any, name: str) -> Any | None:
    try:
        return getattr(env, name)
    except (AttributeError, TypeError):
        return None


def _tool_result_ledger_factory_for_env(env: Any) -> Callable[[str, str | None], Any] | None:
    """Build the durable tool result ledger factory, or None without a binding.

    #4379: the ledger is owner-scoped, so a reference from another subject can
    never resolve this run's payload. A missing binding leaves the Core's
    process-local ledger in place.
    """
    # #4379: the tool result table lives in the same provisioned Engine
    # database, so the existing D1 binding carries it. No new binding and no
    # new provision gate is required.
    binding = _binding_value(env, ENGINE_IDEMPOTENCY_BINDING_NAME)
    if binding is None:
        return None
    from app.agent_tool_result_ledger import D1ToolResultLedger
    from app.agent_durable_d1 import agent_run_owner_scope

    def factory(app_id: str, subject_id: str | None) -> Any:
        owner_scope = agent_run_owner_scope(app_id, subject_id or "anonymous")
        return D1ToolResultLedger(binding, owner_scope=owner_scope)

    return factory


def _env_text(env: Any, name: str) -> str | None:
    value = _binding_value(env, name)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _b14_timeout_seconds_for_env(env: Any) -> float:
    """B14 transport timeout (seconds), env-tunable via a plain Worker var.

    Default 600.0 (ZCode model idle parity). Values outside Core's 1-3600 bound fail closed in
    B14ExecutionConfig itself; this helper only parses, never clamps.
    """

    raw = _env_text(env, ENGINE_B14_TIMEOUT_SECONDS_ENV)
    return B14_TIMEOUT_DEFAULT_SECONDS if raw is None else float(raw)


def _web_runtime_config_for_env(env: Any) -> WebRuntimeConfig:
    """Build Core web configuration from server-only deployment state.

    The request wire has no provider, endpoint, credential or research-budget
    fields. Callers therefore cannot select or mint web-provider authority.
    """

    timeout_raw = _env_text(env, ENGINE_WEB_TIMEOUT_SECONDS_ENV)
    timeout = 30.0 if timeout_raw is None else float(timeout_raw)
    return WebRuntimeConfig(
        provider=_env_text(env, ENGINE_WEB_PROVIDER_ENV) or "off",
        firecrawl_api_key=_env_text(env, ENGINE_FIRECRAWL_API_KEY_ENV),
        daum_rest_api_key=_env_text(env, ENGINE_DAUM_REST_API_KEY_ENV),
        tinyfish_api_key=_env_text(env, ENGINE_TINYFISH_API_KEY_ENV),
        daum_search_sort=_env_text(env, ENGINE_DAUM_SEARCH_SORT_ENV) or "accuracy",
        web_timeout_seconds=timeout,
    )


def _engine_web_provider_for_env(env: Any):
    """Compose only the pre-existing Core WebProvider from trusted Worker state.

    OFF is the default. The request cannot pick provider, credentials, URL
    origin, or fallback order. Production activation is separately tracked in
    #1753 and remains disabled without an explicit deployment configuration.
    """
    selected = _env_text(env, ENGINE_WEB_PROVIDER_ENV) or "off"
    transport = public_web_worker_transport() if selected in {
        "tinyfish", "daum", "tinyfish_daum",
    } else None
    if selected == "tinyfish_daum":
        timeout_raw = _env_text(env, ENGINE_WEB_TIMEOUT_SECONDS_ENV)
        return TinyFishDaumPriorityWebProvider(
            tinyfish_key=_env_text(env, ENGINE_TINYFISH_API_KEY_ENV),
            daum_key=_env_text(env, ENGINE_DAUM_REST_API_KEY_ENV),
            timeout_seconds=30.0 if timeout_raw is None else float(timeout_raw),
            daum_search_sort=_env_text(env, ENGINE_DAUM_SEARCH_SORT_ENV) or "accuracy",
            transport=transport,
        )
    return create_web_provider(_web_runtime_config_for_env(env), transport=transport)


def _idempotency_adapter_for_env(env: Any) -> CloudflareD1IdempotencyAdapter | None:
    """Return the trusted durable idempotency adapter when explicitly bound.

    Absence is intentional: Core then keeps keyed orchestration fail-closed as
    `idempotency_unavailable`. This Worker must not install a process-local fake
    store as production truth.
    """

    binding = _binding_value(env, ENGINE_IDEMPOTENCY_BINDING_NAME)
    if binding is None:
        return None
    return CloudflareD1IdempotencyAdapter(binding)


def _record_refusal_code(result: ServiceResponse) -> None:
    """Keep the bounded refusal code on the request's telemetry event (#5015).

    Every Engine error response is built from a ``ServiceResponse`` whose body
    already names the exact branch. The exporter dropped that identifier, so an
    operator could only see ``400 client_error``. Recording happens here, on the
    one response path every route shares, and never changes the response.
    """
    if result.status_code < 400:
        return
    try:
        from app.stack_telemetry import record_refusal

        record_refusal(result.status_code, result.body)
    except Exception:
        # Telemetry must never turn a bounded refusal into a Worker failure.
        pass


def _json_response(result: ServiceResponse) -> Response:
    _record_refusal_code(result)
    return Response(
        json.dumps(
            dict(result.body),
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        status=result.status_code,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
        },
    )


def _error_response(code: str, message: str, status_code: int) -> Response:
    return _json_response(
        ServiceResponse(
            status_code=status_code,
            body={
                "ok": False,
                "error": {
                    "code": code,
                    "message": message,
                    "retryable": False,
                    "metadata": None,
                },
            },
        )
    )


def _log_orchestration_refusal(body: bytes, code: str) -> None:
    """Log bounded correlation fields without exposing the request or run ID."""
    from app.pc_correlation import run_hash

    payload = {}
    try:
        parsed = json.loads(body.decode("utf-8"))
        if isinstance(parsed, dict):
            payload = parsed
    except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
        pass
    token = run_hash(payload.get("session_id")) or "none"
    context = payload.get("execution_context")
    trace = payload.get("trace_id")
    if trace is None and isinstance(context, dict):
        trace = context.get("trace_id")
    if not isinstance(trace, str) or not re.fullmatch(r"tr_[A-Za-z0-9_.:-]{1,125}", trace) or "chat_pcq_" in trace:
        trace = "none"
    if not isinstance(code, str) or not re.fullmatch(r"[a-z][a-z0-9_.]{0,127}", code):
        code = "unknown"
    logging.getLogger(__name__).warning(
        "pc_engine stage=refused run_hash=%s dispatch_id=none trace_id=%s code=%s",
        token, trace, code,
    )


def _log_orchestration_service_refusal(body: bytes, result: ServiceResponse) -> None:
    if result.status_code < 400:
        return
    error = result.body.get("error") if isinstance(result.body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    _log_orchestration_refusal(body, code)


def _read_requested_app_id(body: bytes) -> str | None:
    """Read only the app_id needed for caller binding, without executing Core."""
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    app_id = payload.get("app_id")
    return app_id if isinstance(app_id, str) else None


def _authenticate_non_health_request(env: Any, headers: Any, body: bytes) -> Response | None:
    app_id = _read_requested_app_id(body)
    if app_id is None:
        return _error_response(
            "service_authentication_failed",
            "Engine caller authentication failed.",
            401,
        )
    try:
        authenticate_request(env=env, headers=headers, requested_app_id=app_id)
    except ServiceIdentityError as exc:
        if exc.code in {"service_identity_unavailable", "service_identity_misconfigured"}:
            return _error_response(
                "service_identity_unavailable",
                "Padiem AI Engine service identity is unavailable.",
                503,
            )
        if exc.code == "service_app_not_authorized":
            return _error_response(
                "service_app_not_authorized",
                "Engine caller is not authorized for the requested application.",
                403,
            )
        return _error_response(
            "service_authentication_failed",
            "Engine caller authentication failed.",
            401,
        )
    return None


def _memory_service_for_env(env: Any) -> MemoryRetrievalEngineService:
    """Compose the memory read/write projection from server-only deployment state.

    Trusted memory bindings (read authorization + retrieval provider, and the
    separate write authorization + policy + classifier + idempotent adapter)
    are deployment/code authority and are registered outside this Worker in
    this slice. Their absence is intentional: each route fails closed as
    `memory_binding_unavailable` / `memory_write_binding_unavailable`, and the
    request wire can never substitute a storage endpoint, provider, adapter or
    credential for the missing authority. Read and write registries stay
    separate: binding one never enables the other.
    """

    return MemoryRetrievalEngineService(bindings={}, write_bindings={})


def _agent_skill_service_for_env(
    env: Any,
    *,
    runtime_factory: Any,
    idempotency_adapter: Any | None = None,
) -> AgentSkillEngineService:
    """Compose the Agent/Skill service: preview lane, or the fail-closed default.

    An explicitly marked non-production isolate gets the synthetic preview lane.
    Every other isolate -- Production included -- gets exactly the resolver-less
    composition this Engine has always used, so an unmarked deployment can never
    reach the synthetic authority.
    """
    preview = build_preview_agent_lane(env)
    if preview is not None:
        return preview.service
    return AgentSkillEngineService(
        runtime_factory=runtime_factory,
        binding_resolver=None,
        idempotency_adapter=idempotency_adapter,
    )


async def _resolve_b14_proof_secret(env: Any) -> str | None:
    """Resolve the deployment-owned B14 caller proof secret, or None.

    The value lives only in Cloudflare Secrets Store. It is never logged and
    never falls back to another credential.
    """
    binding = _binding_value(env, "PADIEM_B14_SERVICE_PROOF_SECRET")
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
            logging.getLogger(__name__), event="worker",
            stage="resolve_b14_proof_secret", exc=exc)
        return None
    if isinstance(resolved, str) and resolved:
        return resolved
    return None


async def _engine_services_for_env(env: Any) -> EngineServices:
    """Legacy compatibility composition; never the Production authority.

    Production is deployed from ``worker_identity.py``. This deliberately
    narrower bundle remains for legacy/base-entrypoint compatibility and tests:
    it must not silently inherit identity-only widened runtime authorities.
    ``worker_identity.Default`` subclasses
    this module's HTTP/core base and overrides ``engine_services_factory`` with
    the canonical Production composition.
    """
    # Preview-lane posture only. Every other isolate clears the override, so the
    # declared manifest truth is untouched outside an explicitly marked pilot.
    set_posture_overrides(preview_capability_overrides(env))
    binding = _binding_value(env, B14_SERVICE_BINDING_NAME)
    if binding is None:
        unavailable_factory = lambda app_id: (_ for _ in ()).throw(  # noqa: E731
            RuntimeError("unreachable without B14 service binding")
        )
        return EngineServices(
            completed=EngineService(
                runtime_factory=unavailable_factory,
                b14_service_bound=False,
            ),
            streaming=StreamingEngineService(
                runtime_factory=unavailable_factory,
                b14_service_bound=False,
            ),
            orchestration=OrchestrationEngineService(
                runtime_factory=unavailable_factory,
                b14_service_bound=False,
            ),
            research=WebResearchEngineService(
                research_runtime_factory=unavailable_factory,
                execution_runtime_factory=unavailable_factory,
                b14_service_bound=False,
            ),
            memory=_memory_service_for_env(env),
            # Agent/Skill source routes remain production-unactivated. Without
            # trusted resolver/store/verifier they fail closed.
            agent_skill=_agent_skill_service_for_env(
                env,
                runtime_factory=unavailable_factory,
            ),
            # ACT-2 route admission: the Tool routes are wired, but this
            # composition carries an explicitly unconfigured resolver (no
            # trusted Gmail port or grant store here). Every request fails
            # closed as 503 `tool_runtime_unavailable` with zero provider
            # calls; the canonical entrypoint composes the real resolver.
            tool_execution=ToolExecutionEngineService(tool_binding_resolver=None),
        )

    b14_upstream = b14_upstream_from_bindings(env)
    proof_secret = await _resolve_b14_proof_secret(env)
    transport = build_b14_transport(
        binding=binding,
        request_factory=Request,
        # B14 spends platform-owned Provider credentials on this lane.
        # The proof binds this exact body to this deployment.
        proof_secret=proof_secret,
        upstream=b14_upstream,
    )
    completed_config, stream_config = build_b14_execution_configs(
        timeout_seconds=_b14_timeout_seconds_for_env(env),
        upstream=b14_upstream,
    )
    b14_client = B14ExecutionClient(completed_config, transport=transport)
    b14_stream_client = B14StreamingClient(stream_config, transport=transport)
    from app.pc_work_metrics_reporter import reporter_for
    pc_work_metrics_reporter = reporter_for(
        env, request_factory=Request, proof_secret=proof_secret,
    )
    idempotency_adapter = _idempotency_adapter_for_env(env)

    def runtime_factory(app_id: str) -> ExecutionRuntime:
        return ExecutionRuntime(app_id=app_id, b14_client=b14_client)

    def streaming_runtime_factory(app_id: str) -> StreamingExecutionRuntime:
        return StreamingExecutionRuntime(
            app_id=app_id,
            b14_stream_client=b14_stream_client,
        )

    def research_runtime_factory(_app_id: str) -> GroundedResearchRuntime:
        return GroundedResearchRuntime(
            _engine_web_provider_for_env(env)
        )

    return EngineServices(
        completed=EngineService(
            runtime_factory=runtime_factory,
            b14_service_bound=True,
        ),
        streaming=StreamingEngineService(
            runtime_factory=streaming_runtime_factory,
            b14_service_bound=True,
        ),
        orchestration=OrchestrationEngineService(
            runtime_factory=runtime_factory,
            pc_work_metrics_reporter=pc_work_metrics_reporter,
            pc_streaming_runtime_factory=streaming_runtime_factory,
            pc_tools_capability=CatalogToolCapabilities(binding, Request, proof_secret=proof_secret),
            b14_service_bound=True,
            idempotency_adapter=idempotency_adapter,
            # #4379: the durable ledger owns the tool payloads, so a long run
            # does not retain every tool output in the Worker.
            tool_result_ledger_factory=_tool_result_ledger_factory_for_env(env),
        ),
        research=WebResearchEngineService(
            research_runtime_factory=research_runtime_factory,
            execution_runtime_factory=runtime_factory,
            b14_service_bound=True,
        ),
        memory=_memory_service_for_env(env),
        agent_skill=_agent_skill_service_for_env(
            env,
            runtime_factory=runtime_factory,
            # Trusted registry/session/entitlement and continuation authority
            # remain later Production gates (#1751/#1753); only an explicitly
            # marked non-production pilot isolate composes the synthetic lane.
            idempotency_adapter=idempotency_adapter,
        ),
        # #1964 source slice: replay composes only the same trusted durable
        # adapter as execution; without it the route fails closed (503).
        idempotency_replay=IdempotencyReplayEngineService(
            idempotency_adapter=idempotency_adapter,
        ),
        # Same explicit unconfigured-resolver slot as the unbound branch:
        # B14 binding presence never implies a Gmail tool authority.
        tool_execution=ToolExecutionEngineService(tool_binding_resolver=None),
    )


def _ndjson_response(
    service: StreamingEngineService | OrchestrationEngineService | LiveAnswer,
    prepared: PreparedStream | PreparedOrchestrationStream | LiveAnswer,
) -> Response:
    """Expose one Core event per pull through a Worker ReadableStream."""

    from js import ReadableStream, TextEncoder
    from pyodide.ffi import create_proxy, to_js

    encoder = TextEncoder.new()
    lines = service.iter_ndjson(prepared)
    finished = False

    async def _close_lines() -> None:
        nonlocal finished
        if finished:
            return
        finished = True
        close = getattr(lines, "aclose", None)
        if callable(close):
            try:
                await close()
            except Exception:
                pass

    async def pull(controller: Any) -> None:
        nonlocal finished
        if finished:
            controller.close()
            return
        try:
            line = await anext(lines)
        except StopAsyncIteration:
            finished = True
            controller.close()
            return
        except Exception:
            await _close_lines()
            controller.error("Padiem AI Engine stream adapter failed.")
            return
        controller.enqueue(encoder.encode(line))

    async def cancel(_reason: Any = None) -> None:
        await _close_lines()

    stream = ReadableStream.new(
        to_js(
            {
                "pull": create_proxy(pull),
                "cancel": create_proxy(cancel),
            }
        )
    )
    return Response(
        stream,
        status=200,
        headers={
            "Content-Type": NDJSON_CONTENT_TYPE,
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def _drive_case_folder_rpc_for_env(env: Any, operation: str, payload: Any) -> dict:
    """Run one private Drive case-folder RPC with the composed Engine service.

    Composition failures degrade to ``service = None`` so the RPC layer returns
    a bounded unavailable error instead of leaking infrastructure detail. These
    are Service Binding RPC methods, never public fetch() routes.
    """

    from app.drive_case_folder_rpc import drive_case_folder_rpc
    from worker_identity import _drive_case_folder_service_for_env

    try:
        service = _drive_case_folder_service_for_env(env)
    except Exception:
        service = None
    return await drive_case_folder_rpc(service, operation=operation, payload=payload)


async def _drive_case_pdf_rpc_for_env(env: Any, operation: str, payload: Any) -> dict:
    """Run one private B67 PDF RPC; never reachable through public fetch()."""

    from app.drive_case_pdf_rpc import drive_case_pdf_rpc
    from worker_identity import _drive_case_pdf_service_for_env

    try:
        service = _drive_case_pdf_service_for_env(env)
    except Exception:
        service = None
    return await drive_case_pdf_rpc(service, operation=operation, payload=payload)


async def _drive_case_pdf_binary_response(env: Any, body: bytes) -> Response:
    """Serve one authorized B67 case PDF as raw bytes on the internal route.

    #4379: the byte frame replaces the whole-file Base64 the JSON RPC carried.
    Composition failures degrade to ``service = None`` exactly like the RPC
    seam, so the route answers the bounded unavailable error and never leaks
    infrastructure detail. Authorization is the same body-authenticated
    internal caller gate every other non-health route passes through.
    """

    from app.drive_case_pdf_binary import drive_case_pdf_binary_read
    from worker_identity import _drive_case_pdf_service_for_env

    try:
        service = _drive_case_pdf_service_for_env(env)
    except Exception:
        service = None
    result = await drive_case_pdf_binary_read(service, body=body)
    return Response(
        result.body,
        status=result.status_code,
        headers={
            "Content-Type": result.content_type,
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


class Default(WorkerEntrypoint):
    engine_services_factory = staticmethod(_engine_services_for_env)

    async def drive_general_search(self, payload: Any) -> Any:
        return await _drive_case_folder_rpc_for_env(self.env, "drive_general_search", payload)

    async def drive_general_read(self, payload: Any) -> Any:
        return await _drive_case_folder_rpc_for_env(self.env, "drive_general_read", payload)

    async def drive_case_folder_status(self, payload: Any) -> Any:
        return await _drive_case_folder_rpc_for_env(self.env, "drive_case_folder_status", payload)

    async def drive_case_folder_folders(self, payload: Any) -> Any:
        return await _drive_case_folder_rpc_for_env(self.env, "drive_case_folder_folders", payload)

    async def drive_case_folder_select(self, payload: Any) -> Any:
        return await _drive_case_folder_rpc_for_env(self.env, "drive_case_folder_select", payload)

    async def drive_case_folder_clear(self, payload: Any) -> Any:
        return await _drive_case_folder_rpc_for_env(self.env, "drive_case_folder_clear", payload)

    async def b67_case_pdf_candidates(self, payload: Any) -> Any:
        return await _drive_case_pdf_rpc_for_env(self.env, "b67_case_pdf_candidates", payload)

    async def b67_case_pdf_read(self, payload: Any) -> Any:
        return await _drive_case_pdf_rpc_for_env(self.env, "b67_case_pdf_read", payload)

    async def b67_case_pdf_review_extraction(self, payload: Any) -> Any:
        return await _drive_case_pdf_rpc_for_env(
            self.env, "b67_case_pdf_review_extraction", payload
        )

    async def fetch(self, request: Any) -> Any:
        path = urlparse(str(request.url)).path
        method = str(getattr(request, "method", ""))
        headers = getattr(request, "headers", None)
        content_type = headers.get("content-type") if headers is not None else None

        orchestration_paths = {
            ORCHESTRATE_PATH,
            ORCHESTRATE_RESUME_PATH,
            ORCHESTRATE_CANCEL_PATH,
            ORCHESTRATION_STREAM_PATH,
        }
        idempotency_paths = {
            IDEMPOTENCY_COMPLETED_REPLAY_PATH,
        }
        agent_skill_paths = {
            AGENT_SKILL_RUN_PATH,
            AGENT_SKILL_RESUME_PATH,
            AGENT_SKILL_CANCEL_PATH,
            # #4194: owner-scoped control of an already-issued run and the
            # deployment-gated expired-lease sweep. Same authenticated internal
            # caller boundary; the routes fail closed without the durable gate.
            AGENT_SKILL_RUN_STATUS_PATH,
            AGENT_SKILL_RUN_CANCEL_PATH,
            AGENT_SKILL_RUN_RECOVERY_PATH,
        }
        tool_paths = {
            TOOL_EXECUTE_PATH,
            TOOL_RESUME_PATH,
            TOOL_CANCEL_PATH,
        }
        allowed_paths = {
            HEALTH_PATH,
            STREAM_PATH,
            "/internal/v1/execute",
            RESEARCH_PATH,
            MEMORY_PATH,
            MEMORY_WRITE_PATH,
            B67_CASE_PDF_BINARY_PATH,
        } | orchestration_paths | agent_skill_paths | idempotency_paths | tool_paths
        if path not in allowed_paths:
            result = ServiceResponse(
                status_code=404,
                body={
                    "ok": False,
                    "error": {
                        "code": "not_found",
                        "message": "Internal Engine route not found.",
                        "retryable": False,
                        "metadata": None,
                    },
                },
            )
            return _json_response(result)

        body = b""
        if method.upper() == "POST" and path != HEALTH_PATH:
            max_body_bytes = (
                MAX_MEMORY_REQUEST_BODY_BYTES
                if path in {MEMORY_PATH, MEMORY_WRITE_PATH}
                else MAX_MODEL_EXECUTE_REQUEST_BODY_BYTES
                if path in {
                    EXECUTE_PATH, ORCHESTRATE_PATH,
                    ORCHESTRATION_STREAM_PATH, ORCHESTRATE_RESUME_PATH,
                }
                else MAX_REQUEST_BODY_BYTES
            )
            try:
                body = await read_bounded_worker_request_body(
                    request,
                    max_bytes=max_body_bytes,
                )
            except RequestBodyTooLarge:
                if path in orchestration_paths:
                    _log_orchestration_refusal(b"", "request_too_large")
                message = (
                    "Request body exceeds the safety limit."
                    if path in orchestration_paths or path in tool_paths
                    else "Request body exceeds the internal Engine safety limit."
                )
                return _error_response("request_too_large", message, 413)
            except RequestBodyReadError:
                if path in orchestration_paths:
                    _log_orchestration_refusal(b"", "invalid_request")
                return _error_response(
                    "invalid_request",
                    "Request body could not be read.",
                    400,
                )

        if path != HEALTH_PATH:
            auth_error = _authenticate_non_health_request(self.env, headers, body)
            if auth_error is not None:
                if path in orchestration_paths:
                    code = {401: "service_authentication_failed",
                            403: "service_app_not_authorized",
                            503: "service_identity_unavailable"}.get(
                                getattr(auth_error, "status", 0), "unknown")
                    _log_orchestration_refusal(body, code)
                return auth_error

        if path == B67_CASE_PDF_BINARY_PATH:
            return await _drive_case_pdf_binary_response(self.env, body)

        services = await self.engine_services_factory(self.env)

        if path == ORCHESTRATION_STREAM_PATH:
            # Optional presentation protocol, never execution authority.
            progress_options = (
                {"pc_progress": True}
                if headers is not None and headers.get("X-Padiem-PC-Progress") == "1"
                else {}
            )
            prepared = await services.orchestration.prepare_stream(
                method=method,
                path=path,
                content_type=content_type,
                body=body,
                **progress_options,
            )
            if isinstance(prepared, ServiceResponse):
                _log_orchestration_service_refusal(body, prepared)
                return _json_response(prepared)
            return _ndjson_response(services.orchestration, prepared)

        if path in orchestration_paths:
            handle = services.orchestration.handle
            accepted = headers.get("Accept") if headers is not None else None
            if path == ORCHESTRATE_PATH and accepted == ANSWER_CONTENT_TYPE:
                # The same request and result; a read-only PC answer is shown while it is written.
                handle = partial(answer_live, services.orchestration)
            result = await handle(
                method=method,
                path=path,
                content_type=content_type,
                body=body,
            )
            if isinstance(result, LiveAnswer):
                return _ndjson_response(result, result)
            _log_orchestration_service_refusal(body, result)
            return _json_response(result)

        if path in idempotency_paths:
            # services.idempotency_replay is None only in the unbound
            # composition; replay itself still fails closed inside the service.
            if services.idempotency_replay is None:
                return _error_response(
                    "idempotency_unavailable",
                    "Trusted durable idempotency authority is unavailable.",
                    503,
                )
            result = await services.idempotency_replay.handle(
                method=method,
                path=path,
                content_type=content_type,
                body=body,
            )
            return _json_response(result)

        if path in agent_skill_paths:
            if services.agent_skill is None:
                return _error_response(
                    "agent_skill_runtime_unavailable",
                    "Trusted Agent/Skill runtime authority is unavailable.",
                    503,
                )
            result = await services.agent_skill.handle(
                method=method,
                path=path,
                content_type=content_type,
                body=body,
            )
            return _json_response(result)

        if path in tool_paths:
            # ACT-2 route admission. The shared composition always carries an
            # explicitly unconfigured resolver, so the service itself answers
            # 503 `tool_runtime_unavailable`; this guard covers a foreign
            # composition shape with the same machine-readable fail-closed.
            if services.tool_execution is None:
                return _error_response(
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
            return _json_response(result)

        if path == RESEARCH_PATH:
            result = await services.research.handle(
                method=method,
                path=path,
                content_type=content_type,
                body=body,
            )
            return _json_response(result)

        if path in (MEMORY_PATH, MEMORY_WRITE_PATH):
            result = await services.memory.handle(
                method=method,
                path=path,
                content_type=content_type,
                body=body,
            )
            return _json_response(result)

        if path == STREAM_PATH:
            prepared = await services.streaming.prepare(
                method=method,
                path=path,
                content_type=content_type,
                body=body,
            )
            if isinstance(prepared, ServiceResponse):
                return _json_response(prepared)
            return _ndjson_response(services.streaming, prepared)

        result = await services.completed.handle(
            method=method,
            path=path,
            content_type=content_type,
            body=body,
        )
        if path == HEALTH_PATH and result.status_code == 200:
            health = dict(result.body)
            health["service_identity"] = "required_for_all_non_health_routes"
            caps = health.get("capabilities")
            if isinstance(caps, dict):
                if "completed_run" in caps:
                    health["completed_run"] = caps["completed_run"] == "available"
                if "provider_streaming_run" in caps:
                    health["streaming_run"] = caps["provider_streaming_run"] == "available"
                if "orchestration_run" in caps:
                    health["orchestration_run"] = caps["orchestration_run"] == "available"
            result = ServiceResponse(status_code=200, body=health)
        return _json_response(result)
