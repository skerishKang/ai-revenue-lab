"""B62 server-side bridge to the Engine-owned orchestration client.

B62 owns product presentation and authenticated user intent only. The Engine
remains orchestration/continuation authority. Exact resume payloads are retained
server-side so browser input cannot alter the paused execution identity.
"""

from __future__ import annotations

from padiem_ai_core.conversation_bounds import ConversationTurnOptions, input_too_long_message

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import re
from typing import Any, Protocol
import uuid

from padiem_ai_engine_client import PadiemAiEngineClient, PadiemAiEngineClientError
from padiem_ai_core.orchestration_events import OrchestrationEventKind
from padiem_ai_core.pc_work_failure import pc_work_failure_answer

from .local_engine_transport import LocalEngineTransportError

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")
_CONTINUATION_RE = re.compile(r"^cont_[A-Za-z0-9_-]{8,123}$")
_ALLOWED_EVENT_KINDS = frozenset(item.value for item in OrchestrationEventKind)
_TERMINAL_EVENT_KINDS = frozenset({"run_completed", "run_failed", "run_cancelled"})
_PC_OUTCOMES = frozenset({
    "needs_confirmation", "needs_info", "forbidden", "failed", "completed",
    "plan_incomplete", "stopped",
})


class B62OrchestrationError(RuntimeError):
    def __init__(self, code: str, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.user_message = message
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class OrchestrationSnapshot:
    continuation_ref: str
    user_id: str
    pause_id: str
    engine_request: Mapping[str, Any]
    user_text: str
    conversation_id: str | None
    expires_at: str
    state: str


@dataclass(frozen=True, slots=True)
class B62OrchestrationResult:
    orchestration: Mapping[str, Any]
    answer: str | None
    user_text: str
    conversation_id: str | None
    decision_status: str | None = None
    stream_run_id: str | None = None


class OrchestrationStateStore(Protocol):
    async def save_pause(
        self,
        *,
        user_id: str,
        continuation_ref: str,
        pause_id: str,
        engine_request: Mapping[str, Any],
        user_text: str,
        conversation_id: str | None,
        expires_at: str,
    ) -> None: ...

    async def load_active(self, *, user_id: str, continuation_ref: str) -> OrchestrationSnapshot: ...

    async def record_decision(
        self,
        *,
        snapshot: OrchestrationSnapshot,
        decision_id: str,
        outcome: str,
        authority_ref: str,
        evidence_ref: str,
        decided_at: str,
    ) -> None: ...

    async def set_state(
        self,
        *,
        user_id: str,
        continuation_ref: str,
        state: str,
    ) -> None: ...


def _row_to_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    if isinstance(row, dict):
        return dict(row)
    to_py = getattr(row, "to_py", None)
    if callable(to_py):
        converted = to_py()
        if isinstance(converted, dict):
            return dict(converted)
    try:
        return dict(row)
    except (TypeError, ValueError):
        return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _parse_aware(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise B62OrchestrationError(
            "invalid_orchestration_state",
            "저장된 작업 상태를 확인할 수 없습니다.",
            status_code=503,
        ) from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise B62OrchestrationError(
            "invalid_orchestration_state",
            "저장된 작업 상태를 확인할 수 없습니다.",
            status_code=503,
        )
    return parsed


class D1OrchestrationStateStore:
    """Product-local snapshot/audit store; never the Engine continuation authority."""

    def __init__(self, db: Any) -> None:
        if db is None:
            raise ValueError("D1 binding is required")
        self._db = db

    async def _first(self, sql: str, *values: Any) -> dict[str, Any] | None:
        statement = self._db.prepare(sql)
        if values:
            statement = statement.bind(*values)
        return _row_to_dict(await statement.first())

    async def _run(self, sql: str, *values: Any) -> Any:
        statement = self._db.prepare(sql)
        if values:
            statement = statement.bind(*values)
        return await statement.run()

    async def save_pause(
        self,
        *,
        user_id: str,
        continuation_ref: str,
        pause_id: str,
        engine_request: Mapping[str, Any],
        user_text: str,
        conversation_id: str | None,
        expires_at: str,
    ) -> None:
        now = _now_iso()
        request_json = json.dumps(
            dict(engine_request),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        await self._run(
            "INSERT INTO orchestration_continuations "
            "(continuation_ref, user_id, pause_id, request_json, user_text, conversation_id, expires_at, state, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)",
            continuation_ref,
            user_id,
            pause_id,
            request_json,
            user_text,
            conversation_id,
            expires_at,
            now,
            now,
        )

    async def load_active(self, *, user_id: str, continuation_ref: str) -> OrchestrationSnapshot:
        row = await self._first(
            "SELECT continuation_ref, user_id, pause_id, request_json, user_text, conversation_id, expires_at, state "
            "FROM orchestration_continuations WHERE continuation_ref=? AND user_id=?",
            continuation_ref,
            user_id,
        )
        if row is None or row.get("state") != "active":
            raise B62OrchestrationError(
                "continuation_not_available",
                "이 작업은 더 이상 이어갈 수 없습니다.",
                status_code=409,
            )
        try:
            engine_request = json.loads(str(row.get("request_json", "")))
        except json.JSONDecodeError:
            raise B62OrchestrationError(
                "invalid_orchestration_state",
                "저장된 작업 상태를 확인할 수 없습니다.",
                status_code=503,
            ) from None
        if not isinstance(engine_request, dict):
            raise B62OrchestrationError(
                "invalid_orchestration_state",
                "저장된 작업 상태를 확인할 수 없습니다.",
                status_code=503,
            )
        return OrchestrationSnapshot(
            continuation_ref=str(row.get("continuation_ref", "")),
            user_id=str(row.get("user_id", "")),
            pause_id=str(row.get("pause_id", "")),
            engine_request=engine_request,
            user_text=str(row.get("user_text", "")),
            conversation_id=(
                str(row.get("conversation_id")) if row.get("conversation_id") is not None else None
            ),
            expires_at=str(row.get("expires_at", "")),
            state="active",
        )

    async def record_decision(
        self,
        *,
        snapshot: OrchestrationSnapshot,
        decision_id: str,
        outcome: str,
        authority_ref: str,
        evidence_ref: str,
        decided_at: str,
    ) -> None:
        # 승인은 한 번만 잡힌다. 두 번 누르거나 다시 보낸 승인은 여기서 거절된다.
        claimed = await self._first(
            "UPDATE orchestration_continuations SET state='resuming', updated_at=? "
            "WHERE continuation_ref=? AND user_id=? AND state='active' RETURNING continuation_ref",
            _now_iso(),
            snapshot.continuation_ref,
            snapshot.user_id,
        )
        if claimed is None:
            raise B62OrchestrationError(
                "continuation_not_available",
                "이 작업은 더 이상 이어갈 수 없습니다.",
                status_code=409,
            )
        try:
            await self._run(
                "INSERT INTO orchestration_decisions "
                "(decision_id, continuation_ref, user_id, pause_id, outcome, authority_ref, evidence_ref, decided_at, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                decision_id,
                snapshot.continuation_ref,
                snapshot.user_id,
                snapshot.pause_id,
                outcome,
                authority_ref,
                evidence_ref,
                decided_at,
                _now_iso(),
            )
        except Exception:
            # 결정을 남기지 못했으면 엔진을 부르지 않으므로 다시 승인받을 수 있게 되돌린다.
            await self.set_state(
                user_id=snapshot.user_id, continuation_ref=snapshot.continuation_ref, state="active")
            raise

    async def set_state(
        self,
        *,
        user_id: str,
        continuation_ref: str,
        state: str,
    ) -> None:
        if state not in {"active", "resumed", "completed", "denied", "cancelled", "expired"}:
            raise ValueError("unsupported orchestration state")
        await self._run(
            "UPDATE orchestration_continuations SET state=?, updated_at=? "
            "WHERE continuation_ref=? AND user_id=?",
            state,
            _now_iso(),
            continuation_ref,
            user_id,
        )


def _safe_id(name: str, value: Any) -> str:
    if not isinstance(value, str) or not _SAFE_ID_RE.fullmatch(value):
        raise B62OrchestrationError(
            "invalid_engine_response",
            "AI 작업 상태를 안전하게 표시할 수 없습니다.",
            status_code=502,
        )
    return value


def _safe_events(raw_events: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_events, list) or not raw_events:
        raise B62OrchestrationError(
            "invalid_engine_response",
            "AI 작업 상태를 확인할 수 없습니다.",
            status_code=502,
        )
    out: list[dict[str, Any]] = []
    previous = 0
    for raw in raw_events:
        if not isinstance(raw, Mapping):
            raise B62OrchestrationError("invalid_engine_response", "AI 작업 상태를 확인할 수 없습니다.", status_code=502)
        kind = raw.get("kind")
        sequence = raw.get("sequence")
        if kind not in _ALLOWED_EVENT_KINDS or isinstance(sequence, bool) or not isinstance(sequence, int) or sequence <= previous:
            raise B62OrchestrationError("invalid_engine_response", "AI 작업 상태를 확인할 수 없습니다.", status_code=502)
        previous = sequence
        out.append(
            {
                "event_id": _safe_id("event_id", raw.get("event_id")),
                "run_id": _safe_id("run_id", raw.get("run_id")),
                "trace_id": _safe_id("trace_id", raw.get("trace_id")),
                "app_id": _safe_id("app_id", raw.get("app_id")),
                "kind": kind,
                "sequence": sequence,
            }
        )
    return out


def project_public_orchestration(raw: Any) -> dict[str, Any]:
    """Project only B62-safe lifecycle data; drop route/context/plan/tool metadata."""
    if not isinstance(raw, Mapping):
        raise B62OrchestrationError("invalid_engine_response", "AI 작업 응답을 확인할 수 없습니다.", status_code=502)
    events = _safe_events(raw.get("events"))
    latest = events[-1]["kind"]
    public: dict[str, Any] = {
        "events": events,
        "approval_pause": None,
        "continuation_ref": None,
        "answer": None,
    }
    pause = raw.get("approval_pause")
    if latest == "approval_paused" or pause is not None:
        ref = raw.get("continuation_ref")
        if not isinstance(ref, str) or not _CONTINUATION_RE.fullmatch(ref) or not isinstance(pause, Mapping):
            raise B62OrchestrationError("invalid_engine_response", "확인이 필요한 작업 상태를 확인할 수 없습니다.", status_code=502)
        pause_id = _safe_id("pause_id", pause.get("continuation_id"))
        requirement = pause.get("requirement")
        expires_at = pause.get("expires_at")
        if pause.get("status") != "paused" or requirement not in {"user_confirmation", "external_authorization"} or not isinstance(expires_at, str):
            raise B62OrchestrationError("invalid_engine_response", "확인이 필요한 작업 상태를 확인할 수 없습니다.", status_code=502)
        _parse_aware(expires_at)
        public["approval_pause"] = {
            "status": "paused",
            "continuation_id": pause_id,
            "requirement": requirement,
            "expires_at": expires_at,
        }
        public["continuation_ref"] = ref
    if latest == "run_completed":
        execution = raw.get("execution")
        answer = execution.get("answer") if isinstance(execution, Mapping) else None
        if not isinstance(answer, str) or not answer.strip():
            raise B62OrchestrationError("invalid_engine_response", "AI가 표시할 답변을 만들지 못했습니다.", status_code=502)
        public["answer"] = answer.strip()
    if latest in _TERMINAL_EVENT_KINDS and public["approval_pause"] is not None:
        raise B62OrchestrationError("invalid_engine_response", "AI 작업 상태가 서로 충돌합니다.", status_code=502)
    outcome = raw.get("pc_outcome")
    if isinstance(outcome, str) and outcome in _PC_OUTCOMES:
        public["pc_outcome"] = outcome
        if outcome == "failed" and pc_work_failure_answer(raw.get("pc_failure_reason")) is not None:
            public["pc_failure_reason"] = raw["pc_failure_reason"]
        if outcome == "forbidden" and raw.get("pc_scope_needed") == "files_write":
            public["pc_scope_needed"] = "files_write"
    return public


def project_cancel_result(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping) or raw.get("status") != "cancelled":
        raise B62OrchestrationError("invalid_engine_response", "작업 취소 결과를 확인할 수 없습니다.", status_code=502)
    events = _safe_events(raw.get("events"))
    if events[-1]["kind"] != "run_cancelled":
        raise B62OrchestrationError("invalid_engine_response", "작업 취소 결과를 확인할 수 없습니다.", status_code=502)
    return {"events": events, "approval_pause": None, "continuation_ref": None, "answer": None}


# #5568: the Chat composer may show one reason line for a failed orchestration
# turn. A code crosses only as a well-formed identifier; anything else becomes
# unknown_error. The copy is authored here and never copied from the Engine
# response, so provider text and route/stack fragments cannot project.
_ENGINE_ERROR_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_ENGINE_ERROR_MESSAGES: dict[str, str] = {
    "input_too_long": input_too_long_message(),
    "upstream_auth_error": "AI 서비스 인증 확인에 실패했습니다. 잠시 후 다시 시도해 주세요.",
    "upstream_request_error": "현재 AI 모델이 요청을 처리할 수 없습니다. 잠시 후 다시 시도해 주세요.",
    "custom_provider_reasoning_rejected": "선택한 모델이 이 추론 강도를 받지 않았습니다. 추론 강도를 '기본'으로 바꾸거나 다른 모델을 선택해 주세요.",
    "upstream_server_error": "AI 모델 제공자 측에서 일시적 오류가 발생했습니다. 잠시 후 다시 시도해 주세요.",
    "upstream_timeout": "AI 응답 시간이 초과되었습니다. 잠시 후 다시 시도해 주세요.",
    "timeout": "AI 응답 시간이 초과되었습니다. 잠시 후 다시 시도해 주세요.",
    "upstream_rate_limited": "AI 사용량이 잠시 많습니다. 잠시 후 다시 시도해 주세요.",
    "upstream_unavailable": "AI 연결이 잠시 불안정합니다. 다시 시도해 주세요.",
    "upstream_response_too_large": "답변이 너무 커서 안전하게 표시할 수 없습니다.",
    "tier_not_available": "현재 이용 등급 이하의 AI 등급을 선택해 주세요.",
    "pc_scope_denied": "선택한 PC에 접근할 수 없습니다. 연결을 확인해 주세요.",
    "pc_work_not_completed": "PC 작업을 하지 못했어요. 다시 시도해 주세요.",
    "continuation_identity_mismatch": "이전 작업과 현재 확인 요청이 일치하지 않습니다.",
    "continuation_expired": "확인 가능한 시간이 지나 작업을 이어갈 수 없습니다.",
    "approval_decision_expired": "확인 가능한 시간이 지나 작업을 이어갈 수 없습니다.",
}
_UNKNOWN_ENGINE_ERROR_MESSAGE = "AI 작업을 처리하지 못했습니다. 다시 시도해 주세요."
# 답변 시간 예산: the copy the browser already receives for an Engine timeout, reused when
# Chat itself has to stop waiting inside the answer budget.
ENGINE_TIMEOUT_MESSAGE = _ENGINE_ERROR_MESSAGES["upstream_timeout"]

#: #9585: Engine codes that prove the provider itself answered 429/503 or timed
#: out (Core ``upstream_*`` fact), normalized to the Chat-safe names the deploy
#: checks degrade on. The generic ``upstream_error`` / transport
#: ``upstream_unavailable`` / unknown codes never enter this map, so they stay
#: FAIL. ``upstream_busy`` is the Chat-side busy copy for rate limiting; the
#: Engine's ``upstream_rate_limited`` normalizes to it here.
_PROVIDER_CONGESTION_MAP: dict[str, str] = {
    "upstream_server_error": "provider_server_error",
    "upstream_rate_limited": "upstream_busy",
}
_PROVIDER_CONGESTION_MESSAGES: dict[str, str] = {
    "provider_server_error": _ENGINE_ERROR_MESSAGES["upstream_server_error"],
    "upstream_busy": "AI 사용량이 잠시 많습니다. 잠시 후 다시 시도해 주세요.",
    "upstream_timeout": ENGINE_TIMEOUT_MESSAGE,
}


def _engine_error(exc: PadiemAiEngineClientError) -> B62OrchestrationError:
    raw_code = exc.code if isinstance(exc.code, str) and _ENGINE_ERROR_CODE_RE.match(exc.code) else "unknown_error"
    status = exc.status if isinstance(exc.status, int) and 400 <= exc.status <= 599 else 502
    # #9585: carry the provider-congestion fact across the Engine->Chat
    # boundary as a safe code. ``metadata.upstream_status_code`` is the
    # provider's own HTTP status when present and must agree (503/429/504);
    # disagreements fail closed to the raw safe code (still FAIL downstream),
    # never to a congestion name.
    metadata = getattr(exc, "metadata", None)
    upstream_status = metadata.get("upstream_status_code") if isinstance(metadata, Mapping) else None
    if raw_code in _PROVIDER_CONGESTION_MAP and type(upstream_status) is int and upstream_status in {429, 503, 504}:
        code = _PROVIDER_CONGESTION_MAP[raw_code]
        return B62OrchestrationError(
            code,
            _PROVIDER_CONGESTION_MESSAGES[code],
            status_code=status,
        )
    if raw_code == "upstream_timeout":
        return B62OrchestrationError(
            "upstream_timeout",
            ENGINE_TIMEOUT_MESSAGE,
            status_code=status,
        )
    return B62OrchestrationError(
        raw_code,
        _ENGINE_ERROR_MESSAGES.get(raw_code, _UNKNOWN_ENGINE_ERROR_MESSAGE),
        status_code=status,
    )


def _transport_error(exc: LocalEngineTransportError) -> B62OrchestrationError:
    if getattr(exc, "timed_out", False):
        return B62OrchestrationError(
            "upstream_timeout",
            ENGINE_TIMEOUT_MESSAGE,
            status_code=504,
        )
    return B62OrchestrationError(
        "upstream_unavailable",
        _ENGINE_ERROR_MESSAGES["upstream_unavailable"],
        status_code=502,
    )


class B62EngineOrchestrationBridge:
    def __init__(self, *, client: PadiemAiEngineClient, store: OrchestrationStateStore) -> None:
        if client is None or store is None:
            raise ValueError("client and store are required")
        self._client = client
        self._store = store
        self.ready = True

    @staticmethod
    def build_engine_request(
        *,
        user_id: str,
        messages: Sequence[Mapping[str, str]],
        skill: Any,
        model_id: str,
        conversation_id: str | None,
        additional_system_context: str | None = None,
        subject_id: str | None = None,
        agent_plan: Mapping[str, Any] | None = None,
        tool_arguments: Mapping[str, Any] | None = None,
        session_id: str | None = None,
        product_identity: str | None = None,
        pc_tools: Mapping[str, Any] | None = None,
        byok_selection: Mapping[str, str] | None = None,
        pc_action_context: Sequence[Mapping[str, Any]] | None = None,
        pc_delegation: Mapping[str, Any] | None = None,
        pc_gateway: Mapping[str, Any] | None = None,
        timeout_seconds: float | None = None,
        conversation_options: ConversationTurnOptions | None = None,
        pc_first_decision: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        _safe_id("user_id", user_id)
        trace_id = f"b62_orch_{uuid.uuid4().hex[:24]}"
        agent_id = f"b62_{getattr(skill, 'id', 'auto')}"
        # A caller-resolved canonical subject may replace the product-local
        # owner key on the Engine wire only; history/audit rows keep user_id.
        # Agent plan/tool arguments select one explicit Engine tool lane
        # (e.g. the Chat PC drive inventory); absent means the default answer
        # lane, exactly as before.
        if subject_id is not None:
            _safe_id("subject_id", subject_id)
        for name, value in (("agent_plan", agent_plan), ("tool_arguments", tool_arguments)):
            if value is not None and not isinstance(value, Mapping):
                raise B62OrchestrationError(
                    "invalid_engine_request",
                    "AI 작업 요청 형식이 올바르지 않습니다.",
                    status_code=500,
                )
        skill_instruction = getattr(skill, "system_instruction", None)
        # #5347: same composition arithmetic the Chat stream route applies in
        # b14_client._execution_request: product identity first, skill after.
        if product_identity is not None and skill_instruction:
            system_instruction = f"{product_identity} {skill_instruction}"
        else:
            system_instruction = product_identity or skill_instruction
        from .b14_client import _messages_for_b14

        request: dict[str, Any] = {
            "agent": {
                "id": _safe_id("agent_id", agent_id),
                "title": str(getattr(skill, "title", "Padiem Chat")),
                "description": str(getattr(skill, "description", "Padiem Chat request")),
                "system_instruction": system_instruction,
                "task_type": str(getattr(skill, "task_type", "general")),
                "optimize_for": str(getattr(skill, "optimize_for", "balanced")),
                "max_tokens": getattr(skill, "max_tokens", None),
                # One same-route retry keeps a transient provider 5xx from
                # spending the turn on a slower fallback model. BYOK spends the
                # caller's key, so it keeps its existing no-retry contract.
                "model_policy": {"model": model_id, "max_retries": 0 if byok_selection is not None else 1},
            },
            "messages": _messages_for_b14(list(messages)),
            "trace_id": trace_id,
            "execution_context": {"trace_id": trace_id},
            "subject_id": subject_id if subject_id is not None else user_id,
            "max_retries": 3,
            "require_evidence": False,
            "require_verification": False,
        }
        # 답변 시간 예산: the front door gives the answer request 60s. Chat forwards what
        # is left after grounding as the Engine execution budget, so the B14
        # chain cannot outlive the browser's response. Late/NaN values are
        # clamped to the Engine client's own 1-3600s contract rather than
        # widening the request.
        if timeout_seconds is not None:
            try:
                bounded = float(timeout_seconds)
            except (TypeError, ValueError):
                raise B62OrchestrationError(
                    "invalid_engine_request",
                    "AI 작업 요청 형식이 올바르지 않습니다.",
                    status_code=500,
                ) from None
            if not math.isfinite(bounded):
                raise B62OrchestrationError(
                    "invalid_engine_request",
                    "AI 작업 요청 형식이 올바르지 않습니다.",
                    status_code=500,
                )
            request["execution_context"]["timeout_seconds"] = min(3600.0, max(1.0, bounded))
        if conversation_options is not None and byok_selection is None:
            # The verified administrator grade keeps ``admin`` on the way to B14;
            # every other grade travels as its own product grade.
            transport_grade = conversation_options.grade
            request["agent"]["model_policy"].update(
                product_tier=transport_grade, conversation_options=conversation_options.to_dict(),
            )
        if byok_selection is not None:
            request["agent"]["model_policy"].update(
                user_credential_required=True, byok_selection=dict(byok_selection))
            request["max_retries"] = 0
        if agent_plan is not None:
            request["agent_plan"] = dict(agent_plan)
            # #5573 Owner decision: PC tool turns have no execution deadline.
            # Match the server-authored PC plan, including tool-call entry;
            # ordinary requests retain their exact existing wire shape.
            from .chat_pc_drive import CHAT_PC_QUERY_AGENT_ID

            if agent_plan.get("agent_id") == CHAT_PC_QUERY_AGENT_ID:
                request["execution_context"]["timeout_seconds"] = None
        if tool_arguments is not None:
            request["tool_arguments"] = dict(tool_arguments)
        if session_id is not None:
            _safe_id("session_id", session_id)
            request["session_id"] = session_id
        elif conversation_id is not None:
            request["session_id"] = conversation_id
        if additional_system_context:
            request["additional_system_context"] = additional_system_context
        if pc_tools is not None:
            from padiem_ai_core.pc_device_identity import is_pc_device_id
            scopes = pc_tools.get("allowed_scopes") if isinstance(pc_tools, Mapping) else None
            if (agent_plan is not None or tool_arguments is not None
                    or not isinstance(pc_tools, Mapping)
                    or set(pc_tools) != {"device_id", "allowed_scopes"}
                    or not is_pc_device_id(pc_tools.get("device_id"))
                    or not isinstance(scopes, list) or not scopes
                    or any(v not in ("query_drives", "files_list", "files", "files_write", "files_edit",
                     "files_search_contents", "files_info", "files_chunk", "browser") for v in scopes)
                    or len(set(scopes)) != len(scopes)
                    or not request.get("subject_id") or not request.get("session_id")):
                raise B62OrchestrationError("invalid_engine_request", "PC 도구 요청을 확인할 수 없습니다.", status_code=500)
            request["pc_tools"] = {"device_id": pc_tools["device_id"], "allowed_scopes": list(scopes)}
        if pc_action_context is not None:
            request["pc_action_context"] = [dict(record) for record in pc_action_context]
        if pc_delegation is not None:
            from padiem_ai_core.pc_delegation import parse_pc_delegation

            request["pc_delegation"] = parse_pc_delegation(pc_delegation)
        if pc_gateway is not None:
            from padiem_ai_core.pc_gateway import parse_pc_gateway
            request["pc_gateway"] = parse_pc_gateway(pc_gateway)
        if pc_first_decision is not None:
            from padiem_ai_core.pc_first_decision import parse_pc_first_decision
            request["pc_first_decision"] = parse_pc_first_decision(pc_first_decision)
        return request

    async def _persist_pause(
        self,
        *,
        public: Mapping[str, Any],
        engine_request: Mapping[str, Any],
        user_id: str,
        user_text: str,
        conversation_id: str | None,
    ) -> None:
        pause = public.get("approval_pause")
        ref = public.get("continuation_ref")
        if pause is None:
            return
        assert isinstance(pause, Mapping) and isinstance(ref, str)
        await self._store.save_pause(
            user_id=user_id,
            continuation_ref=ref,
            pause_id=str(pause["continuation_id"]),
            engine_request=engine_request,
            user_text=user_text,
            conversation_id=conversation_id,
            expires_at=str(pause["expires_at"]),
        )

    async def start(
        self,
        *,
        user_id: str,
        messages: Sequence[Mapping[str, str]],
        skill: Any,
        model_id: str,
        user_text: str,
        conversation_id: str | None,
        additional_system_context: str | None = None,
        subject_id: str | None = None,
        agent_plan: Mapping[str, Any] | None = None,
        tool_arguments: Mapping[str, Any] | None = None,
        session_id: str | None = None,
        product_identity: str | None = None,
        pc_action_context: Sequence[Mapping[str, Any]] | None = None,
        byok_selection: Mapping[str, str] | None = None,
        pc_delegation: Mapping[str, Any] | None = None,
        pc_gateway: Mapping[str, Any] | None = None,
        timeout_seconds: float | None = None,
        conversation_options: ConversationTurnOptions | None = None,
        on_text: Callable[[str], None] | None = None,
        pc_first_decision: Mapping[str, Any] | None = None,
    ) -> B62OrchestrationResult:
        engine_request = self.build_engine_request(
            user_id=user_id,
            messages=messages,
            skill=skill,
            model_id=model_id,
            conversation_id=conversation_id,
            additional_system_context=additional_system_context,
            subject_id=subject_id,
            agent_plan=agent_plan,
            tool_arguments=tool_arguments,
            session_id=session_id,
            product_identity=product_identity,
            pc_action_context=pc_action_context,
            **({"byok_selection": byok_selection} if byok_selection is not None else {}),
            pc_delegation=pc_delegation,
            pc_gateway=pc_gateway,
            timeout_seconds=timeout_seconds,
            **({"conversation_options": conversation_options} if conversation_options is not None else {}),
            **({"pc_first_decision": pc_first_decision} if pc_first_decision is not None else {}),
        )
        try:
            raw = await self._client.orchestrate(
                engine_request, **({"on_text": on_text} if on_text is not None else {}))
        except PadiemAiEngineClientError as exc:
            raise _engine_error(exc) from exc
        except LocalEngineTransportError as exc:
            raise _transport_error(exc) from exc
        public = project_public_orchestration(raw)
        await self._persist_pause(
            public=public,
            engine_request=engine_request,
            user_id=user_id,
            user_text=user_text,
            conversation_id=conversation_id,
        )
        answer = public.get("answer") if isinstance(public.get("answer"), str) else None
        return B62OrchestrationResult(public, answer, user_text, conversation_id)

    async def start_stream(
        self, *, user_id: str, messages: Sequence[Mapping[str, str]], skill: Any,
        model_id: str, user_text: str, conversation_id: str | None,
        pc_tools: Mapping[str, Any] | None, subject_id: str | None, session_id: str,
        byok_selection: Mapping[str, str] | None = None,
        additional_system_context: str | None = None, product_identity: str | None = None,
        pc_action_context: Sequence[Mapping[str, Any]] | None = None,
        pc_delegation: Mapping[str, Any] | None = None,
        pc_gateway: Mapping[str, Any] | None = None,
        timeout_seconds: float | None = None,
        conversation_options: ConversationTurnOptions | None = None,
    ):
        request = self.build_engine_request(
            user_id=user_id, messages=messages, skill=skill, model_id=model_id,
            conversation_id=conversation_id, pc_tools=pc_tools,
            subject_id=subject_id, session_id=session_id,
            additional_system_context=additional_system_context, product_identity=product_identity,
            pc_action_context=pc_action_context,
            pc_delegation=pc_delegation,
            pc_gateway=pc_gateway,
            **({"byok_selection": byok_selection} if byok_selection is not None else {}),
            timeout_seconds=timeout_seconds,
            **({"conversation_options": conversation_options} if conversation_options is not None else {}),
        )
        iterator = self._client.stream_orchestration(request, pc_progress=pc_tools is not None)
        try:
            async for record in iterator:
                if "orchestration" not in record:
                    yield record
                    continue
                public = project_public_orchestration(record["orchestration"])
                await self._persist_pause(
                    public=public, engine_request=request, user_id=user_id,
                    user_text=user_text, conversation_id=conversation_id,
                )
                yield {"result": B62OrchestrationResult(
                    public, public.get("answer"), user_text, conversation_id,
                )}
        except PadiemAiEngineClientError as exc:
            raise _engine_error(exc) from exc
        except LocalEngineTransportError as exc:
            raise _transport_error(exc) from exc
        finally:
            close = getattr(iterator, "aclose", None)
            if callable(close):
                await close()

    async def resume(
        self,
        *,
        user_id: str,
        continuation_ref: str,
        pause_id: str,
        outcome: str,
        user_credential_resolver: Any = None,
        pc_run: Any = None,
    ) -> B62OrchestrationResult:
        snapshot = await self._store.load_active(user_id=user_id, continuation_ref=continuation_ref)
        if snapshot.pause_id != pause_id:
            raise B62OrchestrationError(
                "continuation_identity_mismatch",
                "확인 요청이 현재 작업과 일치하지 않습니다.",
                status_code=409,
            )
        if pc_run is not None:
            await pc_run.bind(snapshot.engine_request)
        if _parse_aware(snapshot.expires_at) <= datetime.now(timezone.utc):
            await self._store.set_state(user_id=user_id, continuation_ref=continuation_ref, state="expired")
            raise B62OrchestrationError("continuation_expired", "확인 가능한 시간이 지나 작업을 이어갈 수 없습니다.", status_code=409)
        if outcome not in {"approved", "denied"}:
            raise B62OrchestrationError("invalid_approval_intent", "확인 선택이 올바르지 않습니다.", status_code=422)

        decision_id = f"decision_{uuid.uuid4().hex}"
        authority_ref = f"b62_session:{user_id}"
        evidence_ref = f"b62_decision:{decision_id}"
        decided_at = _now_iso()
        await self._store.record_decision(
            snapshot=snapshot,
            decision_id=decision_id,
            outcome=outcome,
            authority_ref=authority_ref,
            evidence_ref=evidence_ref,
            decided_at=decided_at,
        )
        if pc_run is not None and outcome == "approved":
            await pc_run.approved()
        resume_request = dict(snapshot.engine_request)
        resume_request["continuation_ref"] = snapshot.continuation_ref
        resume_request["decision"] = {
            "decision_id": decision_id,
            "pause_id": snapshot.pause_id,
            "outcome": outcome,
            "authority_ref": authority_ref,
            "evidence_ref": evidence_ref,
            "decided_at": decided_at,
        }
        selection = resume_request.get("agent", {}).get("model_policy", {}).get("byok_selection")
        if selection is not None:
            if not callable(user_credential_resolver):
                raise B62OrchestrationError("byok_credential_required", "사용자 키를 다시 확인해 주세요.", status_code=409)
            resolved = await user_credential_resolver(selection)
            if resolved is None:
                raise B62OrchestrationError("byok_credential_required", "사용자 키를 다시 확인해 주세요.", status_code=409)
            resume_request["user_credential_ref"] = resolved[1]
        try:
            raw = await self._client.resume_orchestration(resume_request)
        except PadiemAiEngineClientError as exc:
            if exc.code == "approval_denied":
                await self._store.set_state(user_id=user_id, continuation_ref=continuation_ref, state="denied")
                return B62OrchestrationResult(
                    {"events": [], "approval_pause": None, "continuation_ref": None, "answer": None},
                    None,
                    snapshot.user_text,
                    snapshot.conversation_id,
                    decision_status="denied",
                )
            raise await self._reopened(_engine_error(exc), user_id, continuation_ref, pc_run) from exc
        except LocalEngineTransportError as exc:
            raise await self._reopened(_transport_error(exc), user_id, continuation_ref, pc_run) from exc

        try:
            public = project_public_orchestration(raw)
        except B62OrchestrationError:
            if pc_run is not None:
                pc_run.answer_unreadable()
            raise
        next_pause = public.get("approval_pause")
        await self._store.set_state(
            user_id=user_id,
            continuation_ref=continuation_ref,
            state="resumed" if next_pause is not None else "completed",
        )
        if next_pause is not None:
            await self._persist_pause(
                public=public,
                engine_request=snapshot.engine_request,
                user_id=user_id,
                user_text=snapshot.user_text,
                conversation_id=snapshot.conversation_id,
            )
            if pc_run is not None:
                await pc_run.waits_again()
        answer = public.get("answer") if isinstance(public.get("answer"), str) else None
        return B62OrchestrationResult(
            public, answer, snapshot.user_text, snapshot.conversation_id,
            stream_run_id=(snapshot.engine_request.get("session_id")
                if "pc_tools" in snapshot.engine_request else None),
        )

    async def _reopened(
        self, error: B62OrchestrationError, user_id: str, continuation_ref: str, pc_run: Any,
    ) -> B62OrchestrationError:
        """다시 승인받을 수 있게 연다. PC로 명령이 나갔을 수 있으면 열지 않는다."""
        if pc_run is None or await pc_run.may_retry(error.code):
            await self._store.set_state(user_id=user_id, continuation_ref=continuation_ref, state="active")
        return error

    async def cancel(
        self, *, user_id: str, continuation_ref: str, pc_run: Any = None,
    ) -> B62OrchestrationResult:
        snapshot = await self._store.load_active(user_id=user_id, continuation_ref=continuation_ref)
        if pc_run is not None:
            await pc_run.bind(snapshot.engine_request)
        try:
            raw = await self._client.cancel_orchestration_pause(
                {"continuation_ref": snapshot.continuation_ref, "reason": "user_cancelled"}
            )
        except PadiemAiEngineClientError as exc:
            raise _engine_error(exc) from exc
        except LocalEngineTransportError as exc:
            raise _transport_error(exc) from exc
        public = project_cancel_result(raw)
        await self._store.set_state(user_id=user_id, continuation_ref=continuation_ref, state="cancelled")
        return B62OrchestrationResult(
            public,
            None,
            snapshot.user_text,
            snapshot.conversation_id,
            decision_status="cancelled",
        )
