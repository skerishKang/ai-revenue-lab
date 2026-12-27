from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from urllib.parse import urlsplit, urlunsplit


class ConfigError(ValueError):
    pass


#: Hosts the explicit local-development flag may serve over plain loopback
#: HTTP (#5573 stage 2). Nothing else ever reaches this set: production
#: validation stays https-only, and the Worker binding path never sets
#: `local_dev` (see app/worker_config.py — it calls Settings.from_values
#: without the flag, so the default False holds on Cloudflare).
LOCAL_DEV_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _normalize_base_url(
    value: str,
    *,
    https_only: bool = False,
    root_only: bool = False,
    allow_loopback_http: bool = False,
) -> str:
    raw = value.strip()
    parsed = urlsplit(raw)
    allowed = {"https"} if https_only else {"http", "https"}
    if parsed.scheme not in allowed:
        # The one exception: a loopback HTTP base the caller explicitly opted
        # into via PADIEM_LOCAL_DEV=1. Same strictness otherwise — a non-
        # loopback http:// base is still refused even with the flag set.
        if (
            allow_loopback_http
            and parsed.scheme == "http"
            and (parsed.hostname or "") in LOCAL_DEV_LOOPBACK_HOSTS
        ):
            pass
        else:
            scheme_label = "https" if https_only else "http or https"
            raise ConfigError(f"base URL must use {scheme_label}")
    if not parsed.hostname:
        raise ConfigError("base URL must include a host")
    if parsed.username or parsed.password:
        raise ConfigError("base URL must not include credentials")
    if parsed.query or parsed.fragment:
        raise ConfigError("base URL must not include query or fragment")
    path = parsed.path.rstrip("/")
    if root_only and path:
        raise ConfigError("public base URL must not include a path")
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _bounded_int(value: object, *, name: str, minimum: int = 1, maximum: int = 1_000_000) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} must be an integer") from exc
    if not minimum <= parsed <= maximum:
        raise ConfigError(f"{name} must be between {minimum} and {maximum}")
    return parsed


#: PDF→Markdown conversion policy is PADIEM product policy: Core's generic
#: document-length refusals were retired in #5734 stage 2, so the product owns
#: the per-tier dial and defaults to the CTO-set numbers.
_CONVERSION_GRADES = ("free", "plus", "pro", "max", "admin")
_CONVERSION_DAILY_DEFAULTS: dict[str, int] = {
    "free": 10,
    "plus": 30,
    "pro": 100,
    "max": 300,
    "admin": 300,
}
_CONVERSION_BYTES_DEFAULTS: dict[str, int] = {
    "free": 50 * 1024 * 1024,
    "plus": 200 * 1024 * 1024,
    "pro": 200 * 1024 * 1024,
    "max": 200 * 1024 * 1024,
    "admin": 1024 * 1024 * 1024,
}
_CONVERSION_PAGES_DEFAULTS: dict[str, int | None] = {
    "free": 80,
    "plus": 300,
    "pro": 300,
    "max": 300,
    "admin": None,
}


def _conversion_policy(
    value: object,
    *,
    name: str,
    source_maximum: int,
    allow_none: bool = False,
) -> dict[str, int | None]:
    """Validate a per-grade conversion policy object (mapping or JSON text)."""
    if value is None:
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise ConfigError(f"{name} must be a JSON object") from None
    if not isinstance(value, dict):
        raise ConfigError(f"{name} must be an object keyed by grade")
    parsed: dict[str, int | None] = {}
    for key, item in value.items():
        grade = str(key).strip().lower()
        if grade not in _CONVERSION_GRADES:
            raise ConfigError(f"{name} has an unknown grade {key!r}")
        if item is None:
            if allow_none:
                parsed[grade] = None
            else:
                raise ConfigError(f"{name}.{grade} must be an integer")
            continue
        if isinstance(item, bool) or not isinstance(item, int):
            raise ConfigError(f"{name}.{grade} must be an integer")
        if not 1 <= item <= source_maximum:
            raise ConfigError(f"{name}.{grade} must be between 1 and {source_maximum}")
        parsed[grade] = item
    return parsed


def _strict_bool(value: object, *, name: str) -> bool:
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise ConfigError(f"{name} must be true or false")


def session_user_row_check_enabled(settings: "Settings") -> bool:
    """Whether the audit H2 compatibility-cookie enforcement is on.

    ``None`` (the unset default) follows PADIEM_CHAT_SESSION_USER_ROW_CHECK,
    whose absence keeps the enforcement on; an explicit ``False`` - the test
    suite's own switch - turns it off.
    """

    value = getattr(settings, "session_user_row_check", None)
    if value is not None:
        return bool(value)
    raw = os.getenv("PADIEM_CHAT_SESSION_USER_ROW_CHECK")
    if raw is None or not str(raw).strip():
        return True
    return _strict_bool(raw, name="PADIEM_CHAT_SESSION_USER_ROW_CHECK")


def session_local_verify_enabled(settings: object = None) -> bool:
    """Whether #7078 B request-time padiem-auth local verification is active.

    Default OFF (``False``) so merging changes nothing until the deployment
    explicitly flips ``PADIEM_CHAT_LOCAL_VERIFY_ENABLED=true``.
    """

    value = getattr(settings, "local_verify_enabled", None) if settings is not None else None
    if value is not None:
        return bool(value)
    raw = os.getenv("PADIEM_CHAT_LOCAL_VERIFY_ENABLED")
    if raw is None or not str(raw).strip():
        return False
    return _strict_bool(raw, name="PADIEM_CHAT_LOCAL_VERIFY_ENABLED")


def _optional_secret(value: object, *, name: str, minimum: int = 32) -> str | None:
    raw = "" if value is None else str(value).strip()
    if not raw:
        return None
    if len(raw) < minimum:
        raise ConfigError(f"{name} must be at least {minimum} characters when configured")
    return raw


def _secret_list(value: object, *, name: str, minimum: int = 32) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        candidates = value.split(",")
    elif isinstance(value, (list, tuple)):
        candidates = [str(item) for item in value]
    else:
        raise ConfigError(f"{name} must be a comma-separated list")
    result: list[str] = []
    for candidate in candidates:
        secret = candidate.strip()
        if not secret:
            continue
        if len(secret) < minimum:
            raise ConfigError(
                f"{name} entries must be at least {minimum} characters when configured"
            )
        if secret not in result:
            result.append(secret)
    return tuple(result)


