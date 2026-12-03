"""Owner one-step Provider registration (#9346).

The model console could already save a Provider row, write a key into a slot
and probe a fully described model, each as its own step with a slot number the
Owner picked by hand. This route is the first part of the Owner's flow in one
call: Provider address and key, one live call, then save.

* The key is tried before anything is stored. The call spends the value this
  request holds in memory. A failed call writes no slot, no overlay row and no
  Provider registration; the answer carries the stage, the Provider's HTTP
  status and the Provider's own error text with the key removed.
* A new Provider gets a new slot: one past every slot number this host already
  knows, so a registration never overwrites another Provider's key and there is
  no upper bound. Re-registering a Provider that alone owns its slot rotates
  that slot.
* The key value never leaves the write. Responses, audit lines and logs carry
  the slot name, the length and the last four characters only.

Only the chat-completions wire format is accepted: it is the one the platform
adapter serves from a registry row alone, so a Provider this route saves is a
Provider B14 can call without a code change.
"""

from __future__ import annotations

import logging
import re
import threading
from typing import Any
from urllib.parse import urlparse

from starlette.requests import Request
from starlette.routing import Route, Router

from app.pilot import model_admin_ops as ops

PROVIDER_REGISTER_PATH = "/v1/admin/model-ops/provider-register"
WIRE_FORMATS = frozenset({"chat_completions"})

_FIELDS = frozenset({"provider", "api_key", "test_model"})
_PROVIDER_FIELDS = frozenset({
    "provider_id", "base_origin", "allowed_hosts", "wire_format", "extra_headers", "enabled",
})
_ORIGIN = re.compile(r"\Ahttps://[A-Za-z0-9.-]+(?::\d+)?(?:/[A-Za-z0-9._~/-]*)?\Z")
_HOST = re.compile(r"\A[A-Za-z0-9.-]+\Z")
_CODE = re.compile(r"\A[A-Za-z0-9_.:-]{1,64}\Z")  # tier-limit-keep: 1 strict code token format
_LONG_TOKEN = re.compile(r"[A-Za-z0-9_+/=-]{24,}")  # tier-limit-keep: 1 hide key-shaped echoes
_SPACES = re.compile(r"\s+")
_MASK = "[가림]"
_TEST_PROMPT = "한국어로 '통과'라고만 답하세요."
_ECHO_WINDOW = 8  # tier-limit-keep: 1 hide partial key echoes in Provider errors
_TEXT_SHOWN = 300  # tier-limit-keep: 3 relay keeps error text short and readable
_LOG = logging.getLogger(__name__)

# Tests replace this with an httpx.MockTransport; production uses httpx's own.
_TRANSPORT: Any = None
# Slot choice, slot write and overlay save happen as one step per process, so
# two registrations can never pick the same new slot number.
_register_lock = threading.Lock()


def _refuse(code: str, message: str, *, status: int = 400):
    return ops._error(code, message, status=status)


def _masked(text: Any, value: str) -> str:
    """Provider text with the key, any piece of it and anything key-shaped hidden."""
    if not isinstance(text, str):
        return ""
    cleaned = text.replace(value, _MASK)
    for start in range(max(len(value) - _ECHO_WINDOW + 1, 0)):
        piece = value[start:start + _ECHO_WINDOW]
        if piece in cleaned:
            cleaned = cleaned.replace(piece, _MASK)
    cleaned = _LONG_TOKEN.sub(
        lambda match: _MASK if re.search(r"\d", match.group(0)) else match.group(0), cleaned,
    )
    return _SPACES.sub(" ", cleaned).strip()[:_TEXT_SHOWN]


def _upstream_error(response: Any, value: str) -> dict[str, Any]:
    try:
        body = response.json()
    except Exception:
        body = None
    message: Any = None
    code: Any = None
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        message = error.get("message")
        code = error.get("code") or error.get("type")
    elif isinstance(error, str):
        message = error
    elif isinstance(body, dict):
        message = body.get("message") or body.get("detail")
    if body is None:
        message = response.text
    shown: dict[str, Any] = {"upstream_message": _masked(message, value)}
    if isinstance(code, str) and _CODE.fullmatch(code) and value not in code:
        shown["upstream_code"] = code
    return shown


