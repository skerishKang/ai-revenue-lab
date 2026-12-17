"""#10034 — a policy read that fails closes the final dispatch guard.

"No rule for this product" is an answer the ledger gives, and it keeps the unguarded
client exactly as before. A read that raises gave no answer: the guard is then built
with no authorized revision and denies the dispatch, so no provider request leaves.
The failure leaves its kind and place in one log line, never its message.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from app import final_dispatch_guard_wiring as wiring
from app.auth_routes import create_session_token
from app.b14_client import B14Client, ChatRuntimeError
from app.central_model_final_dispatch_guard import FinalDispatchGuard
from app.config import Settings
from padiem_control_plane.model_assignment_policy import ModelChange, ModelPolicySnapshot

SECRET = "acct-secret-9 S-1-5-21-9999999999-8888888888-7777777777-1001"
USER = "usr_" + "a" * 32
MODEL = "test-provider/model-a"
MESSAGES = [{"role": "user", "content": "synthetic policy read"}]
ARMED = (
    ModelChange("central", "MAX", MODEL, "allow"),
    ModelChange("chat", "MAX", MODEL, "allow"),
)
CENTRAL_ONLY = (ModelChange("central", "MAX", MODEL, "allow"),)


class _Request:
    """Signed-session request, the same shape the #4483 wiring tests use."""

    def __init__(self):
        class _Settings:
            runtime_mode = "mock"
            auth_mode = "mock"
            session_secret = "x" * 32
            session_max_age_seconds = 7 * 24 * 3600

        class _MemberStore:
            async def runtime_access(self, uid):
                return {"status": "approved", "tier": "max"}

        self.app = SimpleNamespace(state=SimpleNamespace(
            settings=_Settings(), history_store=object(),
            b66_member_admin_store=_MemberStore(),
        ))
        self.cookies = {"padiem_session": create_session_token(
            _Settings(), USER, canonical_session_id="session_test_a")}


class _PolicyStore:
    def __init__(self, *, error=None, rules=ARMED, answer=None):
        self.error = error
        self.rules = rules
        self.answer = answer
        self.revision = 3
        self.reads = 0

    async def snapshot(self, workspace_id):
        self.reads += 1
        if self.error is not None:
            raise self.error
        if self.answer is not None:
            return self.answer
        return ModelPolicySnapshot(workspace_id, self.revision, self.rules)


class _Catalog:
    async def list_registered_models(self):
        return [{"model_id": MODEL, "b14_enabled": True, "owner_excluded": False,
                 "capabilities": ["chat"]}]

    async def list_selectable_models(self):
        return [{"model_id": MODEL, "name": "Test"}]


class _Provider:
    """Synthetic service binding; counts every provider request that leaves."""

    def __init__(self):
        self.calls = []

    async def post_json(self, url, payload):
        self.calls.append(payload)
        body = json.dumps({
            "choices": [{"message": {"role": "assistant", "content": "answer"}}],
            "business14": {"route_mode": "manual", "selected_model": MODEL, "request_id": "req_1"},
        }).encode()
        return 200, body


async def _guard(store, *, catalog=None):
    return await wiring.create_guard_from_request(
        _Request(), MODEL, store, _Catalog() if catalog is None else catalog,
        requested_tier="max")


async def _dispatch(guard, provider):
    settings = Settings(runtime_mode="b14", b14_base_url="https://b14.internal", live_enabled=True)
    client = B14Client(settings, service_transport=provider)
    guarded = wiring.apply_guard_to_client(client, guard)
    return guarded, await guarded.complete_registered_quote_model(MESSAGES, model=MODEL)


def _records(caplog):
    return [record for record in caplog.records if record.name == wiring.__name__]


def _only_entry(caplog, *, exception):
    records = _records(caplog)
    assert len(records) == 1
    message = records[0].getMessage()
    for leaked in (SECRET, "acct-secret", "S-1-5-21", USER):
        assert leaked not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        "final_dispatch_guard_wiring", "policy_snapshot", exception)
    return entry


# --- the read raised: the dispatch is denied --------------------------------------------


async def test_a_read_that_raises_builds_a_guard_and_no_request_leaves(caplog):
    store, provider = _PolicyStore(error=RuntimeError(SECRET)), _Provider()
    with caplog.at_level(logging.WARNING, logger=wiring.__name__):
        guard = await _guard(store)
        assert isinstance(guard, FinalDispatchGuard)
        with pytest.raises(ChatRuntimeError) as caught:
            await _dispatch(guard, provider)
    # The existing denial of the guarded completion path, not a new code.
    assert caught.value.code == "upstream_unavailable"
    assert provider.calls == []
    assert guard.last_decision.allowed is False
    assert guard.last_decision.reason == "missing_authorized_revision"
    # Denied on the missing revision, before the dispatch asks the store again.
    assert store.reads == 1
    assert _only_entry(caplog, exception="RuntimeError")["at"].endswith(":snapshot")


async def test_an_argument_mismatch_denies_the_same_way(caplog):
    store, provider = SimpleNamespace(snapshot=lambda: None), _Provider()
    with caplog.at_level(logging.WARNING, logger=wiring.__name__):
        guard = await _guard(store)
        with pytest.raises(ChatRuntimeError):
            await _dispatch(guard, provider)
    assert provider.calls == []
    assert guard.last_decision.reason == "missing_authorized_revision"
    entry = _only_entry(caplog, exception="TypeError")
    assert entry["at"].startswith("final_dispatch_guard_wiring.py:")
    assert entry["at"].endswith(":create_guard_from_request")


# --- the ledger answered "no rule for this product": unchanged ---------------------------


@pytest.mark.parametrize("rules", [(), CENTRAL_ONLY])
async def test_a_product_with_no_rule_keeps_the_unguarded_client(caplog, rules):
    store, provider = _PolicyStore(rules=rules), _Provider()
    with caplog.at_level(logging.WARNING, logger=wiring.__name__):
        guard = await _guard(store)
        assert guard is None
        client, result = await _dispatch(guard, provider)
    assert client._final_dispatch_guard is None
    assert result["answer"] == "answer"
    assert len(provider.calls) == 1
    assert store.reads == 1
    assert _records(caplog) == []


async def test_an_answer_that_is_not_a_snapshot_still_builds_no_guard(caplog):
    with caplog.at_level(logging.WARNING, logger=wiring.__name__):
        assert await _guard(_PolicyStore(answer=object())) is None
    assert _records(caplog) == []


async def test_missing_sources_still_build_no_guard():
    assert await wiring.create_guard_from_request(
        _Request(), MODEL, None, _Catalog(), requested_tier="max") is None
    assert await wiring.create_guard_from_request(
        _Request(), MODEL, _PolicyStore(), None, requested_tier="max") is None


# --- the ledger answered with a rule for this product: unchanged -------------------------


async def test_a_product_with_a_rule_keeps_the_guarded_dispatch(caplog):
    store, provider = _PolicyStore(), _Provider()
    with caplog.at_level(logging.WARNING, logger=wiring.__name__):
        guard = await _guard(store)
        assert isinstance(guard, FinalDispatchGuard)
        _client, result = await _dispatch(guard, provider)
    assert result["answer"] == "answer"
    assert len(provider.calls) == 1
    assert provider.calls[0]["model"] == MODEL
    assert guard.last_decision.allowed is True
    assert guard.last_decision.revision == store.revision
    assert _records(caplog) == []
