"""A verified connector token names its own account, and nothing else can."""
from __future__ import annotations

import asyncio
import dataclasses
from types import SimpleNamespace

import pytest

from app import connector_token_account as proof
from app.config import ConfigError, Settings
from app.control_plane_identity import IdentityBridgeError
from app.control_plane_identity_worker import CloudflareControlPlaneIdentityAuthority
from app.identity_call_cache import CachedIdentityAuthority
from app.mcp_gateway_account_routes import authenticate_mcp_request
from app.worker_config import settings_from_worker_bindings
from _support.mcp_gateway_account import DEVICE, account_app, client_for, issued, session, setup

SWITCH = "PADIEM_CHAT_CONNECTOR_TOKEN_ACCOUNT_ENABLED"
LOOKUP = "resolve_connector_account_for_product_user"
SUBJECT = "sub_" + "a" * 32
WIRE = {"canonical_subject_id": SUBJECT, "tenant_id": "tenant.fixture",
        "account_ref": "account.fixture", "workspace_ref": "workspace.fixture"}


class _Binding:
    def __init__(self, answer=None, error=None):
        self.answer = {"ok": True, "account": dict(WIRE)} if answer is None else answer
        self.error, self.calls = error, []

    async def resolve_connector_account_for_product_user(self, payload):
        self.calls.append(payload)
        if self.error is not None:
            raise self.error
        return self.answer


async def _signed_in(binding, *, enabled=True):
    """One request whose bearer token the real store and the real check accepted."""
    db, owner, other, store = setup()
    app = account_app(db, owner, store)
    token, _ = await issued(store, owner)
    app.state.settings = SimpleNamespace(connector_token_account_enabled=enabled)
    app.state.control_plane_identity_authority = CachedIdentityAuthority(
        CloudflareControlPlaneIdentityAuthority(binding))
    request = SimpleNamespace(app=app, headers={"authorization": "Bearer " + token["token"]})
    return request, owner, other, store, token


@pytest.mark.asyncio
async def test_the_token_owner_becomes_an_account_with_one_lookup_per_request():
    binding = _Binding()
    request, owner, _other, _store, _token = await _signed_in(binding)
    assert await authenticate_mcp_request(request)
    account = await proof.connector_token_account(request.app.state, owner_id=owner)
    assert (account.subject.subject_id, account.tenant_id) == (SUBJECT, WIRE["tenant_id"])
    assert account.owner_scope() == {
        "account_ref": WIRE["account_ref"], "workspace_ref": WIRE["workspace_ref"],
        "owner_subject_id": SUBJECT}
    assert await proof.connector_token_account(request.app.state, owner_id=owner) is account
    # The authority is asked about the member the token names, and told nothing more.
    assert binding.calls == [{"product_user_id": owner}]
    for private in (owner, SUBJECT, account.session_id, *WIRE.values()):
        assert private not in repr(account)


@pytest.mark.asyncio
async def test_a_second_request_is_judged_again_not_remembered():
    binding = _Binding()
    request, owner, _other, _store, _token = await _signed_in(binding)
    for _ in range(2):
        assert await authenticate_mcp_request(request)
        assert await proof.connector_token_account(request.app.state, owner_id=owner)
    assert len(binding.calls) == 2


@pytest.mark.asyncio
async def test_off_no_token_or_another_member_never_reaches_the_authority():
    binding = _Binding()
    request, owner, other, _store, _token = await _signed_in(binding, enabled=False)
    assert await authenticate_mcp_request(request)
    assert await proof.connector_token_account(request.app.state, owner_id=owner) is None
    request.app.state.settings = SimpleNamespace(connector_token_account_enabled=True)
    assert await proof.connector_token_account(request.app.state, owner_id=other) is None
    proof.forget_connector_token()
    assert await proof.connector_token_account(request.app.state, owner_id=owner) is None
    assert binding.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", ["revoked", "all_revoked", "pc_unlinked", "forged"])
