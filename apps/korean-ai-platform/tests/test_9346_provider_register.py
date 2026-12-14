"""Owner provider registration on B14 (#9346 2단계 첫 조각).

One server call takes a Provider's origin and key, tries the key against the
Provider while it is still only in memory, and only after that call passed
writes the key into a fresh credential slot and saves the Provider row. These
tests pin what the screen depends on: the key value never reaches a response,
a log line, the overlay or the audit file; a failed call stores nothing and
shows the Provider's own status and error; slot numbers keep growing with no
cap; and a host runtime (no Worker) can write a slot at all.

Every identity and value here is synthetic and lives in a temporary directory.
"""

from __future__ import annotations

import json
import logging
import time

import httpx
import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.local_runtime import LocalRequestScopeMiddleware
from app.pilot import model_admin_ops as ops
from app.pilot.model_registry_file import read_overlay
from app.pilot.service_proof import PROOF_HEADER, PROOF_TIME_HEADER, compute_service_proof

from _registry_values import credential_binding_slot, process_catalog_restored

PREFIX = "/api/pilot"
CREDENTIAL_WRITE = PREFIX + ops.CREDENTIAL_WRITE_PATH
PROOF_SECRET = "unit-test-provider-register-proof-0123456789"
KEY = "sk-synthetic-register-value-0123456789-wxyz"


def _base_document() -> dict:
    first, second = credential_binding_slot(1), credential_binding_slot(2)
    row = {
        "provider_id": "example-a", "upstream_model": "m1", "display_name": "M1",
        "provider_name": "EXAMPLE-A", "capabilities": ["chat"], "context_window": 1000,
        "input_price_usd_per_1m": 0.0, "output_price_usd_per_1m": 0.0,
        "source": "synthetic", "source_checked_at": "2026-12-03", "enabled": True,
    }
    return {
        "version": "padiem.models.private.v1",
        "comment": "Synthetic catalog for the provider registration suite (#9346).",
        "providers": {
            "example-a": {
                "base_origin": "https://example-a.example.invalid/v1",
                "allowed_hosts": ["example-a.example.invalid"],
                "credential_binding": first,
            },
            "example-b": {
                "base_origin": "https://example-b.example.invalid/v1",
                "allowed_hosts": ["example-b.example.invalid"],
                "credential_binding": second,
            },
        },
        "models": [{"id": "example-a/m1", **row}],
        "tiers": {
            tier: {"primary": "example-a/m1", "fallback": []}
            for tier in ("free", "plus", "pro", "max")
        },
    }


@pytest.fixture
def registry(tmp_path, monkeypatch):
    from app.pilot import model_registry_file

    base = tmp_path / "b14_models.json"
    base.write_text(json.dumps(_base_document()), encoding="utf-8")
    base.chmod(0o600)
    with process_catalog_restored():
        with monkeypatch.context() as switched:
            switched.setenv("PADIEM_MODELS_REGISTRY", str(base))
            switched.delenv("PADIEM_MODELS_REGISTRY_OVERRIDE", raising=False)
            switched.setenv("B14_REGISTRY_PATH", str(base))
            switched.setenv("B14_REGISTRY_OVERLAY_PATH", str(tmp_path / "b14_models.overrides.json"))
            model_registry_file._PRIVATE_SNAPSHOT = None
            model_registry_file.install_models()
            yield base
        model_registry_file._PRIVATE_SNAPSHOT = None
        model_registry_file.install_models()


@pytest.fixture
def secret_dir(tmp_path, monkeypatch):
    directory = tmp_path / "secrets"
    directory.mkdir()
    monkeypatch.setenv("PADIEM_B14_SERVICE_PROOF_SECRET", PROOF_SECRET)
    monkeypatch.delenv("B14_CREDENTIAL_ENV_FILE", raising=False)
    monkeypatch.setenv("B14_SECRET_DIR", str(directory))
    return directory


def _signed(payload: dict) -> tuple[bytes, dict]:
    raw = json.dumps(payload).encode("utf-8")
    stamp = str(int(time.time()))
    return raw, {
        "content-type": "application/json",
        PROOF_HEADER: compute_service_proof(PROOF_SECRET, stamp, raw),
        PROOF_TIME_HEADER: stamp,
    }


def post(client, path, payload):
    raw, headers = _signed(payload)
    return client.post(path, content=raw, headers=headers)


# --- host runtime slot write ------------------------------------------------------