def _values_runtime_flags(
    *, runtime_mode: object, local_dev: object,
    mcp_pc_shell_enabled: object,
    mcp_pc_shell_user_mode_enabled: object,
    mcp_pc_session_enabled: object,
    chat_pc_session_enabled: object,
) -> tuple[str, bool, bool, bool, bool, bool]:
    """실행 모드·운영 플래그 묶음: 모드와 로컬·셸·세션 스위치를 검증한다."""
    mode = str(runtime_mode or "mock").strip().lower()
    if mode not in {"mock", "b14"}:
        raise ConfigError("PADIEM_CHAT_RUNTIME_MODE must be mock or b14")

    # The flag is deliberately narrow: "1"/"true" enable, "0"/"false"/unset
    # disable, and anything else raises so a typo never silently flips a
    # production run into the loopback allowance (or a local run off it).
    raw_local_dev = "" if local_dev is None else str(local_dev).strip().lower()
    if raw_local_dev in {"", "0", "false"}:
        local = False
    elif raw_local_dev in {"1", "true"}:
        local = True
    else:
        raise ConfigError("PADIEM_LOCAL_DEV must be 1 or 0")

    # Same narrow rule as PADIEM_LOCAL_DEV: unset/0/false disable, 1/true
    # enable, anything else raises — so a misspelled value can never decide
    # whether the arbitrary-command tool is live.
    raw_shell_flag = "" if mcp_pc_shell_enabled is None else str(mcp_pc_shell_enabled).strip().lower()
    if raw_shell_flag in {"", "0", "false"}:
        shell_enabled = False
    elif raw_shell_flag in {"1", "true"}:
        shell_enabled = True
    else:
        raise ConfigError("PADIEM_MCP_PC_SHELL_ENABLED must be true or false")

    raw_shell_user = "" if mcp_pc_shell_user_mode_enabled is None else str(mcp_pc_shell_user_mode_enabled).strip().lower()
    if raw_shell_user in {"", "0", "false"}:
        shell_user_enabled = False
    elif raw_shell_user in {"1", "true"}:
        shell_user_enabled = True
    else:
        raise ConfigError("PADIEM_MCP_PC_SHELL_USER_MODE must be true or false")

    raw_session = "" if mcp_pc_session_enabled is None else str(mcp_pc_session_enabled).strip().lower()
    if raw_session in {"", "0", "false"}:
        session_enabled = False
    elif raw_session in {"1", "true"}:
        session_enabled = True
    else:
        raise ConfigError("PADIEM_MCP_PC_SESSION_ENABLED must be true or false")

    raw_chat_session = "" if chat_pc_session_enabled is None else str(chat_pc_session_enabled).strip().lower()
    if raw_chat_session in {"", "0", "false"}:
        chat_session_enabled = False
    elif raw_chat_session in {"1", "true"}:
        chat_session_enabled = True
    else:
        raise ConfigError("PADIEM_CHAT_PC_SESSION_ENABLED must be true or false")
    return mode, local, shell_enabled, shell_user_enabled, session_enabled, chat_session_enabled


def _values_b14_and_timeouts(
    *, mode: str, b14_base_url: object,
    b14_upstream_mode: object, b14_upstream_url: object,
    b66_quote_base_url: object, timeout_seconds: object,
    completed_timeout_seconds: object, live_enabled: object,
) -> tuple[str | None, object, str | None, float, float, bool]:
    """B14·모델·타임아웃 묶음: 주소·업스트림·인용 주소와 시간 한도를 검증한다."""
    raw_base = "" if b14_base_url is None else str(b14_base_url).strip()
    base = _normalize_base_url(raw_base) if raw_base else None
    # #5784: one deployment variable chooses which B14 this Worker talks to.
    # Unset means the Service Binding, and the origin stays what it is today.
    from padiem_ai_core.b14_upstream import (
        UPSTREAM_MODE_ENV,
        UPSTREAM_URL_ENV,
        B14UpstreamConfigError,
        resolve_b14_upstream,
    )

    try:
        upstream = resolve_b14_upstream({
            UPSTREAM_MODE_ENV: "" if b14_upstream_mode is None else str(b14_upstream_mode),
            UPSTREAM_URL_ENV: "" if b14_upstream_url is None else str(b14_upstream_url),
        })
    except B14UpstreamConfigError as exc:
        raise ConfigError(exc.code) from None
    if upstream.uses_https:
        if base is not None and base != upstream.origin:
            # An old binding-mode base URL left beside a flipped switch is a
            # half-applied change; refusing beats picking one of the two.
            raise ConfigError("PADIEM_CHAT_B14_BASE_URL conflicts with B14_UPSTREAM_URL")
        base = upstream.origin
    if mode == "b14" and base is None:
        raise ConfigError("PADIEM_CHAT_B14_BASE_URL is required in b14 mode")

    raw_b66_quote = "" if b66_quote_base_url is None else str(b66_quote_base_url).strip()
    b66_quote = (
        _normalize_base_url(raw_b66_quote, https_only=True, root_only=True)
        if raw_b66_quote
        else None
    )

    try:
        timeout = float(timeout_seconds)
    except (TypeError, ValueError) as exc:
        raise ConfigError("PADIEM_CHAT_TIMEOUT_SECONDS must be numeric") from exc
    if not 1 <= timeout <= 3600:
        raise ConfigError("PADIEM_CHAT_TIMEOUT_SECONDS must be between 1 and 3600")

    try:
        completed_timeout = float(completed_timeout_seconds)
    except (TypeError, ValueError) as exc:
        raise ConfigError("PADIEM_CHAT_COMPLETED_TIMEOUT_SECONDS must be numeric") from exc
    if not 1 <= completed_timeout <= 3600:
        raise ConfigError("PADIEM_CHAT_COMPLETED_TIMEOUT_SECONDS must be between 1 and 3600")

    live = _strict_bool(live_enabled, name="PADIEM_CHAT_LIVE_ENABLED")
    return base, upstream, b66_quote, timeout, completed_timeout, live


