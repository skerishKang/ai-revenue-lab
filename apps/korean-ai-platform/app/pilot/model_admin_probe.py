"""One request against a configured B14 chat-completions endpoint."""

from contextlib import aclosing
from datetime import timedelta
import json
import logging
import time
from typing import Any

import httpx

from .b14_timeout_policy import (
    ProviderAttemptTimeout, build_provider_http_timeout, send_provider_request,
)
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


CHAT_COMPLETIONS = "chat_completions"
_MILLISECOND = timedelta(milliseconds=1)
_MODEL_ERRORS = frozenset({"model_not_found", "unknown_model", "invalid_model"})


def _has_answer(body: Any) -> bool:
    choices = body.get("choices") if isinstance(body, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return False
    message = choices[0].get("message")
    if not isinstance(message, dict):
        return False
    content = message.get("content")
    if isinstance(content, list):
        content = "".join(part["text"] for part in content
                          if isinstance(part, dict) and isinstance(part.get("text"), str))
    return any(isinstance(value, str) and value.strip()
               for value in (content, message.get("reasoning_content")))


def _failure(status: int, body: Any, model: str | None) -> str:
    if status in (401, 403):
        return "authentication_failed"
    if status in (408, 504):
        return "timeout"
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    if model and (status == 404 or (isinstance(code, str) and code in _MODEL_ERRORS)):
        return "model_not_found"
    return "address_error"


async def check_connection(
    origin: str, headers: dict[str, str], model: str | None, *, max_tokens: int,
    transport: Any = None,
) -> dict[str, Any]:
    """Return a fixed result shape. No received header, body or exception leaves here."""
    from .platform import _read_bounded_body

    started = time.monotonic()
    reason = "address_error"
    options = {} if transport is None else {"transport": transport}
    try:
        async with httpx.AsyncClient(
            timeout=build_provider_http_timeout(), follow_redirects=False, **options,
        ) as client:
            body = {"model": model, "messages": [{"role": "user", "content": "확인"}],
                    "max_tokens": max_tokens} if model else None
            path = "/chat/completions" if model else "/models"
            response, sent_at = await send_provider_request(
                client, "POST" if model else "GET", origin.rstrip("/") + path,
                headers=headers, json=body,
            )
            async with aclosing(response):
                status = response.status_code
                if status in (401, 403, 404, 408, 504):
                    reason = _failure(status, None, model)
                elif 200 <= status < 300 or status in (400, 422):
                    data = json.loads(await _read_bounded_body(response, started_at=sent_at))
                    if 200 <= status < 300:
                        valid = _has_answer(data) if model else (
                            isinstance(data, dict) and isinstance(data.get("data"), list)
                        )
                        if valid:
                            reason = ""
                    else:
                        reason = _failure(status, data, model)
    except (ProviderAttemptTimeout, TimeoutError, httpx.TimeoutException):
        reason = "timeout"
    except Exception as exc:
        # Transport and format failures can contain provider-controlled text.
        log_swallowed_failure(
            _LOG, event="model_admin_probe", stage="check_connection", exc=exc)
        pass
    return probe_outcome(started, reason)


def probe_outcome(started: float, reason: str) -> dict[str, Any]:
    latency_ms = timedelta(seconds=time.monotonic() - started) // _MILLISECOND
    outcome = {"status": "BLOCKED" if reason else "PASS", "latency_ms": latency_ms}
    if reason:
        outcome["reason"] = reason
    return outcome