def test_a_host_runtime_writes_a_credential_slot(registry, secret_dir, monkeypatch):
    """The host adapter binds file handles, not Worker store handles.

    Before #9346 every slot write behind the host adapter answered
    credential_write_store_managed, because a bound file handle looked like a
    store-managed binding. The suite that pinned the refusal replaced the
    store signals, so it never ran the adapter itself.
    """
    slot = credential_binding_slot(5)
    monkeypatch.setenv(slot, "")
    app = create_app()
    app.add_middleware(LocalRequestScopeMiddleware)
    with TestClient(app) as client:
        response = post(client, CREDENTIAL_WRITE, {"slot_number": 5, "value": KEY})
    assert response.status_code == 200, response.text
    assert response.json()["configured"] is True
    assert (secret_dir / slot).read_text(encoding="utf-8").strip() == KEY
    assert KEY not in response.text


# --- one-step registration ---------------------------------------------------------

REGISTER = PREFIX + "/v1/admin/model-ops/provider-register"
ORIGIN = "https://new-provider.example.net/v1"


class Upstream:
    """A synthetic Provider: records what B14 sent and answers one fixed reply."""

    def __init__(self, status=200, body=None, *, fail: Exception | None = None):
        self.status = status
        self.body = {"object": "list", "data": [{"id": "m-a"}, {"id": "m-b"}]} if body is None else body
        self.fail = fail
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fail is not None:
            raise self.fail
        if isinstance(self.body, str):
            return httpx.Response(self.status, text=self.body)
        return httpx.Response(self.status, json=self.body)


@pytest.fixture
def register(registry, secret_dir, monkeypatch, caplog):
    from app.pilot import provider_register

    upstream = Upstream()
    monkeypatch.setattr(provider_register, "_TRANSPORT", httpx.MockTransport(upstream))
    installed: list[dict] = []
    monkeypatch.setattr(ops, "_install", lambda effective: installed.append(effective))
    caplog.set_level(logging.DEBUG)
    app = create_app()
    app.add_middleware(LocalRequestScopeMiddleware)
    with TestClient(app) as client:
        yield client, upstream, installed


def _body(provider_id="new-provider", **over) -> dict:
    body = {"provider": {"provider_id": provider_id, "base_origin": ORIGIN}, "api_key": KEY}
    body.update(over)
    return body


def _audit_text(registry_path) -> str:
    path = ops._overlay_audit_path()
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _stored_slots(secret_dir) -> list[str]:
    return sorted(p.name for p in secret_dir.iterdir() if p.name.startswith("PADIEM_"))


def test_registration_tries_the_key_then_stores_it_in_a_new_slot(register, secret_dir, registry, caplog):
    client, upstream, installed = register
    response = post(client, REGISTER, _body())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["registered"] is True
    assert body["test"]["status"] == "PASS"
    assert set(body["test"]) == {"status", "latency_ms"}
    assert body["test"]["latency_ms"] >= 0
    # The new slot sits past every slot this host already knows.
    from app.pilot.credential_slots_admin import _BASE_SLOT_COUNT
    assert body["slot_number"] > _BASE_SLOT_COUNT
    assert body["slot"] == ops._slot_binding(body["slot_number"])
    assert body["configured"] is True
    assert {"length", "last4", "target", "backup_kept"}.isdisjoint(body)

    sent = upstream.requests[0]
    assert sent.method == "GET" and str(sent.url) == ORIGIN + "/models"
    assert sent.headers["authorization"] == "Bearer " + KEY

    assert (secret_dir / body["slot"]).read_text(encoding="utf-8").strip() == KEY
    row = read_overlay()["providers"]["new-provider"]
    assert row["credential_binding_name"] == body["slot"]
    assert row["base_origin"] == ORIGIN and row["allowed_hosts"] == ["new-provider.example.net"]
    assert installed, "the running catalog was not reinstalled"

    for text in (response.text, json.dumps(read_overlay()), _audit_text(registry), caplog.text):
        assert KEY not in text and KEY[-4:] not in text
    assert '"action": "provider_register"' in _audit_text(registry)


def test_a_test_model_is_tried_with_one_short_chat_call(register):
    client, upstream, _ = register
    upstream.body = {"choices": [{"message": {"role": "assistant", "content": "통과"}}]}
    response = post(client, REGISTER, _body(test_model="m-a"))
    assert response.status_code == 200, response.text
    outcome = response.json()["test"]
    assert outcome == {"status": "PASS", "latency_ms": outcome["latency_ms"]}
    assert len(upstream.requests) == 1
    sent = upstream.requests[0]
    assert sent.method == "POST" and str(sent.url) == ORIGIN + "/chat/completions"
    assert json.loads(sent.content)["model"] == "m-a"