def _values_web_search(
    *, web_provider: object, firecrawl_api_key: object,
    daum_rest_api_key: object, tinyfish_api_key: object,
    web_timeout_seconds: object,
) -> tuple[str, str | None, str | None, str | None, float]:
    """웹 검색 묶음: 제공자와 키·타임아웃을 검증한다."""
    web = str(web_provider or "off").strip().lower()
    if web not in {"off", "mock", "firecrawl", "daum", "tinyfish", "tinyfish_daum"}:
        raise ConfigError(
            "PADIEM_CHAT_WEB_PROVIDER must be off, mock, firecrawl, daum, tinyfish, or tinyfish_daum"
        )
    raw_firecrawl_key = "" if firecrawl_api_key is None else str(firecrawl_api_key).strip()
    firecrawl_key = raw_firecrawl_key or None
    if web == "firecrawl" and firecrawl_key is None:
        raise ConfigError("FIRECRAWL_API_KEY is required when PADIEM_CHAT_WEB_PROVIDER=firecrawl")
    raw_daum_key = "" if daum_rest_api_key is None else str(daum_rest_api_key).strip()
    daum_key = raw_daum_key or None
    if web in {"daum", "tinyfish_daum"} and daum_key is None:
        raise ConfigError("PADIEM_CHAT_DAUM_REST_API_KEY is required when PADIEM_CHAT_WEB_PROVIDER=daum")
    # #3385: TinyFish-first / Daum-after-quota is explicitly Owner-approved.
    # Both credentials are required; missing binding is never a reason to
    # silently switch provider or treat a failed production search as off.
    raw_tinyfish_key = "" if tinyfish_api_key is None else str(tinyfish_api_key).strip()
    tinyfish_key = raw_tinyfish_key or None
    if web in {"tinyfish", "tinyfish_daum"} and tinyfish_key is None:
        raise ConfigError("TINYFISH_API_KEY is required when PADIEM_CHAT_WEB_PROVIDER=tinyfish")

    try:
        web_timeout = float(web_timeout_seconds)
    except (TypeError, ValueError) as exc:
        raise ConfigError("PADIEM_CHAT_WEB_TIMEOUT_SECONDS must be numeric") from exc
    if not 1 <= web_timeout <= 60:
        raise ConfigError("PADIEM_CHAT_WEB_TIMEOUT_SECONDS must be between 1 and 60")
    return web, firecrawl_key, daum_key, tinyfish_key, web_timeout


def _values_auth_session(
    *, auth_mode: object, public_base_url: object,
    local: bool, google_client_id: object,
    google_client_secret: object, session_secret: object,
    custom_key_secret: object,
    custom_key_previous_secrets: object,
    custom_key_legacy_session_secrets: object,
    session_max_age_seconds: object,
    cookie_secure: object,
) -> tuple[str, str | None, str | None, str | None, str | None, str | None, tuple[str, ...], tuple[str, ...], int, bool]:
    """인증·세션 묶음: 공개 주소·구글·세션 비밀과 수명을 검증한다."""
    auth = str(auth_mode or "off").strip().lower()
    if auth not in {"off", "google", "password", "hybrid"}:
        raise ConfigError("PADIEM_CHAT_AUTH_MODE must be off, google, password, or hybrid")
    raw_public = "" if public_base_url is None else str(public_base_url).strip()
    public = (
        _normalize_base_url(
            raw_public, https_only=True, root_only=True, allow_loopback_http=local
        )
        if raw_public
        else None
    )
    client_id = str(google_client_id or "").strip() or None
    client_secret = str(google_client_secret or "").strip() or None
    secret = str(session_secret or "").strip() or None
    custom_key = _optional_secret(
        custom_key_secret, name="PADIEM_CHAT_CUSTOM_KEY_SECRET"
    )
    previous_custom_keys = _secret_list(
        custom_key_previous_secrets,
        name="PADIEM_CHAT_CUSTOM_KEY_PREVIOUS_SECRETS",
    )
    legacy_custom_keys = _secret_list(
        custom_key_legacy_session_secrets,
        name="PADIEM_CHAT_CUSTOM_KEY_LEGACY_SESSION_SECRETS",
    )
    try:
        max_age = int(session_max_age_seconds)
    except (TypeError, ValueError) as exc:
        raise ConfigError("PADIEM_CHAT_SESSION_MAX_AGE_SECONDS must be an integer") from exc
    # #5115: the session cookie's Secure flag is deployment-owned. The
    # Cloudflare deployment keeps True behind its TLS edge; the COM2
    # loopback HTTP runtime sets False so the native server holds a
    # session across requests.
    if isinstance(cookie_secure, bool):
        cookie_secure_value = cookie_secure
    else:
        cookie_secure_value = str(cookie_secure).strip().lower()
        if cookie_secure_value in {"true", "1", "yes", "on"}:
            cookie_secure_value = True
        elif cookie_secure_value in {"false", "0", "no", "off"}:
            cookie_secure_value = False
        else:
            raise ConfigError(
                "PADIEM_CHAT_COOKIE_SECURE must be true or false"
            ) from None
    if not 300 <= max_age <= 30 * 24 * 3600:
        raise ConfigError("PADIEM_CHAT_SESSION_MAX_AGE_SECONDS must be between 300 and 2592000")
    if auth != "off":
        if public is None:
            raise ConfigError("PADIEM_CHAT_PUBLIC_BASE_URL is required when authentication is enabled")
        if secret is None or len(secret) < 32:
            raise ConfigError("PADIEM_CHAT_SESSION_SECRET must be at least 32 characters when authentication is enabled")
    if auth in {"google", "hybrid"}:
        if client_id is None:
            raise ConfigError("PADIEM_CHAT_GOOGLE_CLIENT_ID is required when Google authentication is enabled")
        if client_secret is None:
            raise ConfigError("PADIEM_CHAT_GOOGLE_CLIENT_SECRET is required when Google authentication is enabled")
    return (auth, public, client_id, client_secret, secret, custom_key,
            previous_custom_keys, legacy_custom_keys, max_age, cookie_secure_value)