async def test_an_ended_token_leaves_no_proof_even_after_an_earlier_good_call(ended):
    binding = _Binding()
    request, owner, _other, store, token = await _signed_in(binding)
    assert await authenticate_mcp_request(request)
    if ended == "revoked":
        await store.revoke_token(user_id=owner, token_id=token["id"])
    elif ended == "all_revoked":  # what a password change does
        await store.revoke_all_tokens(user_id=owner)
    elif ended == "pc_unlinked":
        request.app.state.pc_device_pairing_store.active = False
    else:
        request.headers = {"authorization": "Bearer " + token["token"] + "x"}
    assert await authenticate_mcp_request(request) is None
    assert await proof.connector_token_account(request.app.state, owner_id=owner) is None
    assert binding.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("binding", [
    _Binding(error=RuntimeError("down")),
    _Binding(answer={"ok": False, "error": {"code": "canonical_subject_deleted", "message": "x"}}),
    _Binding(answer={"ok": True, "account": {**WIRE, "role": "owner"}}),
    _Binding(answer={"ok": True, "account": {**WIRE, "tenant_id": ""}}),
    _Binding(answer={"ok": True, "account": {**WIRE, "canonical_subject_id": "not-a-subject"}}),
    _Binding(answer={"ok": True}),
    SimpleNamespace(),
])
async def test_a_refusal_no_answer_or_a_wrong_answer_is_never_an_account(binding):
    request, owner, _other, _store, _token = await _signed_in(binding)
    assert await authenticate_mcp_request(request)
    assert await proof.connector_token_account(request.app.state, owner_id=owner) is None


def test_the_proof_and_the_account_cannot_be_built_by_a_caller():
    with pytest.raises(ValueError):
        proof.VerifiedConnectorToken(owner_id="usr_x", token_id="mcp_x")
    with pytest.raises(ValueError):
        proof.ConnectorTokenAccount(owner_id="usr_x", subject=None, tenant_id="t",
                                    account_ref="a", workspace_ref="w", session_id="s")


def test_the_client_refuses_an_empty_member_number_before_any_call():
    binding = _Binding()
    client = CloudflareControlPlaneIdentityAuthority(binding)
    for bad in ("", None, 7):
        with pytest.raises(IdentityBridgeError):
            asyncio.run(getattr(client, LOOKUP)(product_user_id=bad))
    assert binding.calls == []


def test_the_switch_is_off_unless_it_is_set_and_a_typo_is_refused(monkeypatch):
    monkeypatch.delenv(SWITCH, raising=False)
    assert Settings().connector_token_account_enabled is False
    assert Settings.from_env().connector_token_account_enabled is False
    monkeypatch.setenv(SWITCH, "true")
    assert Settings.from_env().connector_token_account_enabled is True
    assert settings_from_worker_bindings(
        SimpleNamespace(**{SWITCH: "true"})).connector_token_account_enabled is True
    with pytest.raises(ConfigError, match=SWITCH):
        Settings.from_values(connector_token_account_enabled="maybe")


@pytest.mark.asyncio
async def test_the_logout_notice_is_only_for_a_member_whose_ai_keeps_working():
    db, owner, other, store = setup()
    app = account_app(db, owner, store)

    async def notice(user):
        async with client_for(app) as client:
            client.cookies.update(session(app, user))
            answer = await client.get("/api/account/mcp/tokens")
        assert answer.status_code == 200
        return answer.json().get("works_after_logout", "absent")

    live = await store.issue_token(user_id=owner, device_id=DEVICE, name="AI")
    assert await notice(owner) == "absent"  # off: the answer is what it was
    app.state.settings = dataclasses.replace(app.state.settings, connector_token_account_enabled=True)
    assert await notice(owner) is True
    assert await notice(other) is False
    app.state.pc_device_pairing_store.active = False
    assert await notice(owner) is False
    app.state.pc_device_pairing_store.active = True
    await store.revoke_token(user_id=owner, token_id=live["id"])
    assert await notice(owner) is False
