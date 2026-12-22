from __future__ import annotations

import logging
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from .b14_client import B14Client, ChatRuntimeError, _resolve_b62_policy
from .model_policy import (
    current_admin_model_id,
    current_request_tier_id,
    model_policy_is_request_executable,
)
from .swallowed_failure_log import log_swallowed_failure
from .usage_gate import UsageDecision

_LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class _DispatchState:
    started: bool = False


@dataclass(frozen=True, slots=True)
class _Reservation:
    store: Any
    buckets: tuple[tuple[str, str, str, str], ...]
    updated_at: str
    dispatch: _DispatchState = field(default_factory=_DispatchState)


_active_reservation: ContextVar[_Reservation | None] = ContextVar(
    "b62_active_pre_dispatch_quota_reservation",
    default=None,
)


def _clear_reservation() -> None:
    _active_reservation.set(None)


def _mark_active_reservation_dispatched() -> None:
    reservation = _active_reservation.get()
    if reservation is not None:
        # Core's bounded Service Binding transport runs post_json in a child
        # task. Its copied ContextVar shares this marker with the parent, while
        # setting the ContextVar to None alone would clear only the child.
        reservation.dispatch.started = True
    _clear_reservation()


async def _refund_active_reservation() -> bool:
    reservation = _active_reservation.get()
    _clear_reservation()
    if reservation is None or reservation.dispatch.started:
        return False

    refund_bucket = getattr(reservation.store, "_refund", None)
    if not callable(refund_bucket):
        return False

    refunded_all = True
    for subject_type, subject_key, bucket_type, bucket_start in reversed(reservation.buckets):
        try:
            await refund_bucket(
                subject_type=subject_type,
                subject_key=subject_key,
                bucket_type=bucket_type,
                bucket_start=bucket_start,
                updated_at=reservation.updated_at,
            )
        except Exception:
            refunded_all = False
    return refunded_all


async def _close_delegated_stream(stream: Any) -> None:
    """Close the stream this wrapper created, exactly once, inside its close.

    Delegating with a plain ``async for ... yield`` abandons the delegated async
    generator. The SSE route closes the outermost generator it was handed, which
    raises GeneratorExit at the wrapper's ``yield``; without explicit ownership
    the base stream below it stays suspended and its whole B14 chain (model
    stream, HTTP response, Service Binding reader) is only closed later by the
    event loop's asynchronous-generator finalizer, in a detached task (#4317).
    That finalizer-time close is where the Worker reports ``RuntimeError: async
    generator ignored GeneratorExit``, including on successful 200 responses.

    Each generator keeps exactly one owner, so this never closes a stream twice:
    the wrapper closes what it created and nothing else closes it.
    """
    closer = getattr(stream, "aclose", None)
    if not callable(closer):
        return
    try:
        await closer()
    except Exception as exc:
        # Cleanup only. A close failure must not replace the stream result or the
        # bounded error already handed to the caller with raw transport detail;
        # real streaming exceptions still propagate through the ``async for``.
        log_swallowed_failure(
            _LOG, event="dispatch_quota", stage="close_delegated_stream", exc=exc)


class DispatchAwareUsageCounterStore:
    """Keep one exact authorization receipt only until B14 dispatch becomes possible.

    The wrapped store remains the quota-policy authority. This adapter records the
    exact minute/day/global buckets from an allowed authorization so a later local,
    provable pre-dispatch failure can compensate only that request. Gate denials and
    normal store behavior are unchanged.
    """

    def __init__(self, store: Any):
        if store is None:
            raise ValueError("usage counter store is required")
        self.store = store

    async def consume(
        self,
        *,
        subject_type: str,
        subject_key: str,
        minute_bucket: str,
        day_bucket: str,
        burst_limit: int,
        daily_limit: int,
        global_daily_limit: int,
        updated_at: str,
        unlimited: bool = False,
    ) -> UsageDecision:
        _clear_reservation()
        decision = await self.store.consume(
            subject_type=subject_type,
            subject_key=subject_key,
            minute_bucket=minute_bucket,
            day_bucket=day_bucket,
            burst_limit=burst_limit,
            daily_limit=daily_limit,
            global_daily_limit=global_daily_limit,
            updated_at=updated_at,
            unlimited=unlimited,
        )
        if decision.allowed:
            _active_reservation.set(
                _Reservation(
                    store=self.store,
                    buckets=(
                        (subject_type, subject_key, "minute", minute_bucket),
                        (subject_type, subject_key, "day", day_bucket),
                        ("global", "global", "global_day", day_bucket),
                    ),
                    updated_at=updated_at,
                )
            )
        return decision

    async def consume_conversion(self, **kwargs):
        return await self.store.consume_conversion(**kwargs)

    async def _refund(self, **kwargs):
        refund = getattr(self.store, "_refund", None)
        if not callable(refund):
            raise AttributeError("the usage store cannot refund")
        await refund(**kwargs)


