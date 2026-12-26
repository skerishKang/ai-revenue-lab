"""Canonical-subject variant of the B62 Engine orchestration bridge.

The existing B62 `usr_*` remains the product-local owner key for history and
orchestration snapshot/audit rows. Only the Engine request `subject_id` is
replaced with a freshly resolved Shared Control Plane canonical subject.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
import re
from typing import Any, Protocol

from padiem_ai_core.conversation_bounds import ConversationTurnOptions

from .control_plane_identity import IdentityBridgeError
from .orchestration_bridge import B62EngineOrchestrationBridge, B62OrchestrationError

_ENGINE_SUBJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/-]{0,127}$")


#: The one agent whose steps come back to Chat as signed PC calls.
_PC_AGENT_ID = "agent:padiem:chat-pc-query@1"


def _is_pc_plan(agent_plan: Mapping[str, Any] | None) -> bool:
    return isinstance(agent_plan, Mapping) and agent_plan.get("agent_id") == _PC_AGENT_ID


class CanonicalSubjectResolver(Protocol):
    async def resolve_subject_id(self, *, product_user_id: str) -> str: ...


def _canonical_error(exc: IdentityBridgeError) -> B62OrchestrationError:
    status = exc.status_code if 400 <= exc.status_code <= 599 else 503
    return B62OrchestrationError(
        exc.code,
        "공용 AI 작업에 사용할 인증 정보를 확인할 수 없습니다.",
        status_code=status,
    )


class CanonicalSubjectB62EngineOrchestrationBridge(B62EngineOrchestrationBridge):
    """Use current canonical subject for Engine while preserving B62 ownership IDs."""

    def __init__(self, *args: Any, canonical_subject_resolver: CanonicalSubjectResolver, **kwargs: Any) -> None:
        if canonical_subject_resolver is None:
            raise ValueError("canonical_subject_resolver is required")
        super().__init__(*args, **kwargs)
        self._canonical_subject_resolver = canonical_subject_resolver
        self._asking: set[asyncio.Future] = set()
        self._current_engine_subject: ContextVar[str | None] = ContextVar(
            "b62_current_engine_canonical_subject",
            default=None,
        )

    def _ask_callback_owner(self, subject_id: str, *, pc_turn: bool) -> None:
        """Ask for the member of this subject while the Engine is still checking the usage.

        A PC turn's first signed callback has to resolve exactly this link, and nobody waits for it before.
        The callback still asks and judges for itself: it joins this read, or finds its answer in the same
        cache with the same lifetime. Nothing is taken from the answer here, and a failure is asked again.
        """
        ask = getattr(self._canonical_subject_resolver, "resolve_product_user", None)
        if not pc_turn or not callable(ask):
            return
        asking = asyncio.ensure_future(ask(subject_id=subject_id))
        self._asking.add(asking)

        def answered(done: asyncio.Future) -> None:
            self._asking.discard(done)
            if not done.cancelled():
                done.exception()  # the callback meets the same refusal and answers with it

        asking.add_done_callback(answered)

    async def _resolve_engine_subject(self, product_user_id: str) -> str:
        try:
            subject_id = await self._canonical_subject_resolver.resolve_subject_id(
                product_user_id=product_user_id
            )
        except IdentityBridgeError as exc:
            raise _canonical_error(exc) from exc
        except Exception as exc:
            raise B62OrchestrationError(
                "control_plane_session_unavailable",
                "공용 AI 작업에 사용할 인증 정보를 확인할 수 없습니다.",
                status_code=503,
            ) from exc
        if not isinstance(subject_id, str) or not _ENGINE_SUBJECT_RE.fullmatch(subject_id):
            raise B62OrchestrationError(
                "canonical_subject_invalid",
                "공용 AI 작업에 사용할 사용자 식별자를 확인할 수 없습니다.",
                status_code=503,
            )
        return subject_id

    def build_engine_request(
        self,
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
        resolved_subject_id = self._current_engine_subject.get()
        if resolved_subject_id is None:
            raise B62OrchestrationError(
                "canonical_subject_unavailable",
                "공용 AI 작업에 사용할 사용자 식별자를 확인할 수 없습니다.",
                status_code=503,
            )
        if subject_id is not None and subject_id != resolved_subject_id:
            raise B62OrchestrationError(
                "canonical_subject_mismatch",
                "현재 인증 사용자와 AI 작업의 사용자 식별자가 일치하지 않습니다.",
                status_code=409,
            )
        return B62EngineOrchestrationBridge.build_engine_request(
            user_id=resolved_subject_id,
            messages=messages,
            skill=skill,
            model_id=model_id,
            conversation_id=conversation_id,
            additional_system_context=additional_system_context,
            subject_id=resolved_subject_id,
            agent_plan=agent_plan,
            tool_arguments=tool_arguments,
            session_id=session_id,
            product_identity=product_identity,
            pc_tools=pc_tools,
            pc_action_context=pc_action_context,
            pc_delegation=pc_delegation,
            pc_gateway=pc_gateway,
            **({"byok_selection": byok_selection} if byok_selection is not None else {}),
            timeout_seconds=timeout_seconds,
            **({"conversation_options": conversation_options} if conversation_options is not None else {}),
            **({"pc_first_decision": pc_first_decision} if pc_first_decision is not None else {}),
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
        pc_delegation: Mapping[str, Any] | None = None,
        pc_gateway: Mapping[str, Any] | None = None,
        timeout_seconds: float | None = None,
        conversation_options: ConversationTurnOptions | None = None,
        byok_selection: Mapping[str, str] | None = None,
        on_text: Callable[[str], None] | None = None,
        pc_first_decision: Mapping[str, Any] | None = None,
    ):
        resolved_subject_id = await self._resolve_engine_subject(user_id)
        if subject_id is not None and subject_id != resolved_subject_id:
            raise B62OrchestrationError(
                "canonical_subject_mismatch",
                "현재 인증 사용자와 AI 작업의 사용자 식별자가 일치하지 않습니다.",
                status_code=409,
            )
        self._ask_callback_owner(resolved_subject_id, pc_turn=_is_pc_plan(agent_plan))
        token = self._current_engine_subject.set(resolved_subject_id)
        try:
            return await super().start(
                user_id=user_id,
                messages=messages,
                skill=skill,
                model_id=model_id,
                user_text=user_text,
                conversation_id=conversation_id,
                additional_system_context=additional_system_context,
                subject_id=resolved_subject_id,
                agent_plan=agent_plan,
                tool_arguments=tool_arguments,
                session_id=session_id,
                product_identity=product_identity,
                pc_action_context=pc_action_context,
                pc_delegation=pc_delegation,
                pc_gateway=pc_gateway,
                timeout_seconds=timeout_seconds,
                **({"conversation_options": conversation_options} if conversation_options is not None else {}),
                **({"byok_selection": byok_selection} if byok_selection is not None else {}),
                **({"on_text": on_text} if on_text is not None else {}),
                **({"pc_first_decision": pc_first_decision} if pc_first_decision is not None else {}),
            )
        finally:
            self._current_engine_subject.reset(token)

    async def start_stream(
        self,
        *,
        user_id: str,
        messages: Sequence[Mapping[str, str]],
        skill: Any,
        model_id: str,
        user_text: str,
        conversation_id: str | None,
        subject_id: str | None,
        session_id: str,
        byok_selection: Mapping[str, str] | None = None,
        pc_tools: Mapping[str, Any] | None = None,
        additional_system_context: str | None = None,
        product_identity: str | None = None,
        pc_action_context: Sequence[Mapping[str, Any]] | None = None,
        pc_delegation: Mapping[str, Any] | None = None,
        pc_gateway: Mapping[str, Any] | None = None,
        timeout_seconds: float | None = None,
        conversation_options: ConversationTurnOptions | None = None,
    ):
        # Async generators do not pass through start(): resolve the same
        # canonical identity before the inherited stream builds its request.
        resolved_subject_id = await self._resolve_engine_subject(user_id)
        if subject_id is not None and subject_id != resolved_subject_id:
            raise B62OrchestrationError(
                "canonical_subject_mismatch",
                "현재 인증 사용자와 AI 작업의 사용자 식별자가 일치하지 않습니다.",
                status_code=409,
            )
        self._ask_callback_owner(resolved_subject_id, pc_turn=pc_tools is not None)
        token = self._current_engine_subject.set(resolved_subject_id)
        iterator = super().start_stream(
            user_id=user_id,
            messages=messages,
            skill=skill,
            model_id=model_id,
            user_text=user_text,
            conversation_id=conversation_id,
            pc_tools=pc_tools,
            pc_action_context=pc_action_context,
            pc_delegation=pc_delegation,
            pc_gateway=pc_gateway,
            subject_id=resolved_subject_id,
            session_id=session_id,
            additional_system_context=additional_system_context,
            product_identity=product_identity,
            timeout_seconds=timeout_seconds,
            **({"byok_selection": byok_selection} if byok_selection is not None else {}),
            **({"conversation_options": conversation_options} if conversation_options is not None else {}),
        )
        try:
            async for record in iterator:
                yield record
        finally:
            try:
                await iterator.aclose()
            finally:
                self._current_engine_subject.reset(token)

    async def resume(
        self,
        *,
        user_id: str,
        continuation_ref: str,
        pause_id: str,
        outcome: str,
        user_credential_resolver: Any = None,
        pc_run: Any = None,
    ):
        current_subject = await self._resolve_engine_subject(user_id)
        # Read-only preflight. The base bridge still owns the actual decision/state
        # transition. A canonical mismatch therefore occurs before any mutation or
        # Engine resume call.
        snapshot = await self._store.load_active(
            user_id=user_id,
            continuation_ref=continuation_ref,
        )
        if snapshot.engine_request.get("subject_id") != current_subject:
            raise B62OrchestrationError(
                "canonical_subject_mismatch",
                "현재 인증 사용자와 이전 AI 작업의 사용자 식별자가 일치하지 않습니다.",
                status_code=409,
            )
        return await super().resume(
            user_id=user_id,
            continuation_ref=continuation_ref,
            pause_id=pause_id,
            outcome=outcome,
            **({"user_credential_resolver": user_credential_resolver}
               if user_credential_resolver is not None else {}),
            **({"pc_run": pc_run} if pc_run is not None else {}),
        )