async def _try_key(origin: str, value: str, headers: dict[str, str],
                   test_model: str | None) -> dict[str, Any]:
    """One live call with the in-memory key; the outcome only, never the key."""
    import httpx

    from app.pilot.b14_timeout_policy import build_provider_http_timeout

    sent = {**headers, "Authorization": "Bearer " + value, "Accept": "application/json"}
    stage = "chat" if test_model else "models"
    options: dict[str, Any] = {"timeout": build_provider_http_timeout(), "follow_redirects": False}
    if _TRANSPORT is not None:
        options["transport"] = _TRANSPORT
    try:
        async with httpx.AsyncClient(**options) as client:
            if test_model:
                response = await client.post(origin + "/chat/completions", headers=sent, json={
                    "model": test_model,
                    "messages": [{"role": "user", "content": _TEST_PROMPT}],
                    "max_tokens": ops._MAX_PROBE_TOKENS,
                })
            else:
                response = await client.get(origin + "/models", headers=sent)
    except Exception as exc:
        return {"status": "BLOCKED", "stage": "connect", "reason": "provider_unreachable",
                "detail": type(exc).__name__}
    status = int(response.status_code)
    if not 200 <= status < 300:
        reason = "provider_key_rejected" if status in (401, 403) else "provider_http_error"
        return {"status": "BLOCKED", "stage": stage, "reason": reason, "http_status": status,
                **_upstream_error(response, value)}
    try:
        body = response.json()
    except Exception:
        body = None
    if test_model:
        answer = ops._first_text(body) if isinstance(body, dict) else ""
        if not answer.strip():
            return {"status": "BLOCKED", "stage": stage, "reason": "empty_answer",
                    "http_status": status}
        return {"status": "PASS", "stage": stage, "http_status": status,
                "sample": _masked(answer, value)}
    rows = body.get("data") if isinstance(body, dict) else None
    if not isinstance(rows, list):
        return {"status": "BLOCKED", "stage": stage, "reason": "provider_response_invalid",
                "http_status": status}
    ids = sorted({
        row["id"] for row in rows
        if isinstance(row, dict) and isinstance(row.get("id"), str) and value not in row["id"]
    })
    return {"status": "PASS", "stage": stage, "http_status": status,
            "models_count": len(rows), "model_ids": ids}


def _slot_for(provider_id: str, providers: dict[str, Any]) -> tuple[int, bool]:
    """(slot number, rotated): the Provider's own slot, or one past every known slot."""
    from app.pilot.credential_slots_admin import governed_slot_numbers

    shared = ops._providers_by_slot(providers)
    entry = providers.get(provider_id)
    if isinstance(entry, dict) and entry.get("credential_source") == "platform_secret":
        number = ops._slot_number(entry.get("credential_binding_name"))
        if number is not None and shared.get(number) == 1:
            return number, True
    known = set(governed_slot_numbers()) | set(shared)
    return max(known, default=0) + 1, False


def _provider_row(provider_id: str, raw: dict[str, Any]) -> tuple[dict[str, Any] | None, Any]:
    """The overlay row without its slot, or a closed refusal. Nothing is called."""
    from app.pilot.model_registry_file import ModelRegistryError, _validated_headers
    from app.pilot.platform_secrets import CredentialSource, PlatformProviderSpec

    origin = raw.get("base_origin")
    if not isinstance(origin, str) or _ORIGIN.fullmatch(origin.strip()) is None:
        return None, _refuse("provider_origin_invalid", "주소는 공개 https:// 주소여야 합니다.")
    origin = origin.strip().rstrip("/")
    hosts = raw.get("allowed_hosts")
    if hosts is None:
        hosts = [urlparse(origin).hostname or ""]
    if (not isinstance(hosts, list) or not hosts
            or any(not isinstance(h, str) or _HOST.fullmatch(h) is None for h in hosts)):
        return None, _refuse("provider_hosts_invalid", "허용 호스트를 확인해 주세요.")
    enabled = raw.get("enabled", True)
    if type(enabled) is not bool:
        return None, _refuse("provider_enabled_invalid", "켜기 값을 확인해 주세요.")
    headers = raw.get("extra_headers") or {}
    try:
        _validated_headers(headers or None)
    except ModelRegistryError:
        return None, _refuse("provider_headers_invalid", "추가 헤더를 확인해 주세요.")
    if not isinstance(headers, dict):
        return None, _refuse("provider_headers_invalid", "추가 헤더를 확인해 주세요.")
    try:
        PlatformProviderSpec(
            provider_id=provider_id,
            credential_source=CredentialSource.PLATFORM_SECRET,
            credential_binding_name="PADIEM_B14_CREDENTIAL_01",
            base_origin=origin,
            allowed_hosts=tuple(hosts),
            extra_headers=tuple(headers.items()),
        )
    except (TypeError, ValueError):
        return None, _refuse("provider_origin_invalid", "주소는 공개 https:// 주소여야 합니다.")
    row: dict[str, Any] = {
        "base_origin": origin,
        "allowed_hosts": list(hosts),
        "credential_source": "platform_secret",
        "enabled": enabled,
    }
    if headers:
        row["extra_headers"] = dict(headers)
    return row, None