def test_a_rejected_key_stores_nothing_and_only_shows_the_classification(register, secret_dir, registry, caplog):
    client, upstream, installed = register
    upstream.status = 401
    upstream.body = {"error": {"message": f"Incorrect key provided: {KEY}.", "type": "invalid_request_error",
                               "code": "invalid_api_key"}}
    response = post(client, REGISTER, _body())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["registered"] is False
    test = body["test"]
    assert test == {"status": "BLOCKED", "reason": "authentication_failed",
                    "latency_ms": test["latency_ms"]}
    assert "Incorrect key provided" not in response.text
    assert _stored_slots(secret_dir) == []
    assert "new-provider" not in (read_overlay().get("providers") or {})
    assert installed == []
    for text in (response.text, _audit_text(registry), caplog.text):
        assert KEY not in text
        assert KEY[:12] not in text


def test_a_server_error_exposes_only_the_classification(register, secret_dir):
    client, upstream, _ = register
    upstream.status = 503
    upstream.body = "upstream overloaded, retry later"
    test = post(client, REGISTER, _body()).json()["test"]
    assert test == {"status": "BLOCKED", "reason": "address_error", "latency_ms": test["latency_ms"]}
    assert _stored_slots(secret_dir) == []


def test_an_unreachable_provider_is_reported_by_classification(register, secret_dir):
    client, upstream, _ = register
    upstream.fail = httpx.ConnectError("synthetic connect failure")
    test = post(client, REGISTER, _body()).json()["test"]
    assert test == {"status": "BLOCKED", "reason": "address_error", "latency_ms": test["latency_ms"]}
    assert _stored_slots(secret_dir) == []


def test_registrations_have_no_count_cap_and_never_share_a_slot(register, secret_dir):
    client, _, _ = register
    numbers = []
    for index in range(24):
        response = post(client, REGISTER, _body(provider_id=f"bulk-{index}"))
        assert response.status_code == 200, response.text
        numbers.append(response.json()["slot_number"])
    assert numbers == sorted(set(numbers))
    providers = read_overlay()["providers"]
    assert len([p for p in providers if p.startswith("bulk-")]) == 24
    assert len({providers[f"bulk-{i}"]["credential_binding_name"] for i in range(24)}) == 24


def test_slot_numbers_grow_past_two_digits(register, secret_dir):
    client, _, _ = register
    (secret_dir / ops._slot_binding(120)).write_text("sk-synthetic-other-slot-0123456789", encoding="utf-8")
    response = post(client, REGISTER, _body())
    assert response.status_code == 200, response.text
    assert response.json()["slot_number"] == 121


def test_re_registering_a_provider_rotates_its_own_slot(register, secret_dir):
    client, _, _ = register
    first = post(client, REGISTER, _body()).json()
    rotated = KEY.replace("wxyz", "abcd")
    second = post(client, REGISTER, _body(api_key=rotated)).json()
    assert second["slot_number"] == first["slot_number"]
    assert second["rotated"] is True
    assert (secret_dir / second["slot"]).read_text(encoding="utf-8").strip() == rotated


def test_a_shared_slot_is_never_overwritten(register, secret_dir):
    client, _, _ = register
    # example-a and example-b of the base document hold slots 1 and 2. Point a
    # third Provider at slot 1 as well, then register example-a again.
    write_overlay_provider("shares-one", credential_binding_slot(1))
    body = post(client, REGISTER, _body(provider_id="example-a")).json()
    assert body["registered"] is True
    assert body["slot_number"] not in (1, 2)
    assert body["rotated"] is False


def write_overlay_provider(provider_id: str, binding: str) -> None:
    from app.pilot.model_registry_file import write_overlay

    write_overlay({"providers": {provider_id: {
        "base_origin": "https://shared.example.invalid/v1",
        "allowed_hosts": ["shared.example.invalid"],
        "credential_source": "platform_secret",
        "credential_binding_name": binding,
        "enabled": True,
    }}})


@pytest.mark.parametrize("body, code", [
    (_body(provider={"provider_id": "x", "base_origin": "http://plain.example.net"}), "provider_origin_invalid"),
    (_body(provider={"provider_id": "x", "base_origin": "https://localhost/v1"}), "provider_origin_invalid"),
    (_body(provider={"provider_id": "x", "base_origin": "https://10.0.0.8/v1"}), "provider_origin_invalid"),
    (_body(provider={"provider_id": "x", "base_origin": ORIGIN, "wire_format": "messages"}),
     "provider_format_unsupported"),
    (_body(provider={"provider_id": "x", "base_origin": ORIGIN, "credential_binding_name": "X"}),
     "provider_unknown_field"),
    (_body(api_key="sk-your-key-here"), "credential_value_placeholder"),
    (_body(api_key="short"), "credential_value_invalid"),
    (_body(test_model="bad model"), "test_model_invalid"),
    ({**_body(), "slot_number": 3}, "provider_register_unknown_field"),
])
def test_bad_input_is_refused_before_any_provider_call(register, secret_dir, body, code):
    client, upstream, _ = register
    response = post(client, REGISTER, body)
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == code
    assert upstream.requests == []
    assert _stored_slots(secret_dir) == []


