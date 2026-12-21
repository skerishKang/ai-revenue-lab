"""#10034 chat remaining batch 2: 10 swallowed failures log kind and place only."""
from __future__ import annotations

import base64
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import b66_admin_routes
from app import b66_saved_skill_candidate_authority as candidate_authority
from app import byok_credentials
from app import calendar_trash_purge
from app import chat_pc_session
from app import claw_first_turn_authority
from app import history as history_module
from app.b66_quote_skill_provisioning import ResolvedB66ProvisioningTarget

USER = "usr_" + "a" * 32
SUBJECT = "sub_" + "c" * 32
TENANT = "tenant_" + "d" * 32
BODY = "synthetic-private-failure-marker"
BYOK_LOGGER = "app.byok_credentials"
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


def _records(caplog, logger_name):
    return [record for record in caplog.records if record.name == logger_name]


def _only_entry(caplog, logger_name, *, event, stage, exception="RuntimeError"):
    records = _records(caplog, logger_name)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert BODY not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (event, stage, exception)
    return entry


async def _broken(*args, **kwargs):
    raise RuntimeError(BODY)


def _broken_sync(*args, **kwargs):
    raise RuntimeError(BODY)


async def _quiet(*args, **kwargs):
    return None


class _Stmt:
    def __init__(self, binding, sql):
        self._binding = binding
        self._sql = sql

    def bind(self, *args):
        return self

    async def run(self):
        return await self._binding.run(self._sql)


class _Binding:
    def __init__(self, handler):
        self._handler = handler

    def prepare(self, sql):
        return _Stmt(self, sql)

    async def run(self, sql):
        return await self._handler(sql)


# --- b66_admin_routes._registered_models ---------------------------------------------

async def test_b66_registered_models_failure_logs_and_returns_none(caplog):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        b66_quote_model_resolver=SimpleNamespace(list_selectable_models=_broken))))
    with caplog.at_level(logging.WARNING, logger=b66_admin_routes._LOG.name):
        result = await b66_admin_routes._registered_models(request)
    assert result is None
    entry = _only_entry(
        caplog, b66_admin_routes._LOG.name,
        event="b66_admin_routes", stage="registered_models")
    assert entry["at"].endswith(":_broken")


async def test_b66_registered_models_success_is_silent(caplog):
    async def list_selectable_models():
        return [{"model_id": "synthetic-model", "name": "Synthetic"}]

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        b66_quote_model_resolver=SimpleNamespace(
            list_selectable_models=list_selectable_models))))
    with caplog.at_level(logging.WARNING, logger=b66_admin_routes._LOG.name):
        result = await b66_admin_routes._registered_models(request)
    assert result == [{"model_id": "synthetic-model", "name": "Synthetic"}]
    assert _records(caplog, b66_admin_routes._LOG.name) == []


# --- b66_saved_skill_candidate_authority ---------------------------------------------

def _candidate_authority(**attrs):
    authority = object.__new__(
        candidate_authority.D1B66SavedQuoteSkillCandidateOperatorAuthority)
    for name, value in attrs.items():
        setattr(authority, name, value)
    return authority


async def test_candidate_authority_current_user_failure_logs_none(monkeypatch, caplog):
    monkeypatch.setattr(candidate_authority, "auth_ready", lambda request: True)
    monkeypatch.setattr(candidate_authority, "current_user_id", _broken_sync)
    authority = _candidate_authority()
    with caplog.at_level(logging.WARNING, logger=candidate_authority._LOG.name):
        result = await authority._verified_admin_subject(SimpleNamespace())
    assert result is None
    entry = _only_entry(
        caplog, candidate_authority._LOG.name,
        event="b66_saved_skill_candidate_authority", stage="verified_admin_subject")
    assert entry["at"].endswith(":_broken_sync")


async def test_candidate_authority_current_user_success_is_silent(monkeypatch, caplog):
    async def is_google_admin(user_id):
        return user_id == USER

    monkeypatch.setattr(candidate_authority, "auth_ready", lambda request: True)
    monkeypatch.setattr(candidate_authority, "current_user_id", lambda request: USER)
    authority = _candidate_authority(
        _member_admin_store=SimpleNamespace(is_google_admin=is_google_admin))
    with caplog.at_level(logging.WARNING, logger=candidate_authority._LOG.name):
        result = await authority._verified_admin_subject(SimpleNamespace())
    assert result == USER
    assert _records(caplog, candidate_authority._LOG.name) == []