def _audit_blocked(entry: dict[str, Any]) -> None:
    try:
        ops._append_audit({"action": "provider_register", "result": "blocked", **entry})
    except OSError:
        # Nothing was stored, so the answer below stays true without the line.
        _LOG.warning("provider_register_audit_unwritten result=blocked")


def _store(provider_id: str, row: dict[str, Any], value: str, test: dict[str, Any]):
    with _register_lock:
        try:
            registry = ops._registry().read_registry()
        except Exception:
            return ops._error("b14_model_registry_unavailable", "모델 등록 정보를 읽지 못했습니다.",
                              status=503)
        number, rotated = _slot_for(provider_id, registry["providers"])
        written, refusal = ops._write_slot(number, value)
        if refusal is not None:
            return refusal
        saved = {**row, "credential_binding_name": written["slot"]}
        with ops._write_lock:
            try:
                effective = ops._registry().write_overlay({"providers": {provider_id: saved}})
                ops._install(effective)
            except Exception:
                _audit_blocked({"provider_id": provider_id, "slot_number": number,
                                "reason": "provider_save_failed"})
                return ops._error(
                    "provider_save_failed",
                    "키는 " + written["slot"] + " 칸에 저장했지만 프로바이더는 저장하지 못했습니다.",
                    status=503,
                )
        try:
            ops._append_audit({
                "action": "provider_register", "result": "pass", "provider_id": provider_id,
                "slot_number": number, "last4": written["last4"], "length": written["length"],
                "stage": test["stage"], "rotated": rotated,
            })
        except OSError:
            return ops._error("provider_register_audit_failed",
                              "감사 기록을 남기지 못했습니다. 키와 프로바이더는 저장되었습니다.",
                              status=503)
    return ops._ok({
        "registered": True, "provider_id": provider_id, **written, "rotated": rotated,
        "provider_count": len(effective["providers"]), "test": test,
    })


async def provider_register(request: Request):
    guard = await ops._guard(request)
    if guard is not None:
        return guard
    payload, invalid = await ops._json_body(request)
    if invalid is not None:
        return invalid
    if set(payload) - _FIELDS:
        return _refuse("provider_register_unknown_field", "허용되지 않은 항목이 있습니다.")
    raw = payload.get("provider")
    if not isinstance(raw, dict):
        return _refuse("provider_invalid", "프로바이더 정보를 확인해 주세요.")
    if set(raw) - _PROVIDER_FIELDS:
        return _refuse("provider_unknown_field", "허용되지 않은 항목이 있습니다.")
    if raw.get("wire_format", "chat_completions") not in WIRE_FORMATS:
        return _refuse("provider_format_unsupported",
                       "지금은 /chat/completions 형식만 등록할 수 있습니다.")
    provider_id = raw.get("provider_id")
    if not isinstance(provider_id, str) or ops._IDENTIFIER.fullmatch(provider_id) is None:
        return _refuse("provider_id_invalid", "프로바이더 ID를 확인해 주세요.")
    value = payload.get("api_key")
    if not isinstance(value, str) or ops._KEY_VALUE.fullmatch(value) is None:
        return _refuse("credential_value_invalid",
                       "키 값 형식을 확인해 주세요. 공백 없는 8~4096자여야 합니다.")
    from app.pilot.platform_secrets import looks_like_placeholder

    if looks_like_placeholder(value):
        return _refuse("credential_value_placeholder", "예시 값은 저장할 수 없습니다.")
    test_model = payload.get("test_model") or None
    if test_model is not None and (
        not isinstance(test_model, str) or ops._IDENTIFIER.fullmatch(test_model) is None
    ):
        return _refuse("test_model_invalid", "시험 모델 이름을 확인해 주세요.")
    row, refusal = _provider_row(provider_id, raw)
    if refusal is not None:
        return refusal
    # Refuse a host that cannot store the key before the Provider is called.
    try:
        registry = ops._registry().read_registry()
    except Exception:
        return ops._error("b14_model_registry_unavailable", "모델 등록 정보를 읽지 못했습니다.",
                          status=503)
    candidate, _ = _slot_for(provider_id, registry["providers"])
    refusal = ops._slot_write_refusal(ops._slot_binding(candidate))
    if refusal is not None:
        return refusal

    test = await _try_key(row["base_origin"], value, row.get("extra_headers") or {}, test_model)
    if test["status"] != "PASS":
        _audit_blocked({"provider_id": provider_id, "stage": test["stage"],
                        "reason": test["reason"], "http_status": test.get("http_status")})
        return ops._ok({"registered": False, "provider_id": provider_id, "test": test})
    return _store(provider_id, row, value, test)


router = Router(routes=[Route(PROVIDER_REGISTER_PATH, provider_register, methods=["POST"])])
