"""Test and register a company provider with the existing B14 key slots."""

from __future__ import annotations

import logging
import threading
from typing import Any

from starlette.requests import Request
from starlette.routing import Route, Router

from app.pilot import model_admin_ops as ops
from app.pilot.model_admin_probe import CHAT_COMPLETIONS, check_connection
from app.pilot.swallowed_failure_log import log_swallowed_failure

PROVIDER_REGISTER_PATH = "/v1/admin/model-ops/provider-register"
_FIELDS = frozenset({"provider", "api_key", "test_model", "actor_id", "fallback"})
_FALLBACK_TIERS = ("free", "plus", "pro", "max")
_PROVIDER_FIELDS = frozenset({
    "provider_id", "display_name", "base_origin", "allowed_hosts", "wire_format", "extra_headers", "enabled",
})
_LOG = logging.getLogger(__name__)

# Tests replace this with an httpx.MockTransport; production uses httpx's own.
_TRANSPORT: Any = None
# Slot choice, slot write and overlay save happen as one step per process, so
# two registrations can never pick the same new slot number.
_register_lock = threading.Lock()


def _refuse(code: str, message: str, *, status: int = 400):
    return ops._error(code, message, status=status)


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


def _provider_row(provider_id: str, raw: dict) -> tuple[dict | None, Any]:
    """Validate the same adapter configuration as the slot-based provider form."""
    from app.pilot.model_registry_file import ModelRegistryError, _validated_headers
    from app.pilot.platform_secrets import CredentialSource, PlatformProviderSpec

    cleaned, reason = ops._clean_provider({
        **raw, "wire_format": raw.get("wire_format", CHAT_COMPLETIONS),
        "credential_source": "platform_secret", "credential_binding_name": ops._slot_binding(1),
    })
    if cleaned is None:
        return None, _refuse(reason, "프로바이더 정보를 확인해 주세요.")
    row = cleaned["row"]
    try:
        headers = _validated_headers(row.get("extra_headers"))
    except ModelRegistryError:
        return None, _refuse("provider_headers_invalid", "추가 헤더를 확인해 주세요.")
    try:
        PlatformProviderSpec(
            provider_id=provider_id,
            credential_source=CredentialSource.PLATFORM_SECRET,
            credential_binding_name=row["credential_binding_name"],
            base_origin=row["base_origin"],
            allowed_hosts=tuple(row["allowed_hosts"]),
            extra_headers=tuple(headers.items()),
        )
    except (TypeError, ValueError):
        return None, _refuse("provider_origin_invalid", "주소는 공개 https:// 주소여야 합니다.")
    return row, None


def _clean_fallback(raw: Any) -> tuple[dict[str, Any] | None, Any]:
    """#9864 PR2: the optional last-fallback placement, validated up front.

    ``tiers`` names the grades receiving the fallback; the model remains
    hidden from member selection and is not a default candidate.
    """
    refusal = _refuse("provider_fallback_invalid", "대체 후보 정보를 확인해 주세요.")
    if not isinstance(raw, dict) or set(raw) - {"tiers", "upstream_model", "display_name"}:
        return None, refusal
    tiers, upstream = raw.get("tiers"), raw.get("upstream_model")
    if (
        not isinstance(tiers, list) or not tiers
        or any(not isinstance(tier, str) or tier not in _FALLBACK_TIERS for tier in tiers)
        or len(set(tiers)) != len(tiers)
        or not isinstance(upstream, str) or ops._IDENTIFIER.fullmatch(upstream) is None
    ):
        return None, refusal
    display_name = raw.get("display_name")
    if display_name is not None and (
        not isinstance(display_name, str) or not display_name.strip()
        or not display_name.isprintable()
    ):
        return None, refusal
    return {"tiers": list(tiers), "upstream_model": upstream,
            "display_name": display_name}, None


def _fallback_model_row(provider_id: str, saved: dict, fallback: dict) -> dict:
    upstream = fallback["upstream_model"]
    return {
        "id": f"{provider_id}/{upstream}",
        "provider_id": provider_id,
        "upstream_model": upstream,
        "display_name": fallback.get("display_name") or upstream,
        "provider_name": saved.get("display_name", provider_id),
        "capabilities": ["chat"],
        "context_window": 0,
        "input_price_usd_per_1m": None,
        "output_price_usd_per_1m": None,
        "source": saved["base_origin"],
        "source_checked_at": ops._now().split("T")[0],
        "enabled": True,
        "default_candidate": False,
    }


def _fallback_existing(registry: dict, model_id: str) -> tuple[dict | None, Any]:
    """Only an overlay-owned, recovery-only row can be registered again."""
    if model_id in (registry.get("retired_models") or []):
        return None, _refuse("model_is_retired", "퇴역한 모델 ID는 다시 등록할 수 없습니다.", status=409)
    existing = next((row for row in registry["models"] if row["id"] == model_id), None)
    if existing is None:
        return None, None
    registry_file = ops._registry()
    base = registry_file._current_base_document()
    overlay = registry_file.read_overlay()
    overlay_row = next((row for row in overlay.get("models", []) if row.get("id") == model_id), None)
    if (any(row["id"] == model_id for row in base["models"])
            or overlay_row != existing
            or "visible_tiers" in existing or existing.get("default_candidate") is not False):
        return None, _refuse("model_already_registered", "등록된 모델은 목록에서 수정해 주세요.", status=409)
    return existing, None