def _admin_ok():
    async def ok(request):
        return USER

    return ok


async def test_candidate_authority_grant_issuer_failure_logs_none(caplog):
    authority = _candidate_authority(
        _verified_admin_subject=_admin_ok(),
        _trusted_review_grant_issuer=_broken_sync,
    )
    with caplog.at_level(logging.WARNING, logger=candidate_authority._LOG.name):
        result = await authority.issue_operator_grant(SimpleNamespace())
    assert result is None
    entry = _only_entry(
        caplog, candidate_authority._LOG.name,
        event="b66_saved_skill_candidate_authority", stage="issue_operator_grant")
    assert entry["at"].endswith(":_broken_sync")


async def test_candidate_authority_grant_issuer_success_is_silent(caplog):
    authority = _candidate_authority(
        _verified_admin_subject=_admin_ok(),
        _trusted_review_grant_issuer=lambda **kwargs: None,
    )
    with caplog.at_level(logging.WARNING, logger=candidate_authority._LOG.name):
        result = await authority.issue_operator_grant(SimpleNamespace())
    assert result is None
    assert _records(caplog, candidate_authority._LOG.name) == []


def _target():
    return ResolvedB66ProvisioningTarget(
        user_id=USER, workspace_id="owner:" + USER,
        tenant_id=TENANT, canonical_subject_id="subject_target")


async def test_candidate_authority_target_lookup_failure_logs_none(caplog):
    authority = _candidate_authority(
        _verified_admin_subject=_admin_ok(),
        _canonical_target_resolver=lambda **kwargs: _target(),
        _candidate_store=SimpleNamespace(read_candidate_envelope=_broken),
    )
    with caplog.at_level(logging.WARNING, logger=candidate_authority._LOG.name):
        result = await authority.resolve_operator_target(
            SimpleNamespace(), "b66cand_" + "c" * 32)
    assert result is None
    entry = _only_entry(
        caplog, candidate_authority._LOG.name,
        event="b66_saved_skill_candidate_authority", stage="resolve_operator_target")
    assert entry["at"].endswith(":_broken")


async def test_candidate_authority_target_lookup_success_is_silent(caplog):
    candidate_id = "b66cand_" + "c" * 32

    async def read_candidate_envelope(**kwargs):
        assert kwargs["candidate_id"] == candidate_id
        return {"candidate_id": candidate_id, "status": "pending"}

    expected = _target()
    authority = _candidate_authority(
        _verified_admin_subject=_admin_ok(),
        _canonical_target_resolver=lambda **kwargs: expected,
        _candidate_store=SimpleNamespace(read_candidate_envelope=read_candidate_envelope),
    )
    with caplog.at_level(logging.WARNING, logger=candidate_authority._LOG.name):
        result = await authority.resolve_operator_target(SimpleNamespace(), candidate_id)
    assert result == expected
    assert _records(caplog, candidate_authority._LOG.name) == []


# --- byok_credentials ----------------------------------------------------------------

_SEALED = base64.b64encode(b"x" * 32).decode("ascii")


def _byok(cipher, *, key="synthetic-key", keys=None, run=_quiet):
    store = object.__new__(byok_credentials.D1CustomProviderCredentialStore)
    store.cipher = cipher
    store.key = key
    store._decryption_keys = [key] if keys is None else keys
    store._aad = lambda *args: b"synthetic-aad"
    store._run = run
    return store


async def _decrypt(store):
    return await store._decrypt_and_reseal(
        _SEALED, USER, "provider.1", "https://endpoint.invalid", "https://default.invalid", True)


async def test_byok_decrypt_failure_logs_and_keeps_refusal(caplog):
    store = _byok(SimpleNamespace(decrypt=_broken))
    with caplog.at_level(logging.WARNING, logger=BYOK_LOGGER):
        with pytest.raises(byok_credentials.CustomCredentialDecryptionError):
            await _decrypt(store)
    entry = _only_entry(
        caplog, BYOK_LOGGER,
        event="byok_credentials", stage="decrypt_and_reseal")
    assert entry["at"].endswith(":_broken")


