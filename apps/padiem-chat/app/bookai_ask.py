"""#6821 BookAI AI ask: PADIEM account grade -> Chat daily limit -> B14 tier route.

BookAI Pages Worker signs ``POST /api/bookai/ask`` with the same
BOOKAI_COM2_SYNC_SECRET canonicalization as BookAI records and persona-key
login. The path is part of the signature, so a records signature cannot be
replayed here.

The Worker keeps the bounded reading packet, spoiler rules and answer checks.
This route owns only identity, grade, the daily counter and dispatch:
  * normal login: BookAI account subject -> Chat account (missing Chat account
    is Free); administrator authority is the administrator lane;
  * AI-customer key session: key_id -> Chat account, live key checked on every
    request; unlimited through Chat's existing usage_exemption authority;
  * guest: Chat UsageGate's existing anonymous path (quota_salt hashed IP).
The request body never carries a grade, tier or model. Chat resolves the grade
from server state, consumes Chat's existing UsageGate buckets (minute/day/
global_day, same as a Chat turn; exempt tiers still record usage) and
dispatches through the same model_policy / B14 registry product_tier path.

No provider or model name is returned to the caller or written to a log here.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from padiem_ai_engine_client import (
    ENGINE_EXECUTE_PATH,
    ENGINE_STREAM_PATH,
    EngineRunStream,
    PadiemAiEngineClient,
    PadiemAiEngineClientError,
)

from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .central_model_route_runtime import CentralRouteUnavailable, chat_request_tier_context
from .com2_hmac import signature_matches, signature_time_error
from .feature_usage import BOOKAI_ASK, record_for_request
from .local_engine_transport import LocalEngineHttpTransport, LocalEngineTransportError
from .local_p01_engine import local_p01_engine_config_from_env
from .member_grade_access import MemberGradeUnavailable, verified_member_grade
from .model_policy import ModelPolicyError, resolve_tier_policy
from .persona_key_store import KEY_ID_RE, PersonaKeyStore, account_is_admin
from .platform_model_authority import is_model_admin
from .swallowed_failure_log import log_swallowed_failure

import logging

_LOG = logging.getLogger(__name__)

PATH = "/api/bookai/ask"
GUEST_SUBJECT = "sub_bookai_ask_guest"
MAX_BODY_BYTES = 128 * 1024  # tier-limit-keep: 3 bounded BookAI ask envelope
MAX_IP_CHARS = 64  # tier-limit-keep: 3 IPv6 text bound
MAX_ASK_TOKENS = 8192  # tier-limit-keep: 3 BookAI answer budget cap (old worker also 4096)
MAX_MESSAGES = 8  # tier-limit-keep: 3 one bounded BookAI question envelope
MAX_AGENT_TEXT_CHARS = 40000  # tier-limit-keep: 3 system/agent text receiving bound
MAX_TRACE_CHARS = 128  # tier-limit-keep: 3 trace identifier receiving bound
TIER_LABELS = {
    "free": "Padiem Free",
    "plus": "Padiem Plus",
    "pro": "Padiem Pro",
    "max": "Padiem Max",
    "admin": "관리자",
}
SUBJECT_RE = re.compile(r"sub_[A-Za-z0-9_-]{1,128}\Z")
_NO_STORE = {"cache-control": "private, no-store, max-age=0", "pragma": "no-cache",
             "x-content-type-options": "nosniff"}
_TOP_ALLOWED = frozenset({"request", "persona_key_id", "client_ip"})
_REQUEST_ALLOWED = frozenset({
    "app_id", "agent", "messages", "trace_id", "context_permission_required", "context_permission",
})
_AGENT_ALLOWED = frozenset({
    "id", "title", "description", "system_instruction", "task_type", "optimize_for",
    "max_tokens", "required_capabilities",
})
_AGENT_REQUIRED = frozenset({
    "id", "title", "description", "system_instruction", "task_type", "optimize_for", "max_tokens",
})


def _reply(payload: Mapping[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(dict(payload), status_code=status, headers=dict(_NO_STORE))


def _error(code: str, status: int, *, retryable: bool = False) -> JSONResponse:
    return _reply({"ok": False, "error": {"code": code, "retryable": bool(retryable)}}, status)


def _error_frame(code: str, retryable: bool = False) -> str:
    return json.dumps(
        {"ok": False, "type": "error", "error": {"code": code, "retryable": bool(retryable)}},
        ensure_ascii=False, separators=(",", ":"),
    ) + "\n"


def _frame(payload: Mapping[str, Any]) -> str:
    return json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":")) + "\n"


def _clean_usage(metadata: Any) -> dict[str, int] | None:
    if not isinstance(metadata, Mapping):
        return None
    usage = metadata.get("usage")
    if not isinstance(usage, Mapping):
        return None
    cleaned = {
        name: usage[name]
        for name in ("input_tokens", "output_tokens", "total_tokens")
        if type(usage.get(name)) is int and usage[name] >= 0
    }
    return cleaned or None


def _public_body(body: Any) -> dict[str, Any] | None:
    """Only the fields the Worker validates cross back; route/model/provider never do."""
    if not isinstance(body, Mapping) or body.get("ok") is not True:
        return None
    answer = body.get("answer")
    if not isinstance(answer, str) or not answer:
        return None
    out: dict[str, Any] = {"ok": True, "answer": answer}
    cp = body.get("context_permission")
    if isinstance(cp, Mapping):
        out["context_permission"] = dict(cp)
    if body.get("answer_truncated") is True:
        out["answer_truncated"] = True
    usage = _clean_usage(body.get("metadata"))
    if usage is not None:
        out["metadata"] = {"usage": usage}
    return out


class BookAIAskEngineTransport(LocalEngineHttpTransport):
    """The Chat host's existing loopback Engine client, for BookAI ask only."""

    def _validated(self, **kwargs):
        extra = kwargs.pop("extra_paths", frozenset())
        path, method, headers = super()._validated(
            **kwargs, extra_paths=extra | frozenset({ENGINE_EXECUTE_PATH, ENGINE_STREAM_PATH}))
        headers["x-padiem-client-app"] = "bookai"
        return path, method, headers