class DispatchAwareB14Client(B14Client):
    """Refund failures B62 can prove happened before B14 dispatch.

    Missing Service Bindings and, when the public live deadman switch is armed,
    a non-executable Padiem model policy are local deterministic pre-dispatch
    failures. No automatic route exists, so a request never carries a concrete
    B62 model assignment without an explicit registered model. Non-live
    B14 test/preflight paths remain available for infrastructure regression
    without representing a public product route.
    """

    async def _reject_non_executable_policy(self, messages: list[dict[str, str]]) -> None:
        if self.settings.runtime_mode == "mock" or not self.settings.live_enabled:
            return
        policy = _resolve_b62_policy(messages, require_executable=False)
        if model_policy_is_request_executable(policy.model_id):
            return
        # One verified administrator-only dispatch: the Chat route already
        # proved the global admin on this request before binding this tier, so
        # the pinned admin model is not a product-tier route the quota gate
        # should refund. Every other model keeps the rule unchanged.
        if (
            policy.model_id == current_admin_model_id()
            and current_request_tier_id() == "admin"
        ):
            return
        await _refund_active_reservation()
        raise ChatRuntimeError(
            503,
            "model_profile_unassigned",
            "현재 대화 모델을 준비 중입니다. 잠시 후 다시 이용해 주세요.",
        )

    async def _prepare_stream_dispatch(self) -> None:
        if (
            self.settings.runtime_mode != "mock"
            and self.require_service_binding
            and self.stream_transport is None
        ):
            await _refund_active_reservation()
        elif self.settings.runtime_mode != "mock":
            _clear_reservation()

    async def stream_text_preview(self, *args, **kwargs):
        await self._prepare_stream_dispatch()
        stream = super().stream_text_preview(*args, **kwargs)
        try:
            async for event in stream:
                yield event
        finally:
            await _close_delegated_stream(stream)

    async def stream_text_auto(self, messages, *args, **kwargs):
        await self._reject_non_executable_policy(messages)
        await self._prepare_stream_dispatch()
        stream = super().stream_text_auto(messages, *args, **kwargs)
        try:
            async for event in stream:
                yield event
        finally:
            await _close_delegated_stream(stream)

    async def _prepare_registered_quote_dispatch(self) -> None:
        _mark_active_reservation_dispatched()

    async def complete_registered_quote_model(
        self,
        messages,
        *,
        model,
        additional_system_context=None,
        model_parameters=None,
        product_tier=None,
    ):
        """Bypass B62 tier HOLD only; keep B66 runtime/admission boundaries.

        This override is the last hop before the actual B14 POST, so it must
        forward every field the base path accepts. Dropping ``model_parameters``
        here would reject the customer's explicit reasoning level in production,
        where this dispatch-aware client is the installed one, even though the
        base client and the shared Core carry it correctly (#3977).
        """
        try:
            return await super().complete_registered_quote_model(
                messages,
                model=model,
                additional_system_context=additional_system_context,
                model_parameters=model_parameters,
                product_tier=product_tier,
            )
        except (ChatRuntimeError, ValueError):
            # Dispatch clears the receipt first. Only local failures still have
            # an active reservation; an upstream failure must stay consumed.
            await _refund_active_reservation()
            raise

    async def complete(self, messages, *args, **kwargs):
        await self._reject_non_executable_policy(messages)
        if (
            self.settings.runtime_mode != "mock"
            and self.require_service_binding
            and self.service_transport is None
        ):
            await _refund_active_reservation()
            return await super().complete(messages, *args, **kwargs)

        if self.settings.runtime_mode != "mock":
            _clear_reservation()
        return await super().complete(messages, *args, **kwargs)