async def test_byok_decrypt_success_is_silent(caplog):
    async def decrypt(**kwargs):
        return b'{"api_key":"synthetic-credential-value"}'

    store = _byok(SimpleNamespace(decrypt=decrypt))
    with caplog.at_level(logging.WARNING, logger=BYOK_LOGGER):
        result = await _decrypt(store)
    assert result == "synthetic-credential-value"
    assert _records(caplog, BYOK_LOGGER) == []


async def test_byok_reseal_failure_logs_and_returns(caplog):
    cipher = SimpleNamespace(
        random_bytes=lambda n: b"i" * n, encrypt=_broken)
    store = _byok(cipher)
    with caplog.at_level(logging.WARNING, logger=BYOK_LOGGER):
        result = await store._reseal("prev", "synthetic-credential-value", USER,
                                     "provider.1", b"aad", None)
    assert result is None
    entry = _only_entry(
        caplog, BYOK_LOGGER,
        event="byok_credentials", stage="reseal")
    assert entry["at"].endswith(":_broken")


async def test_byok_reseal_success_is_silent(caplog):
    async def encrypt(**kwargs):
        return b"ciphertext"

    cipher = SimpleNamespace(
        random_bytes=lambda n: b"i" * n, encrypt=encrypt)
    store = _byok(cipher)
    with caplog.at_level(logging.WARNING, logger=BYOK_LOGGER):
        result = await store._reseal("prev", "synthetic-credential-value", USER,
                                     "provider.1", b"aad", None)
    assert result is None
    assert _records(caplog, BYOK_LOGGER) == []


# --- calendar_trash_purge._purge_table -----------------------------------------------

_OLD = (NOW - timedelta(days=90)).isoformat().replace("+00:00", "Z")
_TABLE = calendar_trash_purge._TABLES[0]


async def _calendar_handler(sql, *, delete_broken):
    if sql.startswith("SELECT"):
        return {"results": [{
            "id": "item.1", "owner_id": USER, "workspace_id": "owner:" + USER,
            "deleted_at": _OLD, "purging_at": None,
        }]}
    if sql.startswith("UPDATE") and "SET purging_at=?" in sql:
        return {"meta": {"changes": 1}}
    if sql.startswith("DELETE"):
        if delete_broken:
            await _broken()
        return {"meta": {"changes": 1}}
    if sql.startswith("UPDATE") and "SET purging_at=NULL" in sql:
        if delete_broken:
            await _broken()
        return {"meta": {"changes": 1}}
    raise AssertionError("unexpected sql")


async def _purge_calendar(binding):
    result = {"calendar_items": 0, "failed_keys": 0}
    await calendar_trash_purge._purge_table(
        binding, _TABLE,
        cutoff=calendar_trash_purge._cutoff(NOW, 30), current=NOW,
        batch_size=10, dry_run=False, result=result,
    )
    return result


async def test_calendar_release_failure_logs(caplog):
    async def handler(sql):
        return await _calendar_handler(sql, delete_broken=True)

    with caplog.at_level(logging.WARNING, logger=calendar_trash_purge._LOG.name):
        result = await _purge_calendar(_Binding(handler))
    assert result == {"calendar_items": 0, "failed_keys": 1}
    entry = _only_entry(
        caplog, calendar_trash_purge._LOG.name,
        event="calendar_trash_purge", stage="purge_table")
    assert entry["at"].endswith(":_broken")


async def test_calendar_purge_success_is_silent(caplog):
    async def handler(sql):
        return await _calendar_handler(sql, delete_broken=False)

    with caplog.at_level(logging.WARNING, logger=calendar_trash_purge._LOG.name):
        result = await _purge_calendar(_Binding(handler))
    assert result == {"calendar_items": 1, "failed_keys": 0}
    assert _records(caplog, calendar_trash_purge._LOG.name) == []


# --- chat_pc_session._conversation ---------------------------------------------------