def _audit_blocked(entry: dict[str, Any]) -> None:
    try:
        ops._append_audit({"action": "provider_register", "result": "blocked", **entry})
    except OSError:
        # Nothing was stored, so the answer below stays true without the line.
        _LOG.warning("provider_register_audit_unwritten result=blocked")


def _store(provider_id: str, row: dict, value: str, test: dict, actor_id: str,
           fallback: dict | None = None):
    with _register_lock:
        try:
            registry = ops._registry().read_registry()
            existing = None
            if fallback is not None:
                model_id = f"{provider_id}/{fallback['upstream_model']}"
                existing, refusal = _fallback_existing(registry, model_id)
                if refusal is not None:
                    return refusal
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="provider_register", stage="store_registry_read", exc=exc)
            return ops._error("b14_model_registry_unavailable", "모델 등록 정보를 읽지 못했습니다.",
                              status=503)
        number, rotated = _slot_for(provider_id, registry["providers"])
        written, refusal = ops._write_slot(number, value, actor_id=actor_id)
        if refusal is not None:
            return refusal
        saved = {**row, "credential_binding_name": written["slot"]}
        update: dict[str, Any] = {"providers": {provider_id: saved}}
        model_id = None
        if fallback is not None:
            model_row = _fallback_model_row(provider_id, saved, fallback)
            model_id = model_row["id"]
            if existing is None:
                update["models"] = [model_row]
        with ops._write_lock:
            try:
                if fallback is not None:
                    current = ops._registry().read_registry()
                    current_existing, refusal = _fallback_existing(current, model_id)
                    if refusal is not None:
                        code = ("model_is_retired" if model_id in (current.get("retired_models") or [])
                                else "model_already_registered")
                        _audit_blocked({"provider_id": provider_id, "slot": written["slot"],
                                        "actor_id": actor_id, "reason": code})
                        return ops._error(
                            code, "키는 " + written["slot"] + " 칸에 저장했지만 모델은 등록하지 못했습니다.",
                            status=409,
                        )
                    if current_existing is None:
                        update["models"] = [model_row]
                    else:
                        update.pop("models", None)
                audit = {
                    "action": "provider_register", "actor_id": actor_id, "result": "requested",
                    "provider_id": provider_id, "slot": written["slot"], "enabled": row["enabled"],
                }
                if fallback is not None:
                    audit.update(visible_tiers=list(fallback["tiers"]),
                                 default_candidate=False, model_id=model_id)
                ops._append_audit(audit)
                if fallback is None:
                    effective = ops._registry().write_overlay(update)
                else:
                    effective = ops._registry().write_overlay(
                        update, fallback_append={tier: [model_id] for tier in fallback["tiers"]},
                    )
                ops._install(effective)
            except Exception:
                _audit_blocked({"provider_id": provider_id, "slot": written["slot"], "actor_id": actor_id,
                                "reason": "provider_save_failed"})
                return ops._error(
                    "provider_save_failed",
                    "키는 " + written["slot"] + " 칸에 저장했지만 프로바이더는 저장하지 못했습니다.",
                    status=503,
                )
    body = {
        "registered": True, "provider_id": provider_id, **written, "rotated": rotated,
        "provider_count": len(effective["providers"]), "test": test,
    }
    if fallback is not None:
        body["fallback"] = {
            "tiers": list(fallback["tiers"]), "model_id": model_id,
            "rank_position": "last_fallback",
        }
    return ops._ok(body)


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
    test_model = payload.get("test_model")
    if test_model is not None and (
        not isinstance(test_model, str) or ops._IDENTIFIER.fullmatch(test_model) is None
    ):
        return _refuse("test_model_invalid", "시험 모델 이름을 확인해 주세요.")
    fallback = None
    if "fallback" in payload:
        fallback, refusal = _clean_fallback(payload["fallback"])
        if refusal is not None:
            return refusal
    row, refusal = _provider_row(provider_id, raw)
    if refusal is not None:
        return refusal
    # Refuse a host that cannot store the key before the Provider is called.
    try:
        registry = ops._registry().read_registry()
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="provider_register", stage="precheck_registry_read", exc=exc)
        return ops._error("b14_model_registry_unavailable", "모델 등록 정보를 읽지 못했습니다.",
                          status=503)
    candidate, _ = _slot_for(provider_id, registry["providers"])
    refusal = ops._slot_write_refusal(ops._slot_binding(candidate))
    if refusal is not None:
        return refusal
    if fallback is not None:
        model_id = f"{provider_id}/{fallback['upstream_model']}"
        try:
            _existing, refusal = _fallback_existing(registry, model_id)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="provider_register", stage="fallback_registry_read", exc=exc)
            return ops._error("b14_model_registry_unavailable", "모델 등록 정보를 읽지 못했습니다.", status=503)
        if refusal is not None:
            return refusal

    actor_id = ops._actor(payload)
    headers = {**row.get("extra_headers", {}), "Authorization": "Bearer " + value}
    test = await check_connection(
        row["base_origin"], headers, test_model, max_tokens=ops._MAX_PROBE_TOKENS, transport=_TRANSPORT,
    )
    if test["status"] != "PASS":
        _audit_blocked({"provider_id": provider_id, "actor_id": actor_id, "reason": test["reason"]})
        return ops._ok({"registered": False, "provider_id": provider_id, "test": test})
    return _store(provider_id, row, value, test, actor_id, fallback=fallback)


router = Router(routes=[Route(PROVIDER_REGISTER_PATH, provider_register, methods=["POST"])])