def test_fallback_registration_appends_model_last_and_keeps_existing_order(register, registry):
    client, upstream, _installed = register
    from app.pilot.model_registry_file import read_registry

    before = [row["id"] for row in read_registry()["models"]]
    before_row = {row["id"]: dict(row) for row in read_registry()["models"]}
    response = post(client, REGISTER, _body(fallback={
        "tiers": ["pro", "max"], "upstream_model": "m-a"}))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["registered"] is True
    assert body["fallback"] == {
        "tiers": ["pro", "max"], "model_id": "new-provider/m-a",
        "rank_position": "last_fallback",
    }
    assert KEY not in response.text

    after_rows = read_registry()["models"]
    after = [row["id"] for row in after_rows]
    assert after[:len(before)] == before, "existing catalog order must not change"
    assert after[-1] == "new-provider/m-a", "the fallback model is appended last"
    for model_id, row in before_row.items():
        current = next(item for item in after_rows if item["id"] == model_id)
        assert current == row, f"existing row {model_id} must not change"
    appended = after_rows[-1]
    assert appended["visible_tiers"] == ["pro", "max"]
    assert appended["default_candidate"] is False
    assert appended["enabled"] is True
    assert KEY not in _audit_text(registry)
    assert '"visible_tiers": ["pro", "max"]' in _audit_text(registry)


def test_fallback_model_can_be_disabled_and_retired(register):
    client, _upstream, _installed = register
    from app.pilot.model_registry_file import read_registry

    registered = post(client, REGISTER, _body(fallback={
        "tiers": ["free"], "upstream_model": "m-a"})).json()
    model_id = registered["fallback"]["model_id"]

    toggled = post(client, PREFIX + ops.MODEL_APPLY_PATH,
                   {"model_id": model_id, "enabled": False})
    assert toggled.status_code == 200, toggled.text
    row = next(r for r in read_registry()["models"] if r["id"] == model_id)
    assert row["enabled"] is False

    retired = post(client, PREFIX + ops.MODEL_RETIRE_PATH, {"model_id": model_id})
    assert retired.status_code == 200, retired.text
    assert model_id not in {r["id"] for r in read_registry()["models"]}


@pytest.mark.parametrize("fallback", [
    {"tiers": ["admin"], "upstream_model": "m-a"},
    {"tiers": [], "upstream_model": "m-a"},
    {"tiers": ["free", "free"], "upstream_model": "m-a"},
    {"tiers": ["free"], "upstream_model": "bad model"},
    {"tiers": ["free"], "upstream_model": "m-a", "rank": "first"},
    {"upstream_model": "m-a"},
])
def test_fallback_bad_input_is_refused_before_any_provider_call(register, secret_dir, fallback):
    client, upstream, _installed = register
    response = post(client, REGISTER, _body(fallback=fallback))
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "provider_fallback_invalid"
    assert upstream.requests == []
    assert _stored_slots(secret_dir) == []


def test_fallback_registration_with_a_refused_key_stores_no_model(register, secret_dir):
    client, upstream, _installed = register
    from app.pilot.model_registry_file import read_registry

    upstream.status = 401
    response = post(client, REGISTER, _body(fallback={
        "tiers": ["free"], "upstream_model": "m-a"}))
    assert response.status_code == 200, response.text
    assert response.json()["registered"] is False
    assert _stored_slots(secret_dir) == []
    assert "new-provider/m-a" not in {r["id"] for r in read_registry()["models"]}


def test_the_caller_proof_is_required(register):
    client, upstream, _ = register
    response = client.post(REGISTER, content=json.dumps(_body()).encode("utf-8"),
                           headers={"content-type": "application/json"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "b14_service_proof_required"
    assert upstream.requests == []


def test_a_store_managed_slot_is_refused_before_the_provider_call(registry, secret_dir, monkeypatch):
    from app.pilot import provider_register, worker_env

    upstream = Upstream()
    monkeypatch.setattr(provider_register, "_TRANSPORT", httpx.MockTransport(upstream))
    # Only slot names look store-managed; the caller proof keeps its own value.
    def slot(name):
        return ops._slot_number(name) is not None

    monkeypatch.setattr(worker_env, "secret_status", lambda name: "resolved" if slot(name) else "")
    monkeypatch.setattr(worker_env, "scoped_secret", lambda name: "s" * 40 if slot(name) else None)
    with TestClient(create_app()) as client:
        response = post(client, REGISTER, _body())
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "credential_write_store_managed"
    assert upstream.requests == []