async def test_chat_pc_conversation_lookup_failure_logs_false(monkeypatch, caplog):
    monkeypatch.setattr(history_module, "validate_conversation_id", lambda cid: cid)
    history = SimpleNamespace(get_conversation=_broken)
    with caplog.at_level(logging.WARNING, logger=chat_pc_session._LOG.name):
        result = await chat_pc_session._conversation(
            history, USER, "conv_" + "a" * 32, required=True)
    assert result is False
    entry = _only_entry(
        caplog, chat_pc_session._LOG.name,
        event="chat_pc_session", stage="conversation")
    assert entry["at"].endswith(":_broken")


async def test_chat_pc_conversation_lookup_success_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(history_module, "validate_conversation_id", lambda cid: cid)

    async def get_conversation(uid, cid, *, product_scope):
        return {"id": cid}

    history = SimpleNamespace(get_conversation=get_conversation)
    cid = "conv_" + "a" * 32
    with caplog.at_level(logging.WARNING, logger=chat_pc_session._LOG.name):
        result = await chat_pc_session._conversation(history, USER, cid, required=True)
    assert result == cid
    assert _records(caplog, chat_pc_session._LOG.name) == []


# --- claw_first_turn_authority -------------------------------------------------------

def _first_turn_request(store):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        claw_first_turn_grant_enabled=True,
        claw_first_turn_grant_store=store,
    )))


async def test_first_turn_reserve_hygiene_failure_logs_and_reserves(caplog):
    async def insert_reserved(payload):
        return payload

    store = SimpleNamespace(
        cleanup_abandoned=_broken, release_expired=_quiet,
        insert_reserved=insert_reserved,
    )
    with caplog.at_level(logging.WARNING, logger=claw_first_turn_authority._LOG.name):
        context = await claw_first_turn_authority.reserve_first_turn_grant(
            _first_turn_request(store), user_id=USER, subject_id=SUBJECT,
            tenant_id=TENANT, route_scope="claw_general_execute")
    assert context is not None
    entry = _only_entry(
        caplog, claw_first_turn_authority._LOG.name,
        event="claw_first_turn_authority", stage="reserve_first_turn_grant")
    assert entry["at"].endswith(":_broken")


async def test_first_turn_reserve_hygiene_success_is_silent(caplog):
    async def insert_reserved(payload):
        return payload

    store = SimpleNamespace(
        cleanup_abandoned=_quiet, release_expired=_quiet,
        insert_reserved=insert_reserved,
    )
    with caplog.at_level(logging.WARNING, logger=claw_first_turn_authority._LOG.name):
        context = await claw_first_turn_authority.reserve_first_turn_grant(
            _first_turn_request(store), user_id=USER, subject_id=SUBJECT,
            tenant_id=TENANT, route_scope="claw_general_execute")
    assert context is not None
    assert _records(caplog, claw_first_turn_authority._LOG.name) == []


async def test_first_turn_complete_failed_settle_failure_logs(caplog):
    store = SimpleNamespace(settle=_broken)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        claw_first_turn_grant_store=store)))
    context = SimpleNamespace(grant_id="cg_" + "a" * 32, user_id=USER)
    with caplog.at_level(logging.WARNING, logger=claw_first_turn_authority._LOG.name):
        result = await claw_first_turn_authority.complete_first_turn_grant(
            request, context, run_ref=None, saved_conversation_id="invalid-chat-id")
    assert result is None
    entry = _only_entry(
        caplog, claw_first_turn_authority._LOG.name,
        event="claw_first_turn_authority", stage="complete_first_turn_grant")
    assert entry["at"].endswith(":_broken")


async def test_first_turn_complete_success_is_silent(caplog):
    store = SimpleNamespace(settle=_quiet)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        claw_first_turn_grant_store=store)))
    context = SimpleNamespace(grant_id="cg_" + "a" * 32, user_id=USER)
    with caplog.at_level(logging.WARNING, logger=claw_first_turn_authority._LOG.name):
        result = await claw_first_turn_authority.complete_first_turn_grant(
            request, context, run_ref=None, saved_conversation_id=None)
    assert result is None
    assert _records(caplog, claw_first_turn_authority._LOG.name) == []