def _values_limits_document(
    *, quota_salt: object, anonymous_burst_limit: object,
    anonymous_daily_limit: object, user_burst_limit: object,
    user_daily_limit: object, global_daily_limit: object,
    conversion_daily_limits: object,
    conversion_max_bytes: object,
    conversion_max_pages: object, public_base_urls: object,
    public: str | None, local: bool,
) -> tuple[str | None, int, int, int, int, int, dict, dict, dict, list[str]]:
    """한도·문서 변환 묶음: 쿼터·등급 한도와 추가 공개 주소를 검증한다."""
    raw_quota_salt = "" if quota_salt is None else str(quota_salt).strip()
    normalized_quota_salt = raw_quota_salt or None
    if normalized_quota_salt is not None and len(normalized_quota_salt) < 32:
        raise ConfigError("PADIEM_CHAT_QUOTA_SALT must be at least 32 characters when configured")

    anon_burst = _bounded_int(
        anonymous_burst_limit,
        name="PADIEM_CHAT_ANONYMOUS_BURST_LIMIT",
    )
    anon_daily = _bounded_int(
        anonymous_daily_limit,
        name="PADIEM_CHAT_ANONYMOUS_DAILY_LIMIT",
    )
    signed_burst = _bounded_int(
        user_burst_limit,
        name="PADIEM_CHAT_USER_BURST_LIMIT",
    )
    signed_daily = _bounded_int(
        user_daily_limit,
        name="PADIEM_CHAT_USER_DAILY_LIMIT",
    )
    global_daily = _bounded_int(
        global_daily_limit,
        name="PADIEM_CHAT_GLOBAL_DAILY_LIMIT",
        maximum=10_000_000,
    )
    conversion_daily = _conversion_policy(
        conversion_daily_limits,
        name="PADIEM_CHAT_CONVERSION_DAILY_LIMITS",
        source_maximum=1_000_000,
    )
    conversion_bytes = _conversion_policy(
        conversion_max_bytes,
        name="PADIEM_CHAT_CONVERSION_MAX_BYTES",
        source_maximum=1 << 40,
    )
    conversion_pages = _conversion_policy(
        conversion_max_pages,
        name="PADIEM_CHAT_CONVERSION_MAX_PAGES",
        source_maximum=100_000,
        allow_none=True,
    )

    # #6850: a comma-separated allow-list of hosts that serve the same app.
    # Each entry takes the same https-only, root-only normalization as the
    # canonical base, so a typo fails the boot instead of silently allowing
    # an origin nobody reviewed.
    raw_extra_base_urls = "" if public_base_urls is None else str(public_base_urls)
    extra_base_urls: list[str] = []
    for part in raw_extra_base_urls.split(","):
        value = part.strip()
        if not value:
            continue
        normalized = _normalize_base_url(
            value, https_only=True, root_only=True, allow_loopback_http=local
        )
        if normalized != public and normalized not in extra_base_urls:
            extra_base_urls.append(normalized)
    return (normalized_quota_salt, anon_burst, anon_daily, signed_burst,
            signed_daily, global_daily, conversion_daily, conversion_bytes,
            conversion_pages, extra_base_urls)


#: Why a deployment runs on mock although it was meant to run live. Written
#: only by worker_config when it forces or defaults the mode; an ordinary mock
#: test double never carries one. member_grade_access refuses the mock max
#: grade for any app whose settings carry a reason.
MOCK_REASON_LIVE_DEADMAN = "live_deadman"
MOCK_REASON_RUNTIME_BINDING_MISSING = "runtime_binding_missing"


