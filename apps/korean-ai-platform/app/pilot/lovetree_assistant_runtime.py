"""#9622 formal free-rank execution and content-free persistence for lovetree.

The registry remains the sole model-order and credential authority. Each rank
is attempted once on the streaming provider path with the scout's agreed time
bounds. Only rank numbers and operational outcomes are logged.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import time
from typing import Any

from .call_ledger_store import _maybe_await, ledger_binding
from .conversation_policy import supported_depth_wires
from .generic_task_shared import (
    WireDepth,
    _error_fields,
    extract_first_json_object,
    free_rank_stream_kwargs,
)
from .scout_draft_runtime import SCOUT_CLIENT_KEY_ENV
from .lovetree_assistant import (
    LOVETREE_ATTEMPT_SECONDS,
    LOVETREE_BUDGET_SECONDS,
    LOVETREE_DAILY_LIMIT_DEFAULT,
    LOVETREE_FIRST_BYTE_SECONDS,
    LovetreeModelUnavailable,
    RankedAssistantText,
    select_ask_tool_call,
)

logger = logging.getLogger("korean-ai-platform.pilot.lovetree-assistant")

# Request-local attempts snapshot for the routes layer's Server-Timing
# header. The client instance is shared across requests, so the mutable
# last_attempts attribute alone would race between concurrent calls.
_ATTEMPTS_VAR: contextvars.ContextVar[list[dict[str, Any]] | None] = (
    contextvars.ContextVar("lovetree_rank_attempts", default=None)
)
_PROGRESS_VAR: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "lovetree_progress_reporter", default=None
)


def current_rank_attempts() -> list[dict[str, Any]]:
    """Attempts snapshot of the rank walk in this async context, if any."""
    snapshot = _ATTEMPTS_VAR.get()
    if not isinstance(snapshot, list):
        return []
    return [dict(row) for row in snapshot if isinstance(row, dict)]


def set_progress_reporter(reporter: Any):
    """Install a request-local progress sink for the new ask stream."""
    return _PROGRESS_VAR.set(reporter)


def reset_progress_reporter(token: Any) -> None:
    _PROGRESS_VAR.reset(token)


def _emit_progress(payload: dict[str, Any]) -> None:
    reporter = _PROGRESS_VAR.get()
    if callable(reporter):
        try:
            reporter(dict(payload))
        except Exception:
            pass

LOVETREE_CLIENT_KEY_ENV = SCOUT_CLIENT_KEY_ENV
LOVETREE_DAILY_LIMIT_ENV = "PADIEM_LOVETREE_ASSISTANT_DAILY_LIMIT"
LOVETREE_MAX_OUTPUT_TOKENS = 1500  # tier-limit-keep: 3 bounded assistant JSON sized so the reply is not cut off even when a fieldless reply reasons by default, not a member grade
LOVETREE_JSON_MAX_OUTPUT_TOKENS = 8192  # tier-limit-keep: 3 bounded JSON-lane output sized for the largest tidy proposal set, not a member grade
# A payment-required (402) rank will keep failing until its balance or key is
# fixed by an operator, so later requests skip it for a while instead of
# paying one doomed round trip per request.
LOVETREE_PAYMENT_SKIP_SECONDS = 300.0  # tier-limit-keep: 3 payment-required rank cooldown before retry
# The ask contract promises 3-6 sentence texts; a completion carrying only
# the JSON envelope (about 7 tokens in operations) cannot hold one.
LOVETREE_MIN_ANSWER_CHARS = 10  # tier-limit-keep: 3 envelope-only answer floor
# Compact empty envelopes are 20 chars (tree_tidy) and 31 chars (tree_review);
# the smallest answer carrying one real proposal is longer than this bound.
LOVETREE_JSON_EMPTY_ENVELOPE_CHARS = 40  # tier-limit-keep: 3 empty JSON envelope length bound
# #9935: the one-shot JSON lanes whose first content kept missing the
# bound ask the model to reason shallowly. ask/capture and import_sort
# keep today's empty depth; a rank whose model declares no reasoning
# support (or whose wire takes no effort) is called exactly as today.
LOVETREE_JSON_REASONING_MODES = frozenset({"find", "tree_review", "tree_tidy", "intro"})
LOVETREE_JSON_REASONING_EFFORT = "low"


LOVETREE_WEB_PROVIDER_ENV = "PADIEM_LOVETREE_WEB_PROVIDER"
LOVETREE_WEB_TIMEOUT_ENV = "PADIEM_LOVETREE_WEB_TIMEOUT_SECONDS"
LOVETREE_DAUM_KEY_ENV = "PADIEM_LOVETREE_DAUM_REST_API_KEY"
# Key env names shared with the Chat worker configuration (values stay per-worker).
LOVETREE_FIRECRAWL_KEY_ENV = "FIRECRAWL_API_KEY"
LOVETREE_TINYFISH_KEY_ENV = "TINYFISH_API_KEY"


def lovetree_web_search():
    """Build the find lane's web search callable from B14 environment values.

    Returns None when the provider is off or its configuration is incomplete,
    so the find lane fails closed as find_unavailable without provider spend.
    """
    provider_name = os.environ.get(LOVETREE_WEB_PROVIDER_ENV, "").strip().lower()
    if not provider_name or provider_name == "off":
        return None
    try:
        raw_timeout = os.environ.get(LOVETREE_WEB_TIMEOUT_ENV, "30")
        timeout = float(raw_timeout)
    except (TypeError, ValueError):
        return None
    try:
        from padiem_ai_core.tier_limits import limits_for_admin
        from padiem_ai_core.web_runtime import (
            WebRuntimeConfig,
            create_web_provider,
            web_search_tier_context,
        )
    except Exception as exc:
        # A staged B14 copy predating web_runtime must only disable the find
        # lane. _service builds this callable for every mode, so letting the
        # import escape would fail capture/tidy/intro/ask too. Log the error
        # type only; never the provider configuration values.
        logger.warning(
            "lovetree_web_search_unavailable reason=web_runtime_import_failed "
            "error_type=%s",
            type(exc).__name__,
        )
        return None

    try:
        config = WebRuntimeConfig(
            provider=provider_name,
            firecrawl_api_key=os.environ.get(LOVETREE_FIRECRAWL_KEY_ENV) or None,
            daum_rest_api_key=os.environ.get(LOVETREE_DAUM_KEY_ENV) or None,
            tinyfish_api_key=os.environ.get(LOVETREE_TINYFISH_KEY_ENV) or None,
            web_timeout_seconds=timeout,
        )
        provider = create_web_provider(config)
    except (TypeError, ValueError):
        logger.warning(
            "lovetree_web_search_unavailable reason=web_provider_config_invalid"
        )
        return None
    if type(provider).__name__ == "OffWebProvider":
        return None

    # The find lane asks for more hits per query than the member web-search
    # bound allows, and core providers reject over-bound limits with
    # ValueError before any request. Run under the member row (the context
    # default this lane has always inherited) and clamp to its bound so the
    # search actually runs; the bound itself is not raised.
    limits_row = limits_for_admin(False)
    maximum = limits_row.web_search_results

    async def search(query: str, limit: int):
        capped = min(limit, maximum) if maximum is not None else limit
        with web_search_tier_context(limits_row):
            video_search = getattr(provider, "search_video", None)
            search_method = video_search if callable(video_search) else provider.search
            return await search_method(query, limit=capped)

    return search


def daily_limit_setting() -> int:
    raw = os.environ.get(LOVETREE_DAILY_LIMIT_ENV)
    if raw is None or not str(raw).strip():
        return LOVETREE_DAILY_LIMIT_DEFAULT
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return LOVETREE_DAILY_LIMIT_DEFAULT
    return value if value > 0 else LOVETREE_DAILY_LIMIT_DEFAULT


class D1LovetreeStore:
    """Request-scoped D1 access; injected bindings are used by local tests only.

    The production binding is resolved for each operation so one Worker request
    can never leak its D1 handle into another. Committed migrations, not request
    handlers, own both table definitions.
    """

    def __init__(self, binding: Any | None = None):
        self._injected_binding = binding

    def _binding(self) -> Any:
        binding = self._injected_binding or ledger_binding()
        if binding is None or not callable(getattr(binding, "prepare", None)):
            raise RuntimeError("lovetree shared usage storage is unavailable")
        return binding

    async def reserve(self, *, user_hash: str, day: str, limit: int) -> bool:
        statement = self._binding().prepare(
            "INSERT INTO lovetree_assistant_usage (user_hash,day,calls) VALUES(?,?,1) "
            "ON CONFLICT(user_hash,day) DO UPDATE SET calls=lovetree_assistant_usage.calls+1 "
            "WHERE lovetree_assistant_usage.calls < ? RETURNING calls"
        ).bind(user_hash, day, limit)
        row = await _maybe_await(statement.first())
        # One conditional UPSERT is the quota authority across isolates and
        # local processes; no SELECT/check-then-act window exists.
        return row is not None

    async def record(self, *, status: str, elapsed_ms: int, rank: int | None,
                     char_count: int, feature: str):
        statement = self._binding().prepare(
            "INSERT INTO lovetree_assistant_calls "
            "(app_id,task,feature,elapsed_ms,rank,status,char_count) "
            "VALUES('lovetree','lovetree_assistant',?,?,?,?,?)"
        ).bind(feature, elapsed_ms, rank, status, char_count)
        await _maybe_await(statement.run())


def _assistant_shape_ok(parsed: Any) -> bool:
    return (
        isinstance(parsed, dict)
        and isinstance(parsed.get("text"), str)
        and bool(parsed.get("text", "").strip())
        and isinstance(parsed.get("proposals"), dict)
    )


def _question_length(user: str) -> int | None:
    """Length of the ask question inside the rendered user payload, if any."""
    try:
        payload = json.loads(user)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    question = payload.get("question")
    if not isinstance(question, str):
        return None
    return len(question.strip())


def _answer_too_short(parsed: Any, user: str) -> bool:
    """Envelope-only answers fail over, unless the question itself is tiny.

    A one-word question may legitimately receive a one-word answer, so the
    floor only applies when the question carries real length.
    """
    if not isinstance(parsed, dict):
        return False
    text = parsed.get("text")
    if not isinstance(text, str) or len(text.strip()) >= LOVETREE_MIN_ANSWER_CHARS:
        return False
    question_length = _question_length(user)
    return question_length is not None and question_length >= LOVETREE_MIN_ANSWER_CHARS


def _json_lane_shape_ok(parsed: Any, user: str) -> bool:
    """Rank-level acceptance for the JSON lanes, keyed by the rendered mode."""
    if not isinstance(parsed, dict):
        return False
    try:
        payload = json.loads(user)
    except (json.JSONDecodeError, TypeError):
        return False
    mode = payload.get("mode") if isinstance(payload, dict) else None
    if mode == "tree_tidy":
        return isinstance(parsed.get("tag_proposals"), list)
    if mode == "tree_review":
        return (isinstance(parsed.get("findings"), list)
                and isinstance(parsed.get("proposals"), list))
    if mode == "intro":
        return isinstance(parsed.get("blurb_proposals"), list)
    if mode == "import_sort":
        return isinstance(parsed.get("trees"), list)
    if mode == "find":
        # The two find steps answer with queries or with results.
        return isinstance(parsed.get("queries"), list) or isinstance(parsed.get("results"), list)
    return False


def _json_empty_envelope(parsed: Any, user: str, candidate: str) -> bool:
    """True when a JSON lane returned only its empty envelope for real work.

    The tidy/review analogue of the ask lane's envelope-only short answer:
    the candidate is nothing but the empty proposal envelope while the
    rendered request still carries moments to propose on. The next rank
    may do better; the walk keeps this candidate as its fallback.
    """
    if not isinstance(parsed, dict):
        return False
    if len(candidate.strip()) > LOVETREE_JSON_EMPTY_ENVELOPE_CHARS:
        return False
    try:
        payload = json.loads(user)
    except (json.JSONDecodeError, TypeError):
        return False
    if not isinstance(payload, dict):
        return False
    mode = payload.get("mode")
    if mode == "tree_tidy":
        proposals = parsed.get("tag_proposals")
        body = payload.get("tidy")
    elif mode == "tree_review":
        proposals = parsed.get("proposals")
        body = payload.get("review")
    else:
        return False
    moments = body.get("moments") if isinstance(body, dict) else None
    return (isinstance(proposals, list) and not proposals
            and isinstance(moments, list) and bool(moments))


def _request_telemetry(system: str, user: str) -> dict[str, Any]:
    """Keep only sizes and known list counts; do not retain message contents."""
    result: dict[str, Any] = {
        "request_chars": len(system) + len(user),
        "request_bytes": len(system.encode("utf-8")) + len(user.encode("utf-8")),
    }
    try:
        payload = json.loads(user)
    except (TypeError, ValueError):
        return result
    if isinstance(payload, dict) and payload.get("mode") in ("tree_tidy", "tree_review"):
        mode = payload["mode"]
        context = payload.get("tidy" if mode == "tree_tidy" else "review")
        if isinstance(context, dict):
            for source, target in (("moments", "items"), ("branches", "branches")):
                if isinstance(context.get(source), list):
                    result[target] = len(context[source])
    return result


def _attempt_suffix(telemetry: dict[str, Any], kind: str, first: bool,
                    reasoning_effort: str = "none",
                    reasoning_effort_stage: str = "not_requested") -> str:
    suffix = (f"timeout_kind={kind} first_content={'yes' if first else 'no'} "
              f"request_chars={telemetry['request_chars']} request_bytes={telemetry['request_bytes']}")
    for key in ("items", "branches"):
        if key in telemetry:
            suffix += f" {key}={telemetry[key]}"
    return suffix + f" reasoning_effort={reasoning_effort} reasoning_effort_stage={reasoning_effort_stage}"


async def _observed_rank_next(iterator: Any, model_id: str, active: dict[str, Any]) -> Any:
    # wait_for runs each read in a child task; copy its wire observation back
    # before that task's context disappears, including on errors or timeout.
    from .reasoning_policy import REASONING_LEVELS, _SENT

    prior = _SENT.get()
    previous_effort = active.get("reasoning_effort")
    previous_stage = active.get("reasoning_effort_stage")
    if previous_stage == "prepared":
        # A newer observation may occur before this read returns to the parent.
        active.update(reasoning_effort="unknown", reasoning_effort_stage="unobserved")
    try:
        return await iterator.__anext__()
    finally:
        observed = _SENT.get()
        if active and observed is prior and previous_stage == "prepared":
            active.update(reasoning_effort=previous_effort, reasoning_effort_stage=previous_stage)
        # Replacing the snapshot for another key does not prove this key changed.
        elif (active and observed is not prior and model_id in observed
              and (model_id not in prior or prior[model_id] != observed[model_id])):
            value = observed[model_id]
            active["reasoning_effort"] = value if value in REASONING_LEVELS else (
                "none" if value is None else "unknown")
            active["reasoning_effort_stage"] = "prepared"


def _log_budget_attempt(active: dict[str, Any], telemetry: dict[str, Any]) -> None:
    if not active:
        return
    elapsed = int((time.perf_counter() - active["started"]) * 1000)
    logger.warning(
        "lovetree_assistant_attempt rank=%d outcome=timeout first_token_ms=None elapsed_ms=%d "
        "error_type=none error_code=none http_status=none finish_reason=none "
        "completion_tokens=none mode=%s %s", active["rank"], elapsed, active["mode"],
        _attempt_suffix(telemetry, "budget", active["first_content"],
                        active.get("reasoning_effort") or "none",
                        active.get("reasoning_effort_stage") or "unobserved"),
    )
    active.clear()


class FormalFreeLovetreeClient:
    """Walk the registry free roster once, in order, without model identities."""

    def __init__(self, *, caller=None, transport=None,
                 first_byte_seconds: float | None = None,
                 attempt_seconds: float | None = None,
                 budget_seconds: float | None = None,
                 lane: str = "capture",
                 max_output_tokens: int = LOVETREE_MAX_OUTPUT_TOKENS,
                 payment_skip_seconds: float | None = None):
        self.caller = caller
        self.transport = transport
        self.lane = lane
        self.max_output_tokens = max_output_tokens
        self.last_rank: int | None = None
        self.last_attempts: list[dict[str, Any]] = []
        self.payment_skip_seconds = (
            payment_skip_seconds
            if payment_skip_seconds is not None else LOVETREE_PAYMENT_SKIP_SECONDS
        )
        # Per-isolate memory only: rank identities never leave the process.
        self._payment_skip_until: dict[str, float] = {}
        self.first_byte_seconds = (
            first_byte_seconds if first_byte_seconds is not None else LOVETREE_FIRST_BYTE_SECONDS
        )
        self.attempt_seconds = attempt_seconds if attempt_seconds is not None else LOVETREE_ATTEMPT_SECONDS
        self.budget_seconds = budget_seconds if budget_seconds is not None else LOVETREE_BUDGET_SECONDS

    async def complete(self, *, system: str, user: str, tools: Any = None,
                       tool_schemas: Any = None) -> str:
        attempts: list[dict[str, Any]] = []
        telemetry: dict[str, Any] = {}
        active: dict[str, Any] = {}
        self.last_rank = None
        self.last_attempts = []
        deadline = time.perf_counter() + self.budget_seconds
        work = asyncio.create_task(self._complete_within(
            system, user, deadline, attempts, telemetry, active, tools, tool_schemas))
        try:
            # Unlike wait_for, asyncio.wait returns at the hard boundary even if
            # third-party preparation/cleanup mishandles cancellation. cleanup
            # itself is also bounded below, so normal completion is prompt.
            done, _ = await asyncio.wait({work}, timeout=self.budget_seconds)
            if work not in done:
                if (active.get("allow_partial") and active.get("first_content")
                        and active.get("partial_text")):
                    partial_raw = active.get("partial_text") or ""
                    partial_rank = active.get("rank") or 1
                    partial_tools = active.get("tools_supported")
                    _log_budget_attempt(active, telemetry)
                    work.cancel()
                    work.add_done_callback(_consume_task_outcome)
                    self.last_rank = partial_rank
                    return RankedAssistantText(
                        partial_raw, rank=partial_rank, attempts=attempts,
                        tools_supported=partial_tools, partial=True,
                        end_reason="timeout", timeout_kind="budget")
                _log_budget_attempt(active, telemetry)
                work.cancel()
                work.add_done_callback(_consume_task_outcome)
                raise LovetreeModelUnavailable()
            return work.result()
        finally:
            # Only whole request-local snapshots leave this method. Concurrent
            # calls never append into one another's attempt list.
            self.last_attempts = [dict(row) for row in attempts]
            _ATTEMPTS_VAR.set(self.last_attempts)

    async def _complete_within(self, system: str, user: str, walk_deadline: float,
                               attempts: list[dict[str, Any]], telemetry: dict[str, Any],
                               active: dict[str, Any], tools: Any = None,
                               tool_schemas: Any = None) -> str:
        schema_tools = [
            {"name": name, "parameters": parameters}
            for name, parameters in tool_schemas.items()
        ] if isinstance(tool_schemas, dict) else []
        telemetry.update(_request_telemetry(system, user))
        payload_mode = None
        parsed_user: Any = None
        try:
            parsed_user = json.loads(user)
            if isinstance(parsed_user, dict):
                payload_mode = parsed_user.get("mode")
        except (json.JSONDecodeError, TypeError, AttributeError):
            parsed_user = None
        # New ask requests (screen_context present) stream progress and end a
        # rank partial instead of falling back after the first content.
        allow_partial = (
            self.lane != "json"
            and payload_mode == "ask"
            and isinstance(parsed_user, dict)
            and "screen_context" in parsed_user
        )
        if self.caller is not None:
            call = self.caller
        else:
            from .platform import stream_platform_chat_completions
            call = stream_platform_chat_completions
        from .router_core import resolve_manual_route
        from .tier_fallback import effective_tier_default

        primary = None
        primary_id = effective_tier_default()
        if primary_id:
            from .platform_secrets import ensure_route_secrets
            await ensure_route_secrets(primary_id, product_tier="free")
            primary = resolve_manual_route(primary_id, product_tier="free")
        candidates: list[dict[str, str]] = []
        if primary is not None:
            candidates.append({
                "model_id": primary.selected_model,
                "upstream_model": primary.selected_upstream_model,
                "provider": primary.selected_provider,
                "platform_provider_id": primary.platform_provider_id,
            })
            candidates.extend(primary.eligible_fallback)
        if not candidates:
            raise LovetreeModelUnavailable()
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        # Log label only: the caller mode whitelisted from the rendered
        # payload, never any payload content.
        mode_label = self.lane
        if payload_mode in {
            "capture", "tree_tidy", "tree_review", "intro", "import_sort", "ask", "find",
        }:
            mode_label = payload_mode
        # First empty-envelope candidate, kept so a walk where every rank
        # answers empty still returns that answer instead of unavailable.
        empty_fallback: tuple[int, str] | None = None
        fallback_reason: str | None = None
        for rank, current in enumerate(candidates, start=1):
            if time.perf_counter() >= walk_deadline:
                break
            model_key = str(current.get("model_id") or "")
            skip_until = self._payment_skip_until.get(model_key)
            if skip_until is not None:
                if time.perf_counter() < skip_until:
                    skipped_elapsed = 0
                    attempts.append({
                        "rank": rank,
                        "outcome": "skipped_payment",
                        "first_token_ms": None,
                        "elapsed_ms": skipped_elapsed,
                    })
                    logger.warning(
                        "lovetree_assistant_attempt rank=%d outcome=skipped_payment "
                        "first_token_ms=none elapsed_ms=0 error_type=none "
                        "error_code=none http_status=402 finish_reason=none "
                        "completion_tokens=none mode=%s %s",
                        rank, mode_label, _attempt_suffix(telemetry, "none", False),
                    )
                    continue
                del self._payment_skip_until[model_key]
            if allow_partial and fallback_reason is not None:
                _emit_progress({"stage": "rank_fallback", "reason": fallback_reason})
                fallback_reason = None
            if allow_partial:
                _emit_progress({"stage": "model_started", "rank": rank})
            attempt_started = time.perf_counter()
            rank_provider = current.get("platform_provider_id") or (
                primary.platform_provider_id if primary is not None else ""
            )
            depth = self._json_reasoning_depth(
                mode_label, model_key, rank_provider,
            )
            rank_tools, tools_supported = self._rank_tool_send(
                tools, model_key, rank_provider)
            reasoning_label = depth.effort or "none"
            active.update(rank=rank, mode=mode_label, started=attempt_started,
                          first_content=False, partial_text="",
                          allow_partial=allow_partial, tools_supported=tools_supported,
                          reasoning_effort=("unknown" if self.caller is None and depth.effort
                                            else reasoning_label),
                          reasoning_effort_stage=("unobserved" if self.caller is None and depth.effort
                                                  else "selected" if depth.effort else "not_requested"))
            timeout_kind = "none"
            first_token: int | None = None
            outcome = "error"
            text = ""
            partial_raw: str | None = None
            partial_end_reason: str | None = None
            partial_timeout_kind: str | None = None
            finish_reason: Any = None
            completion_tokens: Any = None
            error_type: str | None = None
            error_code: str | None = None
            http_status: int | None = None
            try:
                text, first_token, meta = await self._stream_rank(
                    call, current, primary, messages, attempt_started, walk_deadline, active,
                    conversation_depth=depth, tools=rank_tools,
                    allow_partial=allow_partial,
                )
                finish_reason = meta.get("finish_reason")
                completion_tokens = meta.get("completion_tokens")
                candidate = extract_first_json_object(text)
                if candidate is None:
                    if (
                        not text.strip()
                        and tools_supported is True
                        and select_ask_tool_call(
                            meta.get("tool_calls"), schema_tools) is not None
                    ):
                        # A schema-valid proposal with no body text is still
                        # an answer; the walk stops at this rank.
                        outcome = "success"
                    else:
                        outcome = "bad_json" if text.strip() else "empty"
                else:
                    try:
                        parsed = json.loads(candidate)
                    except (json.JSONDecodeError, TypeError):
                        outcome = "bad_json"
                    else:
                        if self.lane == "json":
                            shape_ok = _json_lane_shape_ok(parsed, user)
                        else:
                            shape_ok = _assistant_shape_ok(parsed)
                        if shape_ok:
                            if (
                                self.lane != "json"
                                and finish_reason == "stop"
                                and _answer_too_short(parsed, user)
                            ):
                                # A finished-but-trivial reply is an envelope,
                                # not an answer; the next rank may do better.
                                outcome = "too_short"
                            elif (
                                self.lane == "json"
                                and _json_empty_envelope(parsed, user, candidate)
                            ):
                                # Envelope-only JSON answer for a request that
                                # carries moments; try the next rank first.
                                outcome = "too_short"
                                if empty_fallback is None:
                                    empty_fallback = (rank, candidate)
                            else:
                                outcome = "success"
                                text = candidate
                        else:
                            outcome = "bad_json"
            except _RankTimeout as exc:
                outcome = "timeout"
                timeout_kind = exc.kind
                error_type = type(exc).__name__
            except _NoDoneMarker as exc:
                outcome = "empty"
                error_type = type(exc).__name__
            except _PartialRankError as exc:
                outcome = "partial"
                timeout_kind = exc.timeout_kind or "none"
                error_type = type(exc).__name__
                partial_raw = exc.text
                partial_end_reason = exc.end_reason
                partial_timeout_kind = exc.timeout_kind
            except Exception as exc:
                outcome = "error"
                error_type, error_code, _reason, http_status = _error_fields(exc)
            elapsed_value = int((time.perf_counter() - attempt_started) * 1000)
            attempt: dict[str, Any] = {
                "rank": rank,
                "outcome": outcome,
                "first_token_ms": first_token,
                "elapsed_ms": elapsed_value,
            }
            if error_type is not None:
                attempt["error_type"] = error_type
            if error_code is not None:
                attempt["error_code"] = error_code
            if http_status is not None:
                attempt["http_status"] = http_status
            if isinstance(finish_reason, str) and finish_reason:
                attempt["finish_reason"] = finish_reason
            if isinstance(completion_tokens, int) and not isinstance(completion_tokens, bool):
                attempt["completion_tokens"] = completion_tokens
            if depth.effort is not None:
                attempt["reasoning_effort"] = depth.effort
            attempts.append(attempt)
            if http_status == 402:
                self._payment_skip_until[model_key] = (
                    time.perf_counter() + self.payment_skip_seconds
                )
            logger.warning(
                "lovetree_assistant_attempt rank=%d outcome=%s first_token_ms=%s elapsed_ms=%d "
                "error_type=%s error_code=%s http_status=%s finish_reason=%s completion_tokens=%s "
                "mode=%s %s",
                rank, outcome, first_token, elapsed_value,
                error_type or "none", error_code or "none",
                http_status if http_status is not None else "none",
                finish_reason if isinstance(finish_reason, str) and finish_reason else "none",
                completion_tokens
                if isinstance(completion_tokens, int) and not isinstance(completion_tokens, bool)
                else "none",
                mode_label, _attempt_suffix(
                    telemetry, timeout_kind, active["first_content"], active["reasoning_effort"],
                    active["reasoning_effort_stage"],
                ),
            )
            active.clear()
            if outcome == "partial":
                self.last_rank = rank
                return RankedAssistantText(
                    partial_raw or "", rank=rank, attempts=attempts,
                    tools_supported=tools_supported, partial=True,
                    end_reason=partial_end_reason,
                    timeout_kind=partial_timeout_kind)
            if outcome == "success":
                self.last_rank = rank
                return RankedAssistantText(
                    text, rank=rank, attempts=attempts,
                    tool_calls=meta.get("tool_calls") or [],
                    tools_supported=tools_supported)
            if allow_partial:
                fallback_reason = "timeout" if outcome == "timeout" else "error"
        if empty_fallback is not None:
            # Every rank answered with the empty envelope; return that
            # answer as before instead of collapsing to unavailable.
            fallback_rank, fallback_text = empty_fallback
            self.last_rank = fallback_rank
            return RankedAssistantText(
                fallback_text, rank=fallback_rank, attempts=attempts)
        raise LovetreeModelUnavailable()

    @staticmethod
    def _rank_tool_send(tools: Any, model_id: str,
                        platform_provider_id: str) -> tuple[Any, bool | None]:
        """Declared tools go only to a rank whose wire can serve them.

        Returns ``(tools_to_send, supported)``: an unsupported rank is
        called exactly as today, without tools, and reports False; no
        declaration at all reports None so callers stay unchanged.
        """
        if not tools:
            return None, None
        from .errors import PilotError
        from .tool_channel import require_stream_tool_wire

        try:
            require_stream_tool_wire(model_id, platform_provider_id)
        except PilotError:
            return None, False
        return list(tools), True

    def _json_reasoning_depth(self, mode_label: str, model_id: str,
                              platform_provider_id: str) -> WireDepth:
        """#9935: shallow effort for the JSON lanes, only where it is supported.

        Every other lane, mode, unsupported model, and non-effort wire
        keeps the empty depth that suppresses the registry default and
        sends nothing, exactly as today.
        """
        if self.lane != "json" or mode_label not in LOVETREE_JSON_REASONING_MODES:
            return WireDepth()
        if "effort" not in supported_depth_wires(platform_provider_id, None):
            return WireDepth()
        from .reasoning_policy import reasoning_effort_for_model

        if reasoning_effort_for_model(model_id) is None:
            return WireDepth()
        return WireDepth(effort=LOVETREE_JSON_REASONING_EFFORT)

    async def _stream_rank(self, call, current, primary, messages,
                           attempt_started: float, walk_deadline: float, active: dict[str, Any],
                           conversation_depth: WireDepth | None = None,
                           tools: Any = None,
                           allow_partial: bool = False):
        """Collect one rank's streamed text with a first-token bound.

        Returns ``(text, first_token_ms, meta)`` where meta carries the
        last finish_reason and completion_tokens seen (shape evidence
        only) and any tool calls the rank emitted (name and arguments
        text only; execution stays with the caller). Raises
        ``_RankTimeout`` when no content arrives inside the bound,
        ``_NoDoneMarker`` when the stream ends without a done event, and
        lets provider errors propagate as ``error`` at the caller. The
        stream is closed on every exit path.

        For the new ask stream (``allow_partial``), an interruption after
        the first content chunk raises ``_PartialRankError`` so the caller
        ends with a partial answer instead of trying another rank.
        """
        provider_id = current.get("platform_provider_id") or primary.platform_provider_id
        stream = call(**free_rank_stream_kwargs(
            model_id=current["model_id"],
            upstream_model=current["upstream_model"],
            provider=current["provider"],
            platform_provider_id=provider_id,
            messages=messages,
            max_tokens=self.max_output_tokens,
            transport=self.transport,
            conversation_depth=conversation_depth,
            tools=tools,
        ))
        parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        first_token_at: int | None = None
        saw_done = False
        finish_reason: Any = None
        completion_tokens: Any = None
        iterator = stream.__aiter__()
        attempt_deadline = attempt_started + self.attempt_seconds
        try:
            while True:
                now = time.perf_counter()
                deadline = min(attempt_deadline, walk_deadline)
                if first_token_at is None:
                    deadline = min(deadline, attempt_started + self.first_byte_seconds)
                timeout_kind = ("budget" if deadline == walk_deadline else
                                "attempt_total" if deadline == attempt_deadline else "first_content")
                wait = deadline - now
                if wait <= 0:
                    if allow_partial and first_token_at is not None:
                        raise _PartialRankError(
                            "".join(parts), end_reason="timeout",
                            timeout_kind=timeout_kind)
                    raise _RankTimeout(timeout_kind)
                try:
                    event = await asyncio.wait_for(
                        _observed_rank_next(iterator, current["model_id"], active), timeout=wait)
                except StopAsyncIteration:
                    break
                except (asyncio.TimeoutError, TimeoutError):
                    if allow_partial and first_token_at is not None:
                        raise _PartialRankError(
                            "".join(parts), end_reason="timeout",
                            timeout_kind=timeout_kind) from None
                    raise _RankTimeout(timeout_kind) from None
                except Exception as exc:
                    if allow_partial and first_token_at is not None:
                        raise _PartialRankError(
                            "".join(parts), end_reason="error") from exc
                    raise
                event_finish = getattr(event, "finish_reason", None)
                if isinstance(event_finish, str) and event_finish:
                    finish_reason = event_finish
                usage = getattr(event, "usage", None)
                event_tokens = getattr(usage, "completion_tokens", None) if usage is not None else None
                if isinstance(event_tokens, int) and not isinstance(event_tokens, bool):
                    completion_tokens = event_tokens
                delta = getattr(event, "delta_content", None)
                if isinstance(delta, str) and delta:
                    if first_token_at is None:
                        first_token_at = int((time.perf_counter() - attempt_started) * 1000)
                        active["first_content"] = True
                    parts.append(delta)
                    active["partial_text"] = active.get("partial_text", "") + delta
                emitted_call = getattr(event, "tool_call", None)
                if emitted_call is not None:
                    tool_calls.append({
                        "name": emitted_call.name,
                        "arguments": emitted_call.arguments,
                    })
                    if first_token_at is None:
                        first_token_at = int((time.perf_counter() - attempt_started) * 1000)
                        active["first_content"] = True
                if getattr(event, "done", False):
                    saw_done = True
                    break
        finally:
            closer = getattr(stream, "aclose", None)
            if closer is not None:
                close_task = asyncio.ensure_future(closer())
                close_left = max(0.0, walk_deadline - time.perf_counter())
                done, _ = await asyncio.wait({close_task}, timeout=close_left)
                if close_task not in done:
                    close_task.cancel()
                    close_task.add_done_callback(_consume_task_outcome)
                else:
                    try:
                        close_task.result()
                    except Exception:
                        pass
        if first_token_at is None:
            # A done marker with no content is an empty provider answer.
            if saw_done:
                raise _NoDoneMarker()
            raise _RankTimeout("none")
        if not saw_done:
            if allow_partial:
                raise _PartialRankError(
                    "".join(parts),
                    end_reason="length" if finish_reason == "length" else "error")
            raise _NoDoneMarker()
        if finish_reason == "length" and allow_partial:
            raise _PartialRankError("".join(parts), end_reason="length")
        return "".join(parts).strip(), first_token_at, {
            "finish_reason": finish_reason,
            "completion_tokens": completion_tokens,
            "tool_calls": tool_calls,
        }


def _consume_task_outcome(task: asyncio.Task) -> None:
    """Mark a cancelled preparation/cleanup task as observed without waiting."""
    if not task.cancelled():
        task.exception()


class _RankTimeout(RuntimeError):
    def __init__(self, kind: str):
        self.kind = kind


class _NoDoneMarker(RuntimeError):
    pass


class _PartialRankError(RuntimeError):
    def __init__(self, text: str, *, end_reason: str,
                 timeout_kind: str | None = None):
        self.text = text
        self.end_reason = end_reason
        self.timeout_kind = timeout_kind
