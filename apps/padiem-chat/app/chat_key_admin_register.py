"""#9864 PR2: admin shared/tier key registration through the B14 company lane.

A member never reaches this module: privileged scopes are refused in
``byok_routes`` first. An administrator's verified key is relayed to B14's
existing provider-register lane (``model_admin_provider_register._company``):
B14 tries the key while it is only in memory and stores it in a credential
slot only after that call passed. The caller has already probed the key once
upstream, so a verification failure never reaches this relay at all; a B14
``registered: False`` answer is likewise a failure here, never a BYOK save.

The fallback placement itself happens in B14: the new model row is appended
last with ``default_candidate=False`` and the requested tier visibility, so
the existing catalog order and every existing row stay untouched. This
module only carries the scope/tier into the chat audit record (closed
vocabularies, never key material); a success answer is built here, and a
failure answer is B14's scrubbed relay, which carries no key either.
"""
from __future__ import annotations

import json

from starlette.requests import Request
from starlette.responses import JSONResponse

from .byok_audit import record_credential_event
from .model_admin_provider_register import _company

KEY_TIERS = ("free", "plus", "pro", "max")
RANK_POSITION = "last_fallback"
HEADERS = {
    "Cache-Control": "no-store, max-age=0",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
}


def _error(code: str, message: str, status_code: int) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": {"code": code, "message": message}},
        status_code=status_code,
        headers=HEADERS,
    )


def _audit_db(request: Request):
    store = getattr(request.app.state, "custom_credential_store", None)
    db = getattr(store, "db", None)
    if db is None:
        history = getattr(request.app.state, "history_store", None)
        db = getattr(history, "db", None)
    return db


def tiers_for_scope(scope: str, tier: str | None) -> list[str]:
    """The grades a privileged registration lands on: every grade for
    ``shared``, exactly the named grade for ``tier``. Callers validate the
    pair before reaching here; anything else is a programming error."""
    if scope == "shared":
        return list(KEY_TIERS)
    if scope == "tier" and tier in KEY_TIERS:
        return [tier]
    raise ValueError("unsupported privileged key scope")


async def _audit(request: Request, uid: str, provider: str, result: str,
                 scope: str, tier: str | None) -> None:
    await record_credential_event(
        _audit_db(request), user_id=uid, provider_id=provider, action="register",
        result=result, scope=scope, tier=tier,
    )


async def register_admin_key(
    request: Request,
    uid: str,
    *,
    provider_id: str,
    api_key: str,
    base_origin: str,
    upstream_model: str,
    display_name: str | None,
    scope: str,
    tier: str | None,
) -> JSONResponse:
    """Relay one already-verified admin key to B14 as a last fallback.

    The relay is B14's own company provider-register lane (probe in memory,
    slot write only on PASS, scrubbed answer). Nothing is written to the
    member BYOK store on either outcome.
    """
    tiers = tiers_for_scope(scope, tier)
    provider_row = {"provider_id": provider_id, "base_origin": base_origin}
    if display_name:
        provider_row["display_name"] = display_name
    relayed = await _company(request, {
        "provider": provider_row,
        "api_key": api_key,
        "fallback": {"tiers": tiers, "upstream_model": upstream_model},
    })
    try:
        body = json.loads(relayed.body.decode("utf-8"))
    except Exception:
        body = {}
    if relayed.status_code == 200 and isinstance(body, dict) and body.get("registered") is True:
        await _audit(request, uid, provider_id, "success", scope, tier)
        return JSONResponse(
            {
                "ok": True,
                "scope": scope,
                "tier": tier,
                "tiers": tiers,
                "provider": provider_id,
                "rank_position": RANK_POSITION,
            },
            headers=HEADERS,
        )
    await _audit(request, uid, provider_id, "failure", scope, tier)
    if relayed.status_code == 200:
        # B14 refused the key itself (registered False): nothing was stored.
        return _error(
            "key_registration_verification_failed",
            "공급자가 키를 확인하지 못했습니다. 등록되지 않았습니다.",
            422,
        )
    return relayed
