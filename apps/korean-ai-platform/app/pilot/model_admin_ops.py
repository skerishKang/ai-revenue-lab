"""Signed B14 administrator operations over the private registry overlay and key slots."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, Router

from padiem_ai_core.conversation_bounds import CONVERSATION_GRADES, model_input_budget, model_selection_enabled

from app.pilot.conversation_policy import input_char_ceiling, supported_depth_wires, validate_model_policies
from app.pilot.model_admin_probe import CHAT_COMPLETIONS, check_connection, probe_outcome
from app.pilot.swallowed_failure_log import log_swallowed_failure
from app.pilot.model_audit_pages import InvalidAuditCursor, read_audit_page
from app.pilot.reasoning_policy import normalize_policy
from app.pilot.service_proof import service_proof_denial

_LOG = logging.getLogger(__name__)

REGISTRY_PATH = "/v1/admin/model-ops/registry"
PROBE_PATH = "/v1/admin/model-ops/model-probe"
MODEL_APPLY_PATH = "/v1/admin/model-ops/model-apply"
MODEL_RETIRE_PATH = "/v1/admin/model-ops/model-retire"
PROVIDER_APPLY_PATH = "/v1/admin/model-ops/provider-apply"
CREDENTIAL_WRITE_PATH = "/v1/admin/model-ops/credential-write"
AUDIT_PATH = "/v1/admin/model-ops/audit"

MAX_BODY_BYTES = 32 * 1024
PROBE_RECEIPT_TTL_SECONDS = 600

_SLOT_BINDING = re.compile(r"\APADIEM_B14_CREDENTIAL_(0[1-9]|[1-9]\d*)\Z")  # tier-limit-keep: 1 strict slot token format
_IDENTIFIER = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}\Z")
_ORIGIN = re.compile(r"\Ahttps://[A-Za-z0-9.-]{1,253}(?::\d{1,5})?(?:/[A-Za-z0-9._~/-]*)?\Z")
_HOST = re.compile(r"\A[A-Za-z0-9.-]{1,253}\Z")
_KEY_VALUE = re.compile(r"\A[A-Za-z0-9._~+/=:!@%^&*()\[\]{}<>?,-]{8,4096}\Z")
_AUDIT_FILE = "model_admin_audit.jsonl"
_ENV_FILE_ENV = "B14_CREDENTIAL_ENV_FILE"
_SECRET_DIR_ENV = "B14_SECRET_DIR"
_MAX_ENV_FILE_BYTES = 512 * 1024

_ERROR_MESSAGE = "인증된 서버 간 호출만 사용할 수 있습니다."
_MAX_PROBE_TOKENS = 32

# The probe receipt is process-local on purpose: a receipt is only meaningful to
# the process that performed the probe, and a restart must re-prove the model.
_RECEIPTS: dict[str, dict[str, Any]] = {}
_receipt_lock = threading.Lock()
_write_lock = threading.Lock()


def _error(code: str, message: str, *, status: int) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message}},
        headers={"Cache-Control": "no-store"},
    )


def _ok(payload: dict, *, status: int = 200) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"ok": True, **payload},
        headers={"Cache-Control": "no-store"},
    )


def _now() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


async def _json_body(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        return None, _error("model_admin_body_too_large", "요청 본문이 너무 큽니다.", status=413)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None, _error("model_admin_body_invalid", "요청 본문을 읽지 못했습니다.", status=400)
    if not isinstance(payload, dict):
        return None, _error("model_admin_body_invalid", "요청 본문을 읽지 못했습니다.", status=400)
    return payload, None


def _registry():
    from app.pilot import model_registry_file as registry_file

    return registry_file


def _is_registry_error(exc: BaseException) -> bool:
    return type(exc).__name__ == "ModelRegistryError"


def _overlay_audit_path() -> Path:
    return _registry().overlay_path().with_name(_AUDIT_FILE)


def _append_audit(entry: dict[str, Any]) -> None:
    record = {"at": _now(), **entry}
    path = _overlay_audit_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(handle, (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
            os.fsync(handle)
        finally:
            os.close(handle)
    except OSError:
        # An audit failure must never fabricate a successful write: the caller
        # rolls the write back before this is reached.
        raise


def _fingerprint(row: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(row, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _slot_binding(number: int) -> str:
    return f"PADIEM_B14_CREDENTIAL_{number:02d}"


def _slot_number(binding: Any) -> int | None:
    if not isinstance(binding, str):
        return None
    match = _SLOT_BINDING.fullmatch(binding)
    if match is None:
        return None
    return int(match.group(1))


def _clean_provider(raw: Any) -> tuple[dict[str, Any] | None, str]:
    """Return a validated Provider row or a closed refusal reason."""
    if not isinstance(raw, dict):
        return None, "provider_invalid"
    allowed = {"provider_id", "base_origin", "allowed_hosts", "credential_source",
               "credential_binding_name", "enabled", "extra_headers", "wire_format", "display_name"}
    if set(raw) - allowed:
        return None, "provider_unknown_field"
    provider_id = raw.get("provider_id")
    origin = raw.get("base_origin")
    hosts = raw.get("allowed_hosts")
    source = raw.get("credential_source")
    binding = raw.get("credential_binding_name", "")
    enabled = raw.get("enabled", True)
    headers = raw.get("extra_headers", {})
    display_name = raw.get("display_name", provider_id)
    wire_format = raw.get("wire_format", CHAT_COMPLETIONS)
    if not isinstance(provider_id, str) or _IDENTIFIER.fullmatch(provider_id) is None:
        return None, "provider_id_invalid"
    if not isinstance(origin, str) or _ORIGIN.fullmatch(origin) is None:
        return None, "provider_origin_invalid"
    origin = origin.rstrip("/")
    parsed = urlsplit(origin)
    try:
        port = parsed.port
    except ValueError:
        return None, "provider_origin_invalid"
    if port == 0:
        return None, "provider_origin_invalid"
    if "allowed_hosts" not in raw:
        hosts = [parsed.hostname]
    if not isinstance(hosts, list) or not 1 <= len(hosts) <= 16:
        return None, "provider_hosts_invalid"
    if any(not isinstance(h, str) or _HOST.fullmatch(h) is None for h in hosts):
        return None, "provider_hosts_invalid"
    if wire_format != CHAT_COMPLETIONS:
        return None, "provider_format_unsupported"
    if not isinstance(display_name, str) or not display_name.strip() or not display_name.isprintable():
        return None, "provider_name_invalid"
    if not isinstance(source, str) or source not in {"platform_secret", "none"}:
        return None, "provider_credential_source_invalid"
    if type(enabled) is not bool:
        return None, "provider_enabled_invalid"
    if not isinstance(headers, dict) or len(headers) > 16:
        return None, "provider_headers_invalid"
    if source == "platform_secret":
        if _slot_number(binding) is None:
            return None, "provider_binding_not_a_governed_slot"
    elif binding not in ("", None):
        return None, "provider_binding_must_be_empty"
    row: dict[str, Any] = {
        "base_origin": origin,
        "allowed_hosts": list(hosts),
        "credential_source": source,
        "credential_binding_name": "" if source == "none" else binding,
        "enabled": enabled,
    }
    if "wire_format" in raw:
        row["wire_format"] = wire_format
    if "display_name" in raw:
        row["display_name"] = display_name.strip()
    if "extra_headers" in raw:
        row["extra_headers"] = headers
    return {"provider_id": provider_id, "row": row}, ""


def _clean_model(raw: Any, *, allow_unknown_context: bool = False) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(raw, dict):
        return None, "model_invalid"
    required = {"id", "provider_id", "upstream_model", "display_name", "provider_name",
                "capabilities", "context_window", "input_price_usd_per_1m",
                "output_price_usd_per_1m", "source", "source_checked_at", "enabled"}
    if set(raw) != required:
        return None, "model_unexpected_fields"
    if not isinstance(raw["id"], str) or _IDENTIFIER.fullmatch(raw["id"]) is None:
        return None, "model_id_invalid"
    if not isinstance(raw["provider_id"], str) or _IDENTIFIER.fullmatch(raw["provider_id"]) is None:
        return None, "model_provider_invalid"
    if not raw["id"].startswith(raw["provider_id"] + "/"):
        return None, "model_id_must_start_with_provider_id"
    if not isinstance(raw["upstream_model"], str) or _IDENTIFIER.fullmatch(raw["upstream_model"]) is None:
        return None, "model_upstream_invalid"
    if not isinstance(raw["display_name"], str) or not raw["display_name"].strip():
        return None, "model_display_name_invalid"
    if not isinstance(raw["provider_name"], str) or not raw["provider_name"].strip():
        return None, "model_provider_name_invalid"
    capabilities = raw["capabilities"]
    if (not isinstance(capabilities, list) or not capabilities
            or not all(isinstance(c, str) for c in capabilities)
            or len(set(capabilities)) != len(capabilities)):
        return None, "model_capabilities_invalid"
    if type(raw["enabled"]) is not bool:
        return None, "model_enabled_invalid"
    context = raw["context_window"]
    if type(context) is not int or context < 0 or (context == 0 and not allow_unknown_context):
        return None, "model_context_window_invalid"
    for field in ("input_price_usd_per_1m", "output_price_usd_per_1m"):
        value = raw[field]
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0):
            return None, "model_price_invalid"
    for field in ("source", "source_checked_at"):
        if not isinstance(raw[field], str) or not raw[field].strip():
            return None, "model_provenance_invalid"
    if not raw["source"].startswith("https://"):
        return None, "model_source_must_be_https"
    return json.loads(json.dumps(raw)), ""


_DRAFT_REQUIRED = {"provider_id", "upstream_model", "display_name", "visible_tiers",
                   "default_candidate", "enabled"}


def _find_model(registry: dict, model_id: Any) -> dict | None:
    return next((row for row in registry["models"] if row["id"] == model_id), None)


def _draft_model(raw: Any, registry: dict) -> tuple[dict | None, str, bool]:
    """Expand the short form without inventing price or context evidence."""
    if not isinstance(raw, dict) or not ({"visible_tiers", "default_candidate"} & raw.keys()):
        model, reason = _clean_model(raw)
        return model, reason, False
    if not _DRAFT_REQUIRED <= raw.keys() or raw.keys() - _DRAFT_REQUIRED - {"id", "context_window"}:
        return None, "model_unexpected_fields", True
    provider_id, upstream_id = raw["provider_id"], raw["upstream_model"]
    if not isinstance(provider_id, str) or not isinstance(upstream_id, str):
        return None, "model_id_invalid", True
    model_id = raw.get("id", provider_id + "/" + upstream_id)
    previous = _find_model(registry, model_id)
    provider = registry["providers"].get(provider_id)
    if provider is None:
        return None, "provider_not_registered", True
    if "id" in raw and previous is None:
        return None, "model_not_registered", True
    simple_fields = {key: raw[key] for key in ("provider_id", "upstream_model", "display_name", "enabled")}
    if not isinstance(simple_fields["display_name"], str) or not simple_fields["display_name"].isprintable():
        return None, "model_display_name_invalid", True
    if previous is None:
        base = {
            "id": model_id, "provider_name": provider.get("display_name", provider_id),
            "capabilities": ["chat"], "context_window": 0,
            "input_price_usd_per_1m": None, "output_price_usd_per_1m": None,
            "source": provider["base_origin"], "source_checked_at": _now().split("T")[0],
        }
    else:
        base = {key: value for key, value in previous.items()
                if key not in {"reasoning", "visible_tiers", "default_candidate", "conversation_policy"}}
    if "context_window" in raw:
        base["context_window"] = raw["context_window"]
    model, reason = _clean_model({**base, **simple_fields}, allow_unknown_context=True)
    if model is None:
        return None, reason, True
    model.update(visible_tiers=raw["visible_tiers"], default_candidate=raw["default_candidate"])
    try:
        _registry().validate_model_visibility(model)
    except ValueError:
        return None, "model_visibility_invalid", True
    return model, "", True


def _actor(payload: dict) -> str:
    actor = payload.get("actor_id")
    # The relay derives this from the verified session and signs the body.
    return actor if isinstance(actor, str) and _IDENTIFIER.fullmatch(actor) else "service"


async def _guard(request: Request) -> JSONResponse | None:
    denial = await service_proof_denial(request, await request.body())
    if denial is None:
        return None
    return _error(denial.code, _ERROR_MESSAGE, status=denial.status_code)


def _providers_by_slot(providers: dict[str, Any]) -> dict[int, int]:
    counts: dict[int, int] = {}
    for entry in providers.values():
        if not isinstance(entry, dict) or entry.get("credential_source") != "platform_secret":
            continue
        number = _slot_number(entry.get("credential_binding_name"))
        if number is not None:
            counts[number] = counts.get(number, 0) + 1
    return counts


async def _registry_payload() -> dict[str, Any]:
    from app.pilot.credential_slots_admin import _credential, governed_slot_numbers

    registry_file = _registry()
    data = registry_file.read_registry()
    slots = _providers_by_slot(data["providers"])
    return {
        "schema_version": data["schema_version"],
        "providers": [
            {"provider_id": provider_id, **{k: v for k, v in entry.items() if k != "extra_headers"}}
            for provider_id, entry in sorted(data["providers"].items())
        ],
        "models": [
            {**row, "depth_wires": list(supported_depth_wires(
                row["provider_id"], data["providers"][row["provider_id"]].get("wire_format"),
            )), "input_ceilings": {
                grade: input_char_ceiling(model_input_budget(row["context_window"]), grade)
                for grade in CONVERSATION_GRADES
            }}
            for row in data["models"]
        ],
        "conversation_model_selection": {
            grade: model_selection_enabled(data.get("conversation_model_selection", {}), grade)
            for grade in CONVERSATION_GRADES
        },
        "retired_models": sorted(data.get("retired_models") or []),
        "groups": data["groups"],
        "slot_usage": [
            {"slot_number": number, "providers": slots.get(number, 0),
             "configured": (await _credential(_slot_binding(number)))["configured"]}
            for number in governed_slot_numbers()
        ],
        "overlay": registry_file.overlay_state(),
    }


async def model_ops_registry(request: Request):
    guard = await _guard(request)
    if guard is not None:
        return guard
    try:
        return _ok(await _registry_payload())
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="model_admin_ops", stage="registry_payload", exc=exc)
        return _error("b14_model_registry_unavailable", "모델 등록 정보를 읽지 못했습니다.", status=503)


async def _probe(model: dict, provider: dict) -> dict:
    from app.pilot.platform import (
        _request_headers, _require_free_candidate_excluded, _require_owner_allowed_live_model,
    )
    from app.pilot.errors import PilotNotConfigured
    from app.pilot.platform_secrets import CredentialSource, PlatformProviderSpec
    from app.pilot.worker_env import load_request_secret

    provider_id = model["provider_id"]
    started = time.monotonic()
    try:
        _require_free_candidate_excluded(model["id"], model["upstream_model"], provider_id)
        _require_owner_allowed_live_model(model["id"], model["upstream_model"], provider_id)
        spec = PlatformProviderSpec(
            provider_id=provider_id,
            credential_source=CredentialSource(provider["credential_source"]),
            credential_binding_name=provider["credential_binding_name"],
            base_origin=provider["base_origin"],
            allowed_hosts=tuple(provider["allowed_hosts"]),
            extra_headers=tuple(_registry()._validated_headers(provider.get("extra_headers")).items()),
        )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="model_admin_ops", stage="probe_spec", exc=exc)
        return probe_outcome(started, "address_error")
    try:
        await load_request_secret(spec.credential_binding_name)
        headers = _request_headers(spec, model_id=model["id"])
    except PilotNotConfigured:
        return probe_outcome(started, "authentication_failed")
    return await check_connection(
        spec.base_origin, headers, model["upstream_model"], max_tokens=_MAX_PROBE_TOKENS,
    )


def _probe_provider(payload: dict, model: dict, registry: dict) -> tuple[dict | None, str]:
    if "provider" not in payload:
        return registry["providers"].get(model["provider_id"]), ""
    cleaned, reason = _clean_provider(payload["provider"])
    if cleaned is None:
        return None, reason
    if model["provider_id"] != cleaned["provider_id"]:
        return None, "model_provider_mismatch"
    return cleaned["row"], ""


def _prune_receipts(now: float) -> None:
    for token in [t for t, row in _RECEIPTS.items() if row["expires"] <= now]:
        _RECEIPTS.pop(token, None)


async def model_ops_probe(request: Request):
    guard = await _guard(request)
    if guard is not None:
        return guard
    payload, invalid = await _json_body(request)
    if invalid is not None:
        return invalid
    try:
        registry = _registry().read_registry()
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="model_admin_ops", stage="probe_registry_read", exc=exc)
        return _error("b14_model_registry_unavailable", "모델 등록 정보를 읽지 못했습니다.", status=503)

    registered_only = "model" not in payload
    if registered_only:
        model_row = _find_model(registry, payload.get("model_id"))
        if model_row is None:
            return _error("model_not_registered", "등록된 모델이 아닙니다.", status=404)
    else:
        model_row, reason, _ = _draft_model(payload["model"], registry)
        if model_row is None:
            return _error(reason, "모델 정보를 확인해 주세요.", status=400)
    if model_row["id"] in registry.get("retired_models", []):
        return _error("model_is_retired", "퇴역한 모델은 호출할 수 없습니다.", status=409)
    previous = _find_model(registry, model_row["id"])
    current_provider = registry["providers"].get(model_row["provider_id"])
    if (not model_row["enabled"] or (previous is not None and not previous["enabled"])
            or (current_provider is not None and not current_provider["enabled"])):
        return _error("model_disabled", "꺼진 모델 또는 프로바이더는 호출할 수 없습니다.", status=409)
    if registered_only and "provider" in payload:
        return _error("provider_unknown_field", "등록된 연결 정보만 시험할 수 있습니다.", status=400)
    provider, reason = _probe_provider(payload, model_row, registry)
    if reason:
        return _error(reason, "공급자 정보를 확인해 주세요.", status=400)
    if provider is None:
        return _error("provider_not_registered", "공급자를 먼저 등록해 주세요.", status=409)
    if not provider["enabled"]:
        return _error("model_disabled", "꺼진 모델 또는 프로바이더는 호출할 수 없습니다.", status=409)

    result = await _probe(model_row, provider)
    passed = result["status"] == "PASS"
    try:
        _append_audit({
            "action": "model_probe", "actor_id": _actor(payload),
            "result": "pass" if passed else "blocked", "model_id": model_row["id"],
            **({"reason": result["reason"]} if not passed else {}),
        })
    except OSError:
        return _error("model_audit_failed", "시험 기록을 저장하지 못했습니다.", status=503)
    if not passed or registered_only:
        return _ok({"probe": result, "registered": registered_only})

    token = secrets.token_urlsafe(24)
    now = time.time()
    with _receipt_lock:
        _prune_receipts(now)
        _RECEIPTS[token] = {
            "expires": now + PROBE_RECEIPT_TTL_SECONDS,
            "fingerprint": _fingerprint(model_row),
            "model_id": model_row["id"],
            "provider_fingerprint": _fingerprint(provider),
            "actor_id": _actor(payload),
        }
    return _ok({"probe": result, "registered": False, "probe_id": token,
                "expires_in": PROBE_RECEIPT_TTL_SECONDS})


def _consume_receipt(token: Any, model_row: dict, provider: dict, actor_id: str) -> str:
    if not isinstance(token, str) or not token:
        return "model_probe_required"
    now = time.time()
    with _receipt_lock:
        _prune_receipts(now)
        row = _RECEIPTS.get(token)
        if row is None:
            return "model_probe_required"
        if row["fingerprint"] != _fingerprint(model_row):
            return "model_probe_stale"
        if row["provider_fingerprint"] != _fingerprint(provider) or row["actor_id"] != actor_id:
            return "model_probe_stale"
        _RECEIPTS.pop(token, None)
    return ""


def _install(effective: dict[str, Any]) -> None:
    _registry().install_models(effective)


def _apply_conversation_policy(payload: dict, registry: dict):
    """The signed registration endpoint also edits policy on an installed model."""
    change = payload.get("conversation_policy")
    invalid = _error("conversation_policy_invalid", "등급·모델의 허용 범위와 기본값을 확인해 주세요.", status=400)
    if (
        set(payload) != {"conversation_policy", "actor_id"} or not isinstance(change, dict)
        or change.get("tier") not in CONVERSATION_GRADES
    ):
        return invalid
    tier = change["tier"]
    update: dict[str, Any]
    audit: dict[str, Any] = {
        "action": "conversation_policy_update", "actor_id": _actor(payload), "tier": tier,
    }
    if set(change) == {"tier", "select_model"} and type(change["select_model"]) is bool:
        update = {"conversation_model_selection": {tier: change["select_model"]}}
        audit.update(changed_fields=["select_model"], enabled=change["select_model"])
    elif set(change) == {"tier", "model_id", "policy"}:
        model = _find_model(registry, change["model_id"])
        if model is None:
            return _error("model_not_registered", "등록된 모델이 아닙니다.", status=404)
        previous = model.get("conversation_policy", {})
        policy = change["policy"]
        candidate = {**model, "conversation_policy": {**previous, tier: policy}}
        try:
            validate_model_policies(candidate, registry["providers"][model["provider_id"]])
        except ValueError:
            return invalid
        update = {"models": [candidate]}
        audit.update(model_id=model["id"], changed_fields=[
            field for field, value in sorted(policy.items())
            if field not in previous.get(tier, {}) or previous[tier][field] != value
        ])
    else:
        return invalid
    try:
        _append_audit({**audit, "result": "requested"})
        effective = _registry().write_overlay(update)
        _install(effective)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="model_admin_ops", stage="conversation_policy_write", exc=exc)
        return _error("b14_model_registry_write_failed", "대화 설정을 저장하지 못했습니다.", status=503)
    return _ok({"tier": tier})


async def model_ops_model_apply(request: Request):
    guard = await _guard(request)
    if guard is not None:
        return guard
    payload, invalid = await _json_body(request)
    if invalid is not None:
        return invalid
    registry_file = _registry()
    with _write_lock:
        try:
            registry = registry_file.read_registry()
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="model_admin_ops", stage="model_apply_registry_read", exc=exc)
            return _error("b14_model_registry_unavailable", "모델 등록 정보를 읽지 못했습니다.", status=503)
        if "conversation_policy" in payload:
            return _apply_conversation_policy(payload, registry)
        toggle_only = "model" not in payload and "model_id" in payload
        if toggle_only:
            if set(payload) - {"model_id", "enabled", "actor_id"} or type(payload.get("enabled")) is not bool:
                return _error("model_enabled_invalid", "모델 사용 상태를 확인해 주세요.", status=400)
            previous = _find_model(registry, payload["model_id"])
            if previous is None:
                return _error("model_not_registered", "등록된 모델이 아닙니다.", status=404)
            model_row, compact = {**previous, "enabled": payload["enabled"]}, True
        else:
            model_row, reason, compact = _draft_model(payload.get("model"), registry)
            if model_row is None:
                return _error(reason, "모델 정보를 확인해 주세요.", status=400)
        if model_row["id"] in registry.get("retired_models", []):
            return _error("model_is_retired", "퇴역한 모델 ID는 다시 등록할 수 없습니다.", status=409)
        effective_provider, reason = _probe_provider(payload, model_row, registry)
        if reason:
            return _error(reason, "공급자 정보를 확인해 주세요.", status=400)
        if effective_provider is None:
            return _error("provider_not_registered", "공급자를 먼저 등록해 주세요.", status=409)
        existing = _find_model(registry, model_row["id"])
        if compact and not toggle_only and existing is not None:
            from app.pilot.tier_fallback import fallback_only_model_ids

            if model_row["id"] in fallback_only_model_ids():
                return _error("model_visibility_invalid", "모델 공개 범위를 변경할 수 없습니다.", status=400)
        if compact and existing is not None and not (toggle_only or "id" in payload["model"]):
            return _error("model_already_registered", "등록된 모델은 목록에서 수정해 주세요.", status=409)
        metadata_only = (
            compact and existing is not None and "provider" not in payload
            and existing["provider_id"] == model_row["provider_id"]
            and existing["upstream_model"] == model_row["upstream_model"]
        )
        if not metadata_only or "probe_id" in payload:
            reason = _consume_receipt(payload.get("probe_id"), model_row, effective_provider, _actor(payload))
            if reason:
                return _error(reason, "같은 모델과 연결 정보로 시험 호출을 먼저 통과해 주세요.", status=409)
        write_row = model_row
        if existing is not None and "reasoning" in existing:
            block = existing["reasoning"]
            try:
                normalize_policy(block)
            except ValueError:
                return _error("model_row_invalid", "모델 정보를 확인해 주세요.", status=400)
            write_row = {**model_row, "reasoning": block}
        if existing is not None and not compact:
            for key in ("visible_tiers", "default_candidate"):
                if key in existing:
                    write_row = {**write_row, key: existing[key]}
        if existing is not None and "conversation_policy" in existing:
            write_row = {**write_row, "conversation_policy": existing["conversation_policy"]}
        update: dict[str, Any] = {"models": [write_row]}
        if "provider" in payload:
            update["providers"] = {model_row["provider_id"]: effective_provider}
        audit = {
            "action": "model_update" if existing else "model_register", "actor_id": _actor(payload),
            "model_id": model_row["id"], "provider_id": model_row["provider_id"],
            "enabled": model_row["enabled"], "visible_tiers": write_row.get("visible_tiers"),
            "default_candidate": write_row.get("default_candidate"),
            "changed_fields": sorted(key for key in write_row if not existing or existing.get(key) != write_row[key]),
        }
        try:
            _append_audit({**audit, "result": "requested"})
            effective = registry_file.write_overlay(update)
            _install(effective)
        except Exception as exc:
            if _is_registry_error(exc):
                return _error("model_row_invalid", "모델 정보를 확인해 주세요.", status=400)
            return _error("b14_model_registry_write_failed",
                          "모델을 저장하지 못했습니다.", status=503)
    return _ok({"model": model_row, "model_count": len(effective["models"])})


async def model_ops_model_retire(request: Request):
    guard = await _guard(request)
    if guard is not None:
        return guard
    payload, invalid = await _json_body(request)
    if invalid is not None:
        return invalid
    model_id = payload.get("model_id")
    retire = payload.get("retire", True)
    if not isinstance(model_id, str) or _IDENTIFIER.fullmatch(model_id) is None:
        return _error("model_id_invalid", "모델 ID를 확인해 주세요.", status=400)
    if type(retire) is not bool:
        return _error("model_retire_flag_invalid", "요청을 확인해 주세요.", status=400)

    registry_file = _registry()
    with _write_lock:
        try:
            overlay = registry_file.read_overlay()
            registry = registry_file.read_registry()
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="model_admin_ops", stage="model_retire_read", exc=exc)
            return _error("b14_model_registry_unavailable", "모델 등록 정보를 읽지 못했습니다.", status=503)
        retired = [str(x) for x in (overlay.get("retired_models") or [])]
        if retire:
            if model_id not in {row["id"] for row in registry["models"]} and model_id not in retired:
                return _error("model_not_registered", "등록된 모델이 아닙니다.", status=404)
            if model_id not in retired:
                retired.append(model_id)
        else:
            if model_id not in retired:
                return _error("model_not_retired", "퇴역 상태가 아닙니다.", status=409)
            retired = [x for x in retired if x != model_id]
        update = {"retired_models": retired}
        try:
            _append_audit({
                "action": "model_retire" if retire else "model_restore",
                "actor_id": _actor(payload), "result": "requested", "model_id": model_id,
            })
            if retire:
                effective = registry_file.write_overlay(update, fallback_remove=[model_id])
            else:
                effective = registry_file.write_overlay(update)
            _install(effective)
        except Exception as exc:
            if _is_registry_error(exc):
                return _error("model_row_invalid", "모델 정보를 확인해 주세요.", status=400)
            return _error("b14_model_registry_write_failed",
                          "모델 상태를 저장하지 못했습니다.", status=503)
    return _ok({"model_id": model_id, "retired": retire,
                "model_count": len(effective["models"])})


async def model_ops_provider_apply(request: Request):
    guard = await _guard(request)
    if guard is not None:
        return guard
    payload, invalid = await _json_body(request)
    if invalid is not None:
        return invalid
    cleaned, reason = _clean_provider(payload.get("provider"))
    if cleaned is None:
        return _error(reason, "공급자 정보를 확인해 주세요.", status=400)
    provider_id = cleaned["provider_id"]
    row = cleaned["row"]

    registry_file = _registry()
    with _write_lock:
        try:
            registry = registry_file.read_registry()
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="model_admin_ops", stage="provider_apply_registry_read", exc=exc)
            return _error("b14_model_registry_unavailable", "모델 등록 정보를 읽지 못했습니다.", status=503)
        existing = registry["providers"].get(provider_id, {})
        if existing.get("base_origin") == row["base_origin"] and "allowed_hosts" not in payload["provider"]:
            row["allowed_hosts"] = existing["allowed_hosts"]
        row = {**existing, **row}
        try:
            _append_audit({
                "action": "provider_save", "actor_id": _actor(payload), "result": "requested",
                "provider_id": provider_id, "slot": row["credential_binding_name"],
                "enabled": row["enabled"],
                "changed_fields": sorted(key for key in row if existing.get(key) != row[key]),
            })
            effective = registry_file.write_overlay({"providers": {provider_id: row}})
            _install(effective)
        except Exception as exc:
            if _is_registry_error(exc):
                return _error("provider_invalid", "공급자 정보를 확인해 주세요.", status=400)
            return _error("b14_model_registry_write_failed",
                          "공급자를 저장하지 못했습니다.", status=503)
    return _ok({
        "provider_id": provider_id,
        "provider_count": len(effective["providers"]),
        "overlay": registry_file.overlay_state(),
    })


def _write_target() -> tuple[Path | None, str]:
    """The durable file this host loads credentials from, and its kind."""
    env_file = os.environ.get(_ENV_FILE_ENV, "").strip()
    if env_file:
        return Path(env_file).expanduser(), "env_file"
    secret_dir = os.environ.get(_SECRET_DIR_ENV, "").strip()
    if secret_dir:
        return Path(secret_dir).expanduser(), "secret_file"
    return None, "none"


def _private_copy(source: Path) -> Path | None:
    if not source.is_file():
        return None
    target = source.with_name(source.name + ".bak." + str(time.time_ns()))
    try:
        data = source.read_bytes()
        if len(data) > _MAX_ENV_FILE_BYTES:
            raise OSError("too large")
        handle = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(handle, data)
            os.fsync(handle)
        finally:
            os.close(handle)
    except OSError:
        return None
    return target


def _render_env_file(current: str, binding: str, value: str) -> str:
    lines: list[str] = []
    replaced = False
    for line in current.splitlines():
        stripped = line.strip()
        name = ""
        if stripped and not stripped.startswith("#") and "=" in stripped:
            candidate = stripped[len("export "):] if stripped.startswith("export ") else stripped
            name = candidate.partition("=")[0].strip()
        if name == binding:
            if not replaced:
                lines.append(binding + "=" + value)
                replaced = True
            continue
        lines.append(line)
    if not replaced:
        lines.append(binding + "=" + value)
    return "\n".join(lines) + "\n"


def _write_private(path: Path, text: str) -> None:
    handle, temp_path = _tempfile_for(path)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp_path, 0o600)
        os.replace(temp_path, path)
    except BaseException:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def _tempfile_for(path: Path) -> tuple[int, str]:
    import tempfile

    return tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")


def _slot_write_refusal(binding: str) -> JSONResponse | None:
    """The closed refusal for a slot this host cannot write now, or None.

    A Worker keeps keys in its secret store, which has no writable source of
    truth here. A host runtime binds file handles for the same names; those are
    the very files a write replaces, so they are no reason to refuse (#9346).
    """
    from app.pilot.worker_env import request_uses_host_files, scoped_secret, secret_status

    store_bound = secret_status(binding) != "" or scoped_secret(binding) is not None
    if store_bound and not request_uses_host_files():
        return _error(
            "credential_write_store_managed",
            "이 배포는 Cloudflare Secrets Store가 키를 관리하므로 화면에서 쓸 수 없습니다.",
            status=409,
        )
    if _write_target()[0] is None:
        return _error(
            "credential_write_unconfigured",
            "이 배포에는 키를 저장할 환경 파일이 설정되지 않았습니다.",
            status=503,
        )
    return None


def _write_slot(number: int, value: str, *, actor_id: str) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    """Write one validated value into slot number; answer metadata, never the value."""
    binding = _slot_binding(number)
    refusal = _slot_write_refusal(binding)
    if refusal is not None:
        return None, refusal
    location, kind = _write_target()
    # The env file holds every binding; the secret directory holds one file per
    # binding. Writing the directory itself would be a no-op at best.
    target = location if kind == "env_file" else location / binding
    with _write_lock:
        try:
            backup = _private_copy(target)
            if target.is_file() and backup is None and os.name == "posix":
                return None, _error("credential_backup_failed",
                                    "이전 키 백업에 실패해 저장하지 않았습니다.", status=503)
            if kind == "env_file":
                current = ""
                if target.is_file():
                    if target.stat().st_size > _MAX_ENV_FILE_BYTES:
                        return None, _error("credential_target_too_large",
                                            "환경 파일이 너무 큽니다.", status=409)
                    current = target.read_text(encoding="utf-8", errors="ignore")
                text = _render_env_file(current, binding, value)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                text = value + "\n"
            _append_audit({"action": "credential_write", "actor_id": actor_id,
                           "result": "requested", "slot": binding})
            _write_private(target, text)
        except OSError:
            return None, _error("credential_write_failed", "키를 저장하지 못했습니다.", status=503)
        # The running process must spend the new value on its next request, not
        # the value it read at boot. The durable file is for the next boot.
        os.environ[binding] = value
    return {"slot_number": number, "slot": binding, "configured": True}, None


async def model_ops_credential_write(request: Request):
    guard = await _guard(request)
    if guard is not None:
        return guard
    payload, invalid = await _json_body(request)
    if invalid is not None:
        return invalid
    if set(payload) - {"slot_number", "value", "actor_id"}:
        return _error("model_admin_body_invalid", "요청 항목을 확인해 주세요.", status=400)
    number = payload.get("slot_number")
    value = payload.get("value")
    if type(number) is not int or number < 1:
        return _error("slot_not_governed", "허용된 슬롯 번호가 아닙니다.", status=400)
    if not isinstance(value, str) or _KEY_VALUE.fullmatch(value) is None:
        return _error("credential_value_invalid",
                      "키 값 형식을 확인해 주세요. 공백 없는 8~4096자여야 합니다.", status=400)
    from app.pilot.platform_secrets import looks_like_placeholder

    if looks_like_placeholder(value):
        return _error("credential_value_placeholder", "예시 값은 저장할 수 없습니다.", status=400)
    written, refusal = _write_slot(number, value, actor_id=_actor(payload))
    if refusal is not None:
        return refusal
    return _ok(written)


async def model_ops_audit(request: Request):
    guard = await _guard(request)
    if guard is not None:
        return guard
    try:
        entries, cursor = read_audit_page(_overlay_audit_path(), request.query_params.get("before"))
    except InvalidAuditCursor:
        return _error("invalid_audit_cursor", "감사 기록의 다음 위치가 올바르지 않습니다.", status=400)
    # Historic audit lines included key length and tail. Project only operation metadata.
    safe_fields = {"at", "actor_id", "action", "result", "model_id", "provider_id",
                   "slot", "slot_number", "enabled", "visible_tiers", "default_candidate", "changed_fields", "tier"}
    return _ok({"entries": [{key: val for key, val in row.items() if key in safe_fields}
                            for row in entries], "next_cursor": cursor})


router = Router(
    routes=[
        Route(REGISTRY_PATH, model_ops_registry, methods=["GET"]),
        Route(PROBE_PATH, model_ops_probe, methods=["POST"]),
        Route(MODEL_APPLY_PATH, model_ops_model_apply, methods=["POST"]),
        Route(MODEL_RETIRE_PATH, model_ops_model_retire, methods=["POST"]),
        Route(PROVIDER_APPLY_PATH, model_ops_provider_apply, methods=["POST"]),
        Route(CREDENTIAL_WRITE_PATH, model_ops_credential_write, methods=["POST"]),
        Route(AUDIT_PATH, model_ops_audit, methods=["GET"]),
    ]
)