@dataclass(frozen=True)
class Settings:
    runtime_mode: str = "mock"
    b14_base_url: str | None = None
    # #5784: "binding" (default) reaches the Worker through the Service Binding;
    # "https" reaches the same contract over the Tunnel host. Nothing else about
    # the call changes, including the caller proof.
    b14_upstream_mode: str = "binding"
    b66_quote_base_url: str | None = None
    file_lane_origin: str | None = None
    file_lane_ticket_secret: str | None = field(default=None, repr=False)
    timeout_seconds: float = 600.0
    completed_timeout_seconds: float = 600.0
    live_enabled: bool = False
    web_provider: str = "off"
    firecrawl_api_key: str | None = field(default=None, repr=False)
    daum_rest_api_key: str | None = field(default=None, repr=False)
    tinyfish_api_key: str | None = field(default=None, repr=False)
    web_timeout_seconds: float = 30.0
    auth_mode: str = "off"
    public_base_url: str | None = None
    # #6850: reviewed extra browser origins that serve this app (the parallel
    # pages.dev entry). public_base_url stays the single authority for links,
    # MCP metadata and reset mails; these origins are only accepted as the
    # origin of a browser request and as a per-host login callback host.
    public_base_urls: tuple[str, ...] = ()
    google_client_id: str | None = field(default=None, repr=False)
    google_client_secret: str | None = field(default=None, repr=False)
    session_secret: str | None = field(default=None, repr=False)
    # #5121: PADIEM Custom credentials use their own encryption secret and key
    # purpose. The previous/legacy rings exist only for staged migration.
    byok_via_b14: bool = True
    custom_key_secret: str | None = field(default=None, repr=False)
    custom_key_previous_secrets: tuple[str, ...] = field(default=(), repr=False)
    custom_key_legacy_session_secrets: tuple[str, ...] = field(default=(), repr=False)
    session_max_age_seconds: int = 7 * 24 * 3600
    # #5115: padiem-glass loopback HTTP deployments set this False so the
    # session cookie survives the native CPython server on 127.0.0.1. The
    # Cloudflare deployment keeps the default True behind its TLS edge.
    cookie_secure: bool = True
    quota_salt: str | None = field(default=None, repr=False)
    anonymous_burst_limit: int = 4
    anonymous_daily_limit: int = 20
    user_burst_limit: int = 8
    user_daily_limit: int = 100
    global_daily_limit: int = 1000
    #: PDF→Markdown conversion policy by verified tier (see the module constants).
    conversion_daily_limits: dict[str, int] = field(
        default_factory=lambda: dict(_CONVERSION_DAILY_DEFAULTS)
    )
    conversion_max_bytes: dict[str, int] = field(
        default_factory=lambda: dict(_CONVERSION_BYTES_DEFAULTS)
    )
    conversion_max_pages: dict[str, int | None] = field(
        default_factory=lambda: dict(_CONVERSION_PAGES_DEFAULTS)
    )
    # #5573 stage 2: explicit local-run opt-in (PADIEM_LOCAL_DEV=1). Enables
    # loopback HTTP for the public base URL and the same-origin expectation.
    # Default False — every production deployment keeps the https-only rules.
    local_dev: bool = False
    # MCP's four arbitrary PC shell tools share one deployment switch. They
    # ship dark; Off hides them and refuses calls, except stop for an owned
    # active job. A deployment opts in with PADIEM_MCP_PC_SHELL_ENABLED=true.
    mcp_pc_shell_enabled: bool = False
    # #7076c: route pc_shell mode=user to the logged-in user helper (pipe). Default OFF.
    mcp_pc_shell_user_mode_enabled: bool = False
    # #7065: interactive sessions remain hidden until explicitly enabled.
    mcp_pc_session_enabled: bool = False
    chat_pc_session_enabled: bool = False
    feedback_daily_limit: int = 10
    feedback_max_chars: int = 4000
    site_feedback_daily_limit: int = 200
    # #7690: Lovetree 서버-서버 의견 수신 HMAC 비밀. 사이트 전용 이름으로만
    # 읽고, 값은 만들지 않는다(CTO가 채팅·러브트리 양쪽 서버에 같은 값을 넣는다).
    # 교체 기간 24시간 동안 이전 키를 함께 받아들인다.
    site_feedback_secret_lovetree: str | None = field(default=None, repr=False)
    site_feedback_secret_classroom: str | None = field(default=None, repr=False)
    site_feedback_secret_lovetree_previous: str | None = field(default=None, repr=False)
    # #7690 역방향: 운영센터 답글·상태를 러브트리로 보낸다. 값은 CTO가 넣어 준다.
    site_feedback_reply_secret_lovetree: str | None = field(default=None, repr=False)
    site_feedback_reply_url_lovetree: str | None = None
    lovetree_account_delete_url: str | None = None
    account_delete_rpc_secret: str | None = field(default=None, repr=False)
    # 공통 로그인(옵트인) 이메일 가입·로그인: padiem-auth가 Chat의 내부 확인
    # 경로를 부를 때 쓰는 서비스 간 v2 증명 시크릿의 수신 값.
    password_rpc_secret: str | None = field(default=None, repr=False)
    # #9378: the existing padiem-auth operator credential for persona-key mail adoption.
    auth_admin_secret: str | None = field(default=None, repr=False)
    # #7228 recovery: the receiver half of the host→Chat-Worker voice STT RPC.
    # The host holds the same value as a caller secret; the Worker keeps it as
    # a secret binding resolved in worker.py.
    voice_rpc_secret: str | None = field(default=None, repr=False)
    # #7078 step 3 (default OFF): when ON, Chat's own email password
    # login/registration endpoints stop accepting credentials and direct the
    # browser to the common login screen, where padiem-auth owns the flow and
    # calls Chat's internal /internal/password-verify. The internal RPC stays
    # available either way; nothing changes until a deployment opts in.
    email_login_via_shared: bool = False
    # External AI personal tokens live at most this many days. Newly minted
    # tokens carry expires_at; a pre-existing token without one is treated as
    # created_at + this many days instead of living forever.
    mcp_pat_ttl_days: int = 90
    # Internal audit H2 (2026-11-10): the request-time guard refuses a
    # compatibility cookie (no canonical session id) whose user row no longer
    # exists, and a production composition fails the start when its history
    # store cannot answer that check. Unset follows
    # PADIEM_CHAT_SESSION_USER_ROW_CHECK (unset = enforced); the test suite
    # turns it off explicitly in its own conftest.
    session_user_row_check: bool | None = None
    # #7078 B: request-time session check via padiem-auth ES256 local verify +
    # shared SQLite auth_validation_cache denylist without calling the legacy
    # Control Plane session authority. Appended last; default None -> False.
    local_verify_enabled: bool | None = None
    # Mail-proven restoration of a withdrawn Chat password credential (#7606).
    email_recovery_enabled: bool = False
    # Password find (#7679): the same mailed proof may also change the password
    # of a live credential. Does nothing unless the recovery switch is on too.
    password_find_enabled: bool = False
    # Optional "is this address yours" mail after a shared-login email signup
    # (#7679). Chat only sends the mail; nothing is stored here.
    email_confirmation_enabled: bool = False
    connector_account_shadow_enabled: bool = False
    # P5-D: answer the PC-path connector reads with the account key. Key mode
    # wins whenever it is on; without it the shadow switch (if on) only
    # records the comparison and every answer stays on the session key.
    connector_account_key_enabled: bool = False
    # #7542: separate switch for the PC connector-scope verdict. Off keeps
    # today's cross-check. On returns the single tenant check's answer while
    # the cross-check comparison is still journalled.
    pc_scope_tenant_only_enabled: bool = False
    connector_token_account_enabled: bool = False  # PC tools: a verified connector token proves the account
    # Set only when a Worker deployment fell back to mock (see
    # MOCK_REASON_*). None for every deliberate mock app, so the mock max
    # grade stays available to test doubles and local runs.
    mock_reason: str | None = None

    @classmethod
    def from_values(
        cls,
        runtime_mode: object = "mock",
        b14_base_url: object = None,
        timeout_seconds: object = 600.0,
        completed_timeout_seconds: object = 600.0,
        live_enabled: object = False,
        web_provider: object = "off",
        firecrawl_api_key: object = None,
        daum_rest_api_key: object = None,
        tinyfish_api_key: object = None,
        web_timeout_seconds: object = 30.0,
        auth_mode: object = "off",
        public_base_url: object = None,
        google_client_id: object = None,
        google_client_secret: object = None,
        session_secret: object = None,
        byok_via_b14: object = True,
        custom_key_secret: object = None,
        custom_key_previous_secrets: object = None,
        custom_key_legacy_session_secrets: object = None,
        session_max_age_seconds: object = 7 * 24 * 3600,
        cookie_secure: object = True,
        quota_salt: object = None,
        anonymous_burst_limit: object = 4,
        anonymous_daily_limit: object = 20,
        user_burst_limit: object = 8,
        user_daily_limit: object = 100,
        global_daily_limit: object = 1000,
        b66_quote_base_url: object = None,
        file_lane_origin: object = None,
        file_lane_ticket_secret: object = None,
        # #5784: appended last so every existing positional caller is untouched.
        b14_upstream_mode: object = None,
        b14_upstream_url: object = None,
        # #5573 stage 2: also appended last — the local-run opt-in.
        local_dev: object = None,
        # MCP pc_shell ships dark; appended last for the same positional safety.
        mcp_pc_shell_enabled: object = None,
        mcp_pc_shell_user_mode_enabled: object = None,
        # Shared account deletion RPC uses the existing v2 service HMAC envelope.
        lovetree_account_delete_url: object = None,
        account_delete_rpc_secret: object = None,
        # #6850: appended last so every existing positional caller is untouched.
        public_base_urls: object = None,
        # 공통 로그인 이메일 확인 RPC 시크릿. appended last for the same reason.
        password_rpc_secret: object = None,
        auth_admin_secret: object = None,
        voice_rpc_secret: object = None,
        # #7078 step 3: appended last; default OFF keeps today's behavior.
        email_login_via_shared: object = None,
        session_user_row_check: object = None,
        # External AI personal token TTL; appended last for the same reason.
        mcp_pat_ttl_days: object = None,
        # PDF→Markdown conversion policy per grade (object or JSON text).
        conversion_daily_limits: object = None,
        conversion_max_bytes: object = None,
        conversion_max_pages: object = None,
        # #7078 B: appended last; default OFF keeps existing guard behavior.
        local_verify_enabled: object = None,
        email_recovery_enabled: object = None,
        password_find_enabled: object = None,
        email_confirmation_enabled: object = None,
        mcp_pc_session_enabled: object = None,
        chat_pc_session_enabled: object = None,
        feedback_daily_limit: object = "10",
        feedback_max_chars: object = "4000",
        site_feedback_daily_limit: object = "200",
        site_feedback_secret_lovetree: object = None,
        site_feedback_secret_classroom: object = None,
        site_feedback_secret_lovetree_previous: object = None,
        site_feedback_reply_secret_lovetree: object = None,
        site_feedback_reply_url_lovetree: object = None,
        connector_account_shadow_enabled: object = None,
        connector_account_key_enabled: object = None,
        pc_scope_tenant_only_enabled: object = None,
        connector_token_account_enabled: object = None,
    ) -> "Settings":
        (mode, local, shell_enabled, shell_user_enabled, session_enabled,
         chat_session_enabled) = _values_runtime_flags(
            runtime_mode=runtime_mode, local_dev=local_dev,
            mcp_pc_shell_enabled=mcp_pc_shell_enabled,
            mcp_pc_shell_user_mode_enabled=mcp_pc_shell_user_mode_enabled,
            mcp_pc_session_enabled=mcp_pc_session_enabled,
            chat_pc_session_enabled=chat_pc_session_enabled,
        )
        (base, upstream, b66_quote, timeout, completed_timeout, live) = (
            _values_b14_and_timeouts(
                mode=mode, b14_base_url=b14_base_url,
                b14_upstream_mode=b14_upstream_mode,
                b14_upstream_url=b14_upstream_url,
                b66_quote_base_url=b66_quote_base_url,
                timeout_seconds=timeout_seconds,
                completed_timeout_seconds=completed_timeout_seconds,
                live_enabled=live_enabled,
            )
        )
        (web, firecrawl_key, daum_key, tinyfish_key, web_timeout) = (
            _values_web_search(
                web_provider=web_provider, firecrawl_api_key=firecrawl_api_key,
                daum_rest_api_key=daum_rest_api_key,
                tinyfish_api_key=tinyfish_api_key,
                web_timeout_seconds=web_timeout_seconds,
            )
        )
        (auth, public, client_id, client_secret, secret, custom_key,
         previous_custom_keys, legacy_custom_keys, max_age,
         cookie_secure_value) = _values_auth_session(
            auth_mode=auth_mode, public_base_url=public_base_url, local=local,
            google_client_id=google_client_id,
            google_client_secret=google_client_secret,
            session_secret=session_secret, custom_key_secret=custom_key_secret,
            custom_key_previous_secrets=custom_key_previous_secrets,
            custom_key_legacy_session_secrets=custom_key_legacy_session_secrets,
            session_max_age_seconds=session_max_age_seconds,
            cookie_secure=cookie_secure,
        )
        (normalized_quota_salt, anon_burst, anon_daily, signed_burst,
         signed_daily, global_daily, conversion_daily, conversion_bytes,
         conversion_pages, extra_base_urls) = _values_limits_document(
            quota_salt=quota_salt, anonymous_burst_limit=anonymous_burst_limit,
            anonymous_daily_limit=anonymous_daily_limit,
            user_burst_limit=user_burst_limit, user_daily_limit=user_daily_limit,
            global_daily_limit=global_daily_limit,
            conversion_daily_limits=conversion_daily_limits,
            conversion_max_bytes=conversion_max_bytes,
            conversion_max_pages=conversion_max_pages,
            public_base_urls=public_base_urls, public=public, local=local,
        )
        return cls(
            runtime_mode=mode,
            file_lane_origin=_normalize_base_url(str(file_lane_origin), https_only=True, root_only=True) if file_lane_origin else None,
            file_lane_ticket_secret=_optional_secret(file_lane_ticket_secret, name="file_lane_ticket_secret"),
            b14_base_url=base,
            b14_upstream_mode=upstream.mode,
            b66_quote_base_url=b66_quote,
            timeout_seconds=timeout,
            completed_timeout_seconds=completed_timeout,
            live_enabled=live,
            web_provider=web,
            firecrawl_api_key=firecrawl_key,
            daum_rest_api_key=daum_key,
            tinyfish_api_key=tinyfish_key,
            web_timeout_seconds=web_timeout,
            auth_mode=auth,
            public_base_url=public,
            public_base_urls=tuple(extra_base_urls),
            google_client_id=client_id,
            google_client_secret=client_secret,
            session_secret=secret,
            byok_via_b14=_strict_bool(
                {"on": "true", "off": "false"}.get(
                    str(byok_via_b14).strip().lower(), byok_via_b14
                ),
                name="BYOK_VIA_B14",
            ),
            custom_key_secret=custom_key,
            custom_key_previous_secrets=previous_custom_keys,
            custom_key_legacy_session_secrets=legacy_custom_keys,
            session_max_age_seconds=max_age,
            cookie_secure=cookie_secure_value,
            quota_salt=normalized_quota_salt,
            anonymous_burst_limit=anon_burst,
            anonymous_daily_limit=anon_daily,
            user_burst_limit=signed_burst,
            user_daily_limit=signed_daily,
            global_daily_limit=global_daily,
            conversion_daily_limits={
                **_CONVERSION_DAILY_DEFAULTS,
                **conversion_daily,
            },
            conversion_max_bytes={
                **_CONVERSION_BYTES_DEFAULTS,
                **conversion_bytes,
            },
            conversion_max_pages={
                **_CONVERSION_PAGES_DEFAULTS,
                **conversion_pages,
            },
            local_dev=local,
            mcp_pc_shell_enabled=shell_enabled,
            mcp_pc_shell_user_mode_enabled=shell_user_enabled,
            mcp_pc_session_enabled=session_enabled,
            chat_pc_session_enabled=chat_session_enabled,
            feedback_daily_limit=_bounded_int(feedback_daily_limit, name="PADIEM_CHAT_FEEDBACK_DAILY_LIMIT"),
            feedback_max_chars=_bounded_int(feedback_max_chars, name="PADIEM_CHAT_FEEDBACK_MAX_CHARS"),
            site_feedback_daily_limit=_bounded_int(site_feedback_daily_limit, name="PADIEM_CHAT_SITE_FEEDBACK_DAILY_LIMIT"),
            site_feedback_secret_lovetree=_optional_secret(site_feedback_secret_lovetree, name="PADIEM_SITE_FEEDBACK_SECRET_LOVETREE"),
            site_feedback_secret_classroom=_optional_secret(site_feedback_secret_classroom, name="PADIEM_SITE_FEEDBACK_SECRET_CLASSROOM"),
            site_feedback_secret_lovetree_previous=_optional_secret(site_feedback_secret_lovetree_previous, name="PADIEM_SITE_FEEDBACK_SECRET_LOVETREE_PREVIOUS"),
            # #7690 역방향: 러브트리 ingest 주소는 HTTPS만 받고, 비밀은 없으면 None이다.
            site_feedback_reply_secret_lovetree=_optional_secret(site_feedback_reply_secret_lovetree, name="PADIEM_SITE_FEEDBACK_REPLY_SECRET_LOVETREE"),
            site_feedback_reply_url_lovetree=(
                _normalize_base_url(str(site_feedback_reply_url_lovetree), https_only=True)
                if site_feedback_reply_url_lovetree else None
            ),
            lovetree_account_delete_url=(
                _normalize_base_url(str(lovetree_account_delete_url), https_only=True)
                if lovetree_account_delete_url else None
            ),
            account_delete_rpc_secret=_optional_secret(
                account_delete_rpc_secret, name="PADIEM_CHAT_ACCOUNT_DELETE_RPC_SECRET"
            ),
            password_rpc_secret=_optional_secret(
                password_rpc_secret, name="PADIEM_CHAT_PASSWORD_RPC_SECRET"
            ),
            auth_admin_secret=_optional_secret(
                auth_admin_secret, name="PADIEM_AUTH_ADMIN_SECRET"
            ),
            voice_rpc_secret=_optional_secret(
                voice_rpc_secret, name="PADIEM_CHAT_VOICE_RPC_SECRET"
            ),
            email_login_via_shared=(
                _strict_bool(
                    email_login_via_shared,
                    name="PADIEM_CHAT_EMAIL_LOGIN_VIA_SHARED",
                )
                if email_login_via_shared is not None
                else False
            ),
            session_user_row_check=(
                _strict_bool(
                    session_user_row_check,
                    name="PADIEM_CHAT_SESSION_USER_ROW_CHECK",
                )
                if session_user_row_check is not None
                else None
            ),
            mcp_pat_ttl_days=(
                _bounded_int(mcp_pat_ttl_days, name="PADIEM_MCP_PAT_TTL_DAYS", minimum=1, maximum=3650)
                if mcp_pat_ttl_days is not None
                else 90
            ),
            local_verify_enabled=(
                _strict_bool(
                    local_verify_enabled,
                    name="PADIEM_CHAT_LOCAL_VERIFY_ENABLED",
                )
                if local_verify_enabled is not None
                else None
            ),
            email_recovery_enabled=(
                _strict_bool(email_recovery_enabled, name="PADIEM_AUTH_EMAIL_RECOVERY_ENABLED")
                if email_recovery_enabled is not None else False
            ),
            password_find_enabled=(
                _strict_bool(password_find_enabled, name="PADIEM_AUTH_PASSWORD_FIND_ENABLED")
                if password_find_enabled is not None else False
            ),
            email_confirmation_enabled=(
                _strict_bool(email_confirmation_enabled, name="PADIEM_AUTH_EMAIL_CONFIRMATION_ENABLED")
                if email_confirmation_enabled is not None else False
            ),
            connector_account_shadow_enabled=(
                _strict_bool(connector_account_shadow_enabled, name="PADIEM_CHAT_CONNECTOR_ACCOUNT_SHADOW_ENABLED")
                if connector_account_shadow_enabled is not None else False
            ),
            connector_account_key_enabled=(
                _strict_bool(connector_account_key_enabled, name="PADIEM_CHAT_CONNECTOR_ACCOUNT_KEY_ENABLED")
                if connector_account_key_enabled is not None else False
            ),
            pc_scope_tenant_only_enabled=(
                _strict_bool(pc_scope_tenant_only_enabled, name="PADIEM_CHAT_PC_SCOPE_TENANT_ONLY_ENABLED")
                if pc_scope_tenant_only_enabled is not None else False
            ),
            connector_token_account_enabled=connector_token_account_enabled is not None and _strict_bool(
                connector_token_account_enabled, name="PADIEM_CHAT_CONNECTOR_TOKEN_ACCOUNT_ENABLED"),
        )

    @classmethod
    def from_env(cls) -> "Settings":
        runtime_mode = os.getenv("PADIEM_CHAT_RUNTIME_MODE", "mock")
        # A real B14 session defaults to the Owner's two-provider search policy.
        # An explicitly configured provider (including "off") wins; mock and
        # offline default to off, preserving zero-network development runs.
        configured_provider = os.getenv("PADIEM_CHAT_WEB_PROVIDER")
        live_enabled = os.getenv("PADIEM_CHAT_LIVE_ENABLED", "false")
        default_provider = (
            "tinyfish_daum"
            if runtime_mode.strip().lower() == "b14"
            and live_enabled.strip().lower() == "true"
            else "off"
        )
        return cls.from_values(
            runtime_mode=runtime_mode,
            file_lane_origin=os.getenv("PADIEM_CHAT_FILE_LANE_ORIGIN"),
            file_lane_ticket_secret=os.getenv("PADIEM_CHAT_FILE_LANE_TICKET_SECRET"),
            b14_base_url=os.getenv("PADIEM_CHAT_B14_BASE_URL"),
            b14_upstream_mode=os.getenv("B14_UPSTREAM_MODE"),
            b14_upstream_url=os.getenv("B14_UPSTREAM_URL"),
            b66_quote_base_url=os.getenv("PADIEM_CHAT_B66_QUOTE_BASE_URL"),
            timeout_seconds=os.getenv("PADIEM_CHAT_TIMEOUT_SECONDS", "600"),
            completed_timeout_seconds=os.getenv("PADIEM_CHAT_COMPLETED_TIMEOUT_SECONDS", "600"),
            live_enabled=os.getenv("PADIEM_CHAT_LIVE_ENABLED", "false"),
            web_provider=(default_provider if configured_provider is None else configured_provider),
            firecrawl_api_key=os.getenv("FIRECRAWL_API_KEY"),
            daum_rest_api_key=os.getenv("PADIEM_CHAT_DAUM_REST_API_KEY"),
            tinyfish_api_key=os.getenv("TINYFISH_API_KEY"),
            web_timeout_seconds=os.getenv("PADIEM_CHAT_WEB_TIMEOUT_SECONDS", "30"),
            auth_mode=os.getenv("PADIEM_CHAT_AUTH_MODE", "off"),
            public_base_url=os.getenv("PADIEM_CHAT_PUBLIC_BASE_URL"),
            public_base_urls=os.getenv("PADIEM_CHAT_PUBLIC_BASE_URLS"),
            google_client_id=os.getenv("PADIEM_CHAT_GOOGLE_CLIENT_ID"),
            google_client_secret=os.getenv("PADIEM_CHAT_GOOGLE_CLIENT_SECRET"),
            session_secret=os.getenv("PADIEM_CHAT_SESSION_SECRET"),
            byok_via_b14=os.getenv("BYOK_VIA_B14", "true"),
            custom_key_secret=os.getenv("PADIEM_CHAT_CUSTOM_KEY_SECRET"),
            custom_key_previous_secrets=os.getenv(
                "PADIEM_CHAT_CUSTOM_KEY_PREVIOUS_SECRETS"
            ),
            custom_key_legacy_session_secrets=os.getenv(
                "PADIEM_CHAT_CUSTOM_KEY_LEGACY_SESSION_SECRETS"
            ),
            session_max_age_seconds=os.getenv("PADIEM_CHAT_SESSION_MAX_AGE_SECONDS", str(7 * 24 * 3600)),
            cookie_secure=os.getenv("PADIEM_CHAT_COOKIE_SECURE", "true"),
            quota_salt=os.getenv("PADIEM_CHAT_QUOTA_SALT"),
            anonymous_burst_limit=os.getenv("PADIEM_CHAT_ANONYMOUS_BURST_LIMIT", "4"),
            anonymous_daily_limit=os.getenv("PADIEM_CHAT_ANONYMOUS_DAILY_LIMIT", "20"),
            user_burst_limit=os.getenv("PADIEM_CHAT_USER_BURST_LIMIT", "8"),
             user_daily_limit=os.getenv("PADIEM_CHAT_USER_DAILY_LIMIT", "100"),
             global_daily_limit=os.getenv("PADIEM_CHAT_GLOBAL_DAILY_LIMIT", "1000"),
             conversion_daily_limits=os.getenv("PADIEM_CHAT_CONVERSION_DAILY_LIMITS"),
             conversion_max_bytes=os.getenv("PADIEM_CHAT_CONVERSION_MAX_BYTES"),
             conversion_max_pages=os.getenv("PADIEM_CHAT_CONVERSION_MAX_PAGES"),
             local_dev=os.getenv("PADIEM_LOCAL_DEV"),
            mcp_pc_shell_enabled=os.getenv("PADIEM_MCP_PC_SHELL_ENABLED"),
            mcp_pc_shell_user_mode_enabled=os.getenv("PADIEM_MCP_PC_SHELL_USER_MODE"),
            mcp_pc_session_enabled=os.getenv("PADIEM_MCP_PC_SESSION_ENABLED"),
            chat_pc_session_enabled=os.getenv("PADIEM_CHAT_PC_SESSION_ENABLED"),
feedback_daily_limit=os.getenv("PADIEM_CHAT_FEEDBACK_DAILY_LIMIT", "10"),
             feedback_max_chars=os.getenv("PADIEM_CHAT_FEEDBACK_MAX_CHARS", "4000"),
             site_feedback_daily_limit=os.getenv("PADIEM_CHAT_SITE_FEEDBACK_DAILY_LIMIT", "200"),
             site_feedback_secret_lovetree=os.getenv("PADIEM_SITE_FEEDBACK_SECRET_LOVETREE"),
             site_feedback_secret_classroom=os.getenv("PADIEM_SITE_FEEDBACK_SECRET_CLASSROOM"),
             site_feedback_secret_lovetree_previous=os.getenv("PADIEM_SITE_FEEDBACK_SECRET_LOVETREE_PREVIOUS"),
             site_feedback_reply_secret_lovetree=os.getenv("PADIEM_SITE_FEEDBACK_REPLY_SECRET_LOVETREE"),
             site_feedback_reply_url_lovetree=os.getenv("PADIEM_SITE_FEEDBACK_REPLY_URL_LOVETREE"),
            email_login_via_shared=os.getenv("PADIEM_CHAT_EMAIL_LOGIN_VIA_SHARED"),
            mcp_pat_ttl_days=os.getenv("PADIEM_MCP_PAT_TTL_DAYS", "90"),
            lovetree_account_delete_url=os.getenv("PADIEM_CHAT_LOVETREE_ACCOUNT_DELETE_URL"),
            account_delete_rpc_secret=os.getenv("PADIEM_CHAT_ACCOUNT_DELETE_RPC_SECRET"),
            password_rpc_secret=os.getenv("PADIEM_CHAT_PASSWORD_RPC_SECRET"),
            auth_admin_secret=os.getenv("PADIEM_AUTH_ADMIN_SECRET"),
            voice_rpc_secret=os.getenv("PADIEM_CHAT_VOICE_RPC_SECRET"),
            local_verify_enabled=os.getenv("PADIEM_CHAT_LOCAL_VERIFY_ENABLED"),
            email_recovery_enabled=os.getenv("PADIEM_AUTH_EMAIL_RECOVERY_ENABLED"),
            password_find_enabled=os.getenv("PADIEM_AUTH_PASSWORD_FIND_ENABLED"),
            email_confirmation_enabled=os.getenv("PADIEM_AUTH_EMAIL_CONFIRMATION_ENABLED"),
            connector_account_shadow_enabled=os.getenv("PADIEM_CHAT_CONNECTOR_ACCOUNT_SHADOW_ENABLED"),
            connector_account_key_enabled=os.getenv("PADIEM_CHAT_CONNECTOR_ACCOUNT_KEY_ENABLED"),
            pc_scope_tenant_only_enabled=os.getenv("PADIEM_CHAT_PC_SCOPE_TENANT_ONLY_ENABLED"),
            connector_token_account_enabled=os.getenv("PADIEM_CHAT_CONNECTOR_TOKEN_ACCOUNT_ENABLED"),
        )