class BookAIAskService:
    def __init__(self, env: Mapping[str, Any], *, clock=time.time, engine=None):
        self._clock = clock
        self._secret = env.get("BOOKAI_COM2_SYNC_SECRET", "")
        self._engine = engine
        if self._engine is None:
            config, _diagnostic = local_p01_engine_config_from_env(env)
            if config is not None:
                try:
                    self._engine = PadiemAiEngineClient(
                        transport=BookAIAskEngineTransport(config.origin),
                        app_id="b61", caller_id=config.caller_id, credential=config.credential)
                except (TypeError, ValueError):
                    self._engine = None

    async def handle(self, request):
        if request.method != "POST":
            return _error("method_not_allowed", 405)
        if request.url.path != PATH or request.url.query:
            return _error("invalid_request", 400)
        if not isinstance(self._secret, str) or not self._secret:
            return _error("sync_unavailable", 503)
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            return _error("unsupported_media_type", 415)
        try:
            body = await read_bounded_request_body(request, max_bytes=MAX_BODY_BYTES)
        except RequestBodyTooLarge:
            return _error("request_too_large", 413)
        subject = request.headers.get("x-bookai-subject", "")
        timestamp = request.headers.get("x-bookai-timestamp", "")
        signature = request.headers.get("x-bookai-signature", "")
        time_error = signature_time_error(timestamp, signature, now=self._clock())
        if time_error:
            return _error(time_error, 401)
        if SUBJECT_RE.fullmatch(subject) is None or not signature_matches(
                secret=self._secret, method="POST", path=PATH, timestamp=timestamp,
                subject=subject, body=body, signature=signature):
            return _error("invalid_app_signature", 401)
        try:
            envelope = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return _error("invalid_json", 400)
        parsed = self._envelope(envelope)
        if parsed is None:
            return _error("invalid_request", 400)
        ask_request, persona_key_id, client_ip = parsed

        identity = await self._identity(request, subject, persona_key_id, client_ip)
        if isinstance(identity, JSONResponse):
            return identity
        gate_user_id, grade, raw_ip = identity

        gate = getattr(request.app.state, "usage_gate", None)
        if gate is None:
            return _error("usage_gate_unavailable", 503, retryable=True)
        # Exactly Chat's UsageGate: same user/anonymous buckets, same minute/day/
        # global limits and the same usage_exemption authority (AI customer,
        # administrator, approved Plus/Pro/Max). Exempt takes still record.
        decision = await gate.authorize(raw_ip=raw_ip, user_id=gate_user_id)
        if not decision.allowed:
            if decision.status_code == 429 and decision.code in (
                    "quota_exhausted", "service_limit_reached"):
                return _reply({
                    "ok": False,
                    "error": {"code": "bookai_ask_limit_reached", "message": "오늘 AI 질문을 다 썼어요",
                              "retryable": False},
                    "tier": grade, "tier_label": TIER_LABELS.get(grade, "Padiem Free"),
                }, 429)
            if decision.status_code == 429 and decision.code == "rate_limited":
                return _reply({
                    "ok": False,
                    "error": {"code": "bookai_ask_rate_limited", "message": "질문이 잠시 많아요",
                              "retryable": True},
                    "tier": grade, "tier_label": TIER_LABELS.get(grade, "Padiem Free"),
                }, 429)
            return _error(decision.code or "usage_gate_unavailable",
                          decision.status_code or 503, retryable=True)

        await record_for_request(request, BOOKAI_ASK)
        payload, refusal = await self._dispatch_payload(request, ask_request, grade)
        if refusal is not None:
            return refusal
        wants_stream = any(
            part.split(";", 1)[0].strip().lower() == "application/x-ndjson"
            for part in request.headers.get("accept", "").split(","))
        if wants_stream:
            stream = await self._open_stream(payload)
            if isinstance(stream, JSONResponse):
                return stream
            return StreamingResponse(
                self._stream_frames(stream),
                media_type="application/x-ndjson",
                headers={"cache-control": "no-store", "x-content-type-options": "nosniff"})
        if self._engine is None:
            return _error("p01_not_configured", 503, retryable=True)
        try:
            result = await self._engine.execute(payload)
        except PadiemAiEngineClientError as error:
            return self._engine_error(error)
        except (LocalEngineTransportError, httpx.HTTPError):
            return _error("p01_unavailable", 503, retryable=True)
        except Exception as exc:
            log_swallowed_failure(_LOG, event="bookai_ask", stage="engine_execute", exc=exc)
            return _error("p01_unavailable", 503, retryable=True)
        public = _public_body(result)
        if public is None:
            return _error("invalid_engine_response", 502, retryable=True)
        return _reply(public, 200)

    @staticmethod
    def _engine_error(error: PadiemAiEngineClientError) -> JSONResponse:
        status = error.status if isinstance(error.status, int) and 400 <= error.status <= 599 else 502
        code = error.code if isinstance(error.code, str) and re.fullmatch(r"[a-z0-9_]{1,64}", error.code) else "p01_error"
        return _error(code, status, retryable=bool(error.retryable or status >= 500))

    async def _open_stream(self, payload: Mapping[str, Any]):
        if self._engine is None:
            return _error("p01_not_configured", 503, retryable=True)
        try:
            stream = await self._engine.stream_run(payload)
        except PadiemAiEngineClientError as error:
            return self._engine_error(error)
        except (LocalEngineTransportError, httpx.HTTPError):
            return _error("p01_unavailable", 503, retryable=True)
        except Exception as exc:
            log_swallowed_failure(_LOG, event="bookai_ask", stage="engine_stream_open", exc=exc)
            return _error("p01_unavailable", 503, retryable=True)
        return stream

    async def _stream_frames(self, stream: EngineRunStream) -> AsyncIterator[str]:
        terminal: dict[str, Any] | None = None
        events = getattr(stream, "events", None)
        try:
            async for event in events:
                if not isinstance(event, Mapping):
                    yield _error_frame("invalid_engine_response")
                    return
                delta = event.get("delta_content")
                if isinstance(delta, str) and delta:
                    yield _frame({"ok": True, "type": "delta", "text": delta})
                if event.get("done") is True:
                    terminal = dict(event)
                    break
        except PadiemAiEngineClientError as error:
            yield _error_frame(self._error_code(error), bool(error.retryable or (error.status or 0) >= 500))
            return
        except (LocalEngineTransportError, httpx.HTTPError):
            yield _error_frame("p01_unavailable", True)
            return
        except Exception:
            yield _error_frame("engine_stream_failed", True)
            return
        finally:
            close = getattr(events, "aclose", None)
            if callable(close):
                try:
                    await close()
                except Exception as exc:
                    log_swallowed_failure(_LOG, event="bookai_ask", stage="stream_close", exc=exc)
        if terminal is None:
            yield _error_frame("engine_stream_incomplete", True)
            return
        public = _public_body({**terminal, "ok": True})
        if public is None:
            yield _error_frame("invalid_engine_response", True)
            return
        yield _frame({"ok": True, "type": "done", **public})

    @staticmethod
    def _error_code(error: PadiemAiEngineClientError) -> str:
        code = getattr(error, "code", None)
        return code if isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,64}", code) else "engine_stream_failed"

    @staticmethod
    def _envelope(envelope: Any):
        if not isinstance(envelope, dict) or set(envelope) - _TOP_ALLOWED or "request" not in envelope:
            return None
        if envelope.get("persona_key_id") is not None:
            if not isinstance(envelope["persona_key_id"], str) or KEY_ID_RE.fullmatch(envelope["persona_key_id"]) is None:
                return None
        client_ip = envelope.get("client_ip")
        if client_ip is not None and (
                not isinstance(client_ip, str) or len(client_ip) == 0 or len(client_ip) > MAX_IP_CHARS
                or not client_ip.isprintable()):
            return None
        ask = envelope["request"]
        if not isinstance(ask, dict) or set(ask) - _REQUEST_ALLOWED or "model_policy" in ask:
            return None
        if ask.get("app_id") not in (None, "b61"):
            return None
        agent = ask.get("agent")
        if not isinstance(agent, dict) or set(agent) - _AGENT_ALLOWED or not _AGENT_REQUIRED <= set(agent):
            return None
        if "model" in agent or "model_policy" in agent:
            return None
        tokens = agent.get("max_tokens")
        if type(tokens) is not int or tokens < 1 or tokens > MAX_ASK_TOKENS:
            return None
        for name in _AGENT_REQUIRED - {"max_tokens", "required_capabilities"}:
            value = agent.get(name)
            if not isinstance(value, str) or not value.strip() or len(value) > MAX_AGENT_TEXT_CHARS:
                return None
        messages = ask.get("messages")
        if not isinstance(messages, list) or len(messages) == 0 or len(messages) > MAX_MESSAGES:
            return None
        clean_messages = []
        for message in messages:
            if not isinstance(message, dict) or set(message) != {"role", "content"}:
                return None
            if message.get("role") not in ("user", "assistant") or not isinstance(message.get("content"), str):
                return None
            if len(message["content"]) > MAX_AGENT_TEXT_CHARS:
                return None
            clean_messages.append({"role": message["role"], "content": message["content"]})
        trace_id = ask.get("trace_id")
        if not isinstance(trace_id, str) or not trace_id or len(trace_id) > MAX_TRACE_CHARS:
            return None
        if ask.get("context_permission_required") is not True or not isinstance(ask.get("context_permission"), dict):
            return None
        clean = {
            "agent": {name: agent[name] for name in _AGENT_ALLOWED if name in agent},
            "messages": clean_messages,
            "trace_id": trace_id,
            "context_permission_required": True,
            "context_permission": ask["context_permission"],
        }
        return clean, envelope.get("persona_key_id"), client_ip

    async def _identity(self, request, subject, persona_key_id, client_ip):
        if subject == GUEST_SUBJECT:
            if persona_key_id is not None:
                return _error("invalid_request", 400)
            # UsageGate's existing anonymous branch hashes raw_ip with quota_salt.
            return None, "free", client_ip
        if persona_key_id is not None:
            store = getattr(request.app.state, "persona_key_store", None)
            if store is None:
                return _error("auth_unavailable", 503, retryable=True)
            try:
                row = await store.get(persona_key_id)
                live = row is not None and not await store.is_revoked(persona_key_id) and not await account_is_admin(
                    getattr(request.app.state, "central_model_admin_authorizer", None), row["user_id"])
            except Exception as exc:
                log_swallowed_failure(_LOG, event="bookai_ask", stage="persona_key_identity", exc=exc)
                return _error("auth_storage_error", 503, retryable=True)
            if not live:
                return _error("persona_key_invalid", 401)
            user_id = row["user_id"]
            grade = await self._member_grade(request, user_id)
            if isinstance(grade, JSONResponse):
                return grade
            return user_id, grade, None

        user_id = None
        try:
            from .bookai_account_deletion import resolve_bookai_user
            user_id, _row = await resolve_bookai_user(request, subject)
        except Exception:
            user_id = None
        if not user_id:
            # PADIEM member without a Chat account: Free. No Chat account id
            # exists, so use a stable HMAC-derived user key with UsageGate's
            # normal member (Free) allowance; no raw BookAI subject is stored.
            return self._derived_free_user_id(subject), "free", None
        if await is_model_admin(request, user_id):
            return user_id, "admin", None
        grade = await self._member_grade(request, user_id)
        if isinstance(grade, JSONResponse):
            return grade
        return user_id, grade, None

    async def _member_grade(self, request, user_id):
        try:
            grade = await verified_member_grade(request, user_id)
        except MemberGradeUnavailable:
            return _error("member_grade_unavailable", 503, retryable=True)
        if isinstance(grade, JSONResponse):
            return _error("member_grade_unavailable", 503, retryable=True)
        return grade if grade in ("free", "plus", "pro", "max") else "free"

    def _derived_free_user_id(self, subject: str) -> str:
        digest = hmac.new(self._secret.encode("utf-8"), b"bookai-free:" + subject.encode("utf-8"),
                          hashlib.sha256).hexdigest()
        return "bookai_free_" + digest

    async def _dispatch_payload(self, request, ask_request, grade):
        if self._engine is None:
            return None, _error("p01_not_configured", 503, retryable=True)
        try:
            async with chat_request_tier_context(request, grade):
                resolve_tier_policy(ask_request["messages"], grade, require_executable=True)
                # B14's registry owns the model order for this grade; BookAI
                # has no explicit model selection to carry.
                model_policy: dict[str, Any] = {"product_tier": grade}
                agent = dict(ask_request["agent"])
                agent["model_policy"] = model_policy
                payload = {
                    "agent": agent,
                    "messages": ask_request["messages"],
                    "trace_id": ask_request["trace_id"],
                    "context_permission_required": True,
                    "context_permission": ask_request["context_permission"],
                }
        except CentralRouteUnavailable:
            return None, _error("model_policy_evaluation_unavailable", 503, retryable=True)
        except ModelPolicyError as exc:
            status = 503 if exc.code in ("tier_unavailable", "invalid_product_tier") else 422
            return None, _error(exc.code, status, retryable=status == 503)
        except ValueError:
            return None, _error("tier_unavailable", 503, retryable=True)
        return payload, None


def install_bookai_ask_routes(app, *, env, clock=time.time, engine=None):
    service = BookAIAskService(env, clock=clock, engine=engine)
    app.state.bookai_ask_service = service
    app.router.routes.insert(0, Route(PATH, service.handle, methods=["POST"]))
    return service
