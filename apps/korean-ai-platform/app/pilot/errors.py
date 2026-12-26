"""Normalized error types for the BYOK Gateway Pilot."""

from __future__ import annotations

from typing import Any


class PilotError(Exception):
    """Base pilot error with a stable error code."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        # #9865: headers of the failed upstream response, for the retry
        # policy's Retry-After read. Server-side only; never serialized.
        self.retry_after_headers: Any = None
        super().__init__(message)

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


class PilotNotConfigured(PilotError):
    def __init__(self, detail: str = "") -> None:
        message = (
            detail
            or "BYOK Gateway Pilot가 설정되지 않았습니다. 환경변수 BUSINESS14_PILOT_BASE_URL과 BUSINESS14_PILOT_MODEL_ID를 확인하십시오."
        )
        super().__init__(
            code="pilot_not_configured",
            message=message,
            status_code=503,
        )


class MissingProviderKey(PilotError):
    def __init__(self) -> None:
        super().__init__(
            code="missing_provider_key",
            message="Provider API key가 필요합니다. X-Business14-Provider-Key 헤더에 실제 API key를 전달하십시오.",
            status_code=401,
        )


class PlaceholderKeyRejected(PilotError):
    def __init__(self) -> None:
        super().__init__(
            code="placeholder_key_rejected",
            message="Placeholder API key는 허용되지 않습니다. 실제 Provider API key를 X-Business14-Provider-Key 헤더에 전달하십시오.",
            status_code=401,
        )


class UnsupportedModel(PilotError):
    def __init__(self, model_id: str) -> None:
        super().__init__(
            code="unsupported_model",
            message=f"모델 '{model_id}'은(는) Pilot에서 지원하지 않습니다. GET /api/pilot/models에서 사용 가능한 모델을 확인하십시오.",
            status_code=400,
        )


class StreamNotSupported(PilotError):
    def __init__(self, reason: str = "") -> None:
        super().__init__(
            code="stream_not_supported",
            message="스트리밍(stream=true)은 현재 Pilot에서 지원하지 않습니다. stream=false를 사용하십시오.",
            status_code=400,
        )
        # #9656: which pre-start branch refused, for the server log only.
        # The public code/message stay exactly as before.
        self.stream_reason = reason


class ToolsNotSupported(PilotError):
    """Tool calling was requested for a route that cannot serve it (#5536).

    The gateway serves tool calls only for a registered model that declares the
    tool-calling capability in ``b14_models.json``. A request that declares a
    tool for any other route is refused before execution.
    """

    def __init__(self, model_id: str | None = None) -> None:
        detail = f" ({model_id})" if model_id else ""
        super().__init__(
            code="tools_not_supported",
            message=(
                "tools/function calling은 tool 지원 capability를 선언한 "
                f"B14 등록 모델에서만 제공됩니다{detail}."
            ),
            status_code=400,
        )


class UpstreamAuthFailed(PilotError):
    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            code="upstream_auth_failed",
            message=message or (
                "Provider 인증에 실패했습니다. "
                "X-Business14-Provider-Key 헤더의 API key를 확인하십시오."
            ),
            status_code=401,
        )


class UpstreamRateLimited(PilotError):
    def __init__(self, headers: Any = None) -> None:
        super().__init__(
            code="upstream_rate_limited",
            message="Provider rate limit에 도달했습니다. 잠시 후 다시 시도하십시오.",
            status_code=429,
        )
        # #9865: failed-response headers for the retry policy; server-side only.
        self.retry_after_headers = headers


class KiloFreeRateLimited(PilotError):
    """Free-tier hourly quota reached on the platform free lane. Fails closed.

    #6828: the message reaches a user-facing response field (``error.message``),
    so it names no Provider. The Provider identity stays in the operational log
    and in the call ledger, which is where a diagnosis is read from.
    """

    def __init__(
        self,
        message: str = "무료 모델의 요청 한도에 도달했습니다. 잠시 후 다시 시도하십시오.",
    ) -> None:
        super().__init__(
            code="kilo_free_rate_limited",
            message=message,
            status_code=429,
        )
        self.retryable = True


class UpstreamBusyRateLimited(PilotError):
    """Transient capacity-pressure 429 (SenseNova "Server is busy", #2003).

    Unlike an hourly quota this is retryable immediately: it is the
    UpstreamTimeout-equivalent class for the #1988 same-route retry, so a
    busy answer is absorbed by a short-backoff retry instead of surfacing.
    """

    def __init__(self) -> None:
        super().__init__(
            code="upstream_rate_limited_busy",
            message="Provider가 일시적으로 바쁩니다. 즉시 재시도합니다.",
            status_code=429,
        )
        self.retryable = True



class UpstreamTimeout(PilotError):
    def __init__(
        self, timeout_reason: str | None = None, *,
        timeout_phase: str | None = None,
    ) -> None:
        if timeout_reason not in (
            None, "first_byte", "attempt_total", "chain_budget", "stream_idle",
        ):
            raise ValueError("unknown provider timeout reason")
        # #9632: an idle stall is journal-visible as ProviderAttemptTimeout
        # reason="stream_idle", but the ledger CHECK (migration 0004) keeps
        # the attempt_total vocabulary, so the recorded reason stays mapped.
        self.timeout_reason = (
            "attempt_total" if timeout_reason == "stream_idle" else timeout_reason
        )
        # #6724: which transport phase expired (connect/read/write/pool). The
        # reason stays the bounded vocabulary above; the phase only decides
        # whether the failure happened before the provider had the request,
        # and is never echoed to callers or logs.
        self.timeout_phase = timeout_phase
        super().__init__(
            code="upstream_timeout",
            message="Provider 요청 시간이 초과되었습니다. 나중에 다시 시도하십시오.",
            status_code=504,
        )


class UpstreamServerError(PilotError):
    def __init__(self) -> None:
        super().__init__(
            code="upstream_server_error",
            message="Provider 서버 오류가 발생했습니다. 나중에 다시 시도하십시오.",
            status_code=502,
        )


class MalformedUpstreamResponse(PilotError):
    def __init__(self, reason: str = "unspecified") -> None:
        self.reason = reason
        super().__init__(
            code="malformed_upstream_response",
            message="Provider 응답 형식이 올바르지 않습니다.",
            status_code=502,
        )


class UpstreamClientError(PilotError):
    """Upstream rejected the request with a non-auth 4xx status (404/409/422/…).

    The status travels in ``reason`` so the fallback policy can tell a missing
    route/model (404: this candidate cannot serve) from a request-content
    rejection (409/413/422: repeating it elsewhere would hide the defect).
    #7389: 404 advances to the next candidate; the other 4xx stay terminal.
    #10054: 402 and an upstream ``insufficient_quota`` binding carry their own
    reason (``upstream_http_402`` / ``upstream_insufficient_quota``) so the
    policy advances while the public code and status stay unchanged.
    Owner decision 2026-12-22: every upstream status — a request-content 4xx
    included — is that candidate's own failure, so the walk advances to the
    next-ranked candidate on all of them. The public code and status mapping
    (502 ``upstream_client_error``) is unchanged.
    """

    def __init__(self, upstream_status: int = 400, *, reason: str | None = None,
                 request_rejected: bool = False) -> None:
        self.upstream_status = upstream_status
        self.reason = reason or f"upstream_http_{upstream_status}"
        self.request_rejected = request_rejected
        super().__init__(
            code="upstream_client_error",
            message=f"Provider가 요청을 거부했습니다 (upstream HTTP {upstream_status}).",
            status_code=502,
        )


def request_refusal_fields(error: PilotError) -> dict[str, bool]:
    """A final request rejection, not a diagnosis of token usage or a quota failure."""
    if isinstance(error, UpstreamClientError) and error.request_rejected:
        return {"request_rejected": True}
    return {}


class UpstreamResponseTooLarge(PilotError):
    """Upstream response exceeded the streamed byte cap (aborted mid-body)."""

    def __init__(self, max_bytes: int = 1024 * 1024) -> None:
        self.max_bytes = max_bytes
        super().__init__(
            code="upstream_response_too_large",
            message=f"Provider 응답이 허용된 크기({max_bytes} bytes)를 초과하여 중단되었습니다.",
            status_code=502,
        )


class InvalidRequest(PilotError):
    def __init__(self, detail: str = "요청 형식이 올바르지 않습니다.") -> None:
        super().__init__(
            code="invalid_request",
            message=detail,
            status_code=400,
        )


class InvalidUserCredential(PilotError):
    """#5824 PR-3a: the request-carried credential is not a usable document.

    The message names no field value. A malformed credential can contain a real
    provider key, and an error body is not a place to repeat it.
    """

    def __init__(self) -> None:
        super().__init__(
            code="user_credential_invalid",
            message=(
                "user_credential은 provider·endpoint·model·key를 담은 JSON "
                "객체 또는 같은 형태의 JSON 문자열이어야 합니다."
            ),
            status_code=422,
        )


class UnsupportedUserCredentialWire(PilotError):
    """The key is for a wire B14 does not speak, so this route cannot serve it.

    Chat keeps its own direct path for these providers; the refusal is a route
    statement, never a verdict on the customer's key.
    """

    def __init__(self) -> None:
        super().__init__(
            code="user_credential_unsupported_via_b14",
            message="이 공급자 wire은 B14 경유로 지원하지 않습니다. 기존 직행 경로를 사용하십시오.",
            status_code=400,
        )


class UnsupportedUserCredentialEndpoint(PilotError):
    """The presented endpoint is not the provider's fixed official origin.

    B14 dials only its own approved address per provider, so an arbitrary
    endpoint is refused instead of being contacted with the caller's key.
    """

    def __init__(self) -> None:
        super().__init__(
            code="user_credential_endpoint_unsupported",
            message=(
                "등록된 공식 엔드포인트가 아니므로 B14가 해당 주소로 요청을 보내지 않습니다. "
                "키를 다시 등록하십시오."
            ),
            status_code=400,
        )


class RegistryInvalid(PilotError):
    def __init__(self, detail: str = "Provider registry 설정이 올바르지 않습니다.") -> None:
        super().__init__(
            code="registry_invalid",
            message=detail,
            status_code=500,
        )


class ProviderNotFound(PilotError):
    def __init__(self, provider_id: str = "") -> None:
        super().__init__(
            code="provider_not_found",
            message=f"Provider '{provider_id}'을(를) 찾을 수 없습니다." if provider_id else "요청한 Provider를 찾을 수 없습니다.",
            status_code=400,
        )


class ModelNotFound(PilotError):
    def __init__(self, model_id: str) -> None:
        super().__init__(
            code="model_not_found",
            message=f"모델 '{model_id}'을(를) 레지스트리에서 찾을 수 없습니다.",
            status_code=400,
        )


class ModelDisabled(PilotError):
    def __init__(self, model_id: str) -> None:
        super().__init__(
            code="model_disabled",
            message=f"모델 '{model_id}'은(는) 현재 비활성화되어 있습니다.",
            status_code=400,
        )


class AmbiguousModelRoute(PilotError):
    def __init__(self, model_id: str) -> None:
        super().__init__(
            code="ambiguous_model_route",
            message=f"모델 '{model_id}'에 대한 라우팅 정보가 중복되거나 모호합니다.",
            status_code=500,
        )


class NoSafeRoute(PilotError):
    """Raised when no safe routing path exists (no upstream call made)."""

    def __init__(self, reason_code: str = "no_safe_route", message: str = "", upstream_called: bool = False, credential_reason: str = "") -> None:
        if not message:
            message = "안전한 라우팅 경로를 찾을 수 없습니다. 모델 선택이나 옵션을 확인하십시오."
        super().__init__(
            code="no_safe_route",
            message=message,
            status_code=503,
        )
        self.reason_code = reason_code
        self.upstream_called = upstream_called
        # Value-free diagnostic token; never contains secret material.
        self.credential_reason = credential_reason


class ImageModelUnassigned(PilotError):
    """An image request whose grade has no image model order to move it to.

    Owner decision 2026-12-17: a request that carries an image follows its
    grade's own image order. When that order is empty and the request would
    need it, the refusal names the missing assignment instead of the generic
    no-route answer. Raised while the body is validated, so no credential is
    read and no Provider request is built.
    """

    def __init__(self, message: str = "") -> None:
        super().__init__(
            code="image_model_unassigned",
            message=message or "이 등급에는 사진을 읽을 AI 모델이 지정되지 않았습니다.",
            status_code=503,
        )
        self.upstream_called = False


class RoutingError(PilotError):
    """Raised when the routing policy configuration itself is invalid.

    D14 (#2044): a fixed-chain model that is not registered or disabled in the
    catalog is a deployment defect, not a caller mistake, so it fails closed
    with HTTP 500 and a stable ``routing_policy_invalid`` code.
    """

    def __init__(self, code: str = "routing_policy_invalid", message: str = "") -> None:
        if not message:
            message = "라우팅 정책 설정이 올바르지 않습니다."
        super().__init__(code=code, message=message, status_code=500)
