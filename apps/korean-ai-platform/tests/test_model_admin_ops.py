"""Owner model-console writes on B14: overlay, probe gate, key file hygiene.

The base registry is the host's own document; the Owner writes an overlay next
to it. These tests pin the four promises the screen depends on: the overlay is
what the next read (and the next boot) sees, a model can only be registered
after a probe receipt for that exact row, retirement removes the model from the
effective catalog while remaining reversible, and a credential write touches
only its own governed slot file while never returning, logging or auditing the
value.

#7241 3단계: the repository no longer carries a catalog, so the base document
this suite edits is a minimal synthetic one built from placeholder identities
(``example-a``/``example-b``) at test time. Every credential here is synthetic
and lives in a temporary directory.
"""

from __future__ import annotations

from functools import partial
import json
import os
import stat
import time
from pathlib import Path

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import model_admin_ops as ops
from app.pilot.model_registry_file import read_overlay, read_registry, write_overlay
from app.pilot.service_proof import PROOF_HEADER, PROOF_TIME_HEADER, compute_service_proof
from padiem_ai_core.tier_limits import MEMBER_LIMITS

from _registry_values import credential_binding_slot, process_catalog_restored

PREFIX = "/api/pilot"
REGISTRY = PREFIX + ops.REGISTRY_PATH
PROBE = PREFIX + ops.PROBE_PATH
MODEL_APPLY = PREFIX + ops.MODEL_APPLY_PATH
MODEL_RETIRE = PREFIX + ops.MODEL_RETIRE_PATH
PROVIDER_APPLY = PREFIX + ops.PROVIDER_APPLY_PATH
CREDENTIAL_WRITE = PREFIX + ops.CREDENTIAL_WRITE_PATH
AUDIT = PREFIX + ops.AUDIT_PATH

PROOF_SECRET = "unit-test-model-admin-proof-secret-0123456789"
SYNTHETIC_VALUE = "sk-synthetic-owner-value-0123456789-wxyz"
EXISTING_LINE_VALUE = "sk-synthetic-previous-0123456789-abcd"

SLOT_5 = credential_binding_slot(5)
SLOT_6 = credential_binding_slot(6)
SLOT_7 = credential_binding_slot(7)
SLOT_14 = credential_binding_slot(14)

PROVIDER = {
    "provider_id": "example",
    "base_origin": "https://api.example.com",
    "allowed_hosts": ["api.example.com"],
    "credential_source": "platform_secret",
    "credential_binding_name": SLOT_7,
    "enabled": True,
}

MODEL = {
    "id": "example/chat-1",
    "provider_id": "example",
    "upstream_model": "chat-1",
    "display_name": "Example Chat 1",
    "provider_name": "Example",
    "capabilities": ["chat"],
    "context_window": 8192,
    "input_price_usd_per_1m": 0.5,
    "output_price_usd_per_1m": 1.5,
    "source": "https://example.com/pricing",
    "source_checked_at": "2026-11-03T00:00:00Z",
    "enabled": True,
}


def _synthetic_session_keys() -> list[str]:
    """Distinct governed slot NAMEs, read from the admin surface, not written."""
    from app.pilot.credential_slots_admin import SLOT_BINDINGS

    names = list(SLOT_BINDINGS)
    assert len(names) >= 3, "the deployment governs too few credential slots"
    return names


def _synthetic_model_row(provider_id: str, upstream: str, **over) -> dict:
    row = {
        "id": f"{provider_id}/{upstream}",
        "provider_id": provider_id,
        "upstream_model": upstream,
        "display_name": upstream.upper(),
        "provider_name": provider_id.upper(),
        "capabilities": ["chat"],
        "context_window": 1000,
        "input_price_usd_per_1m": 0.0,
        "output_price_usd_per_1m": 0.0,
        "source": "synthetic",
        "source_checked_at": "2026-11-03",
        "enabled": True,
    }
    row.update(over)
    return row


def _base_document() -> dict:
    """The minimal catalog this host serves, in the private registry format.

    #7241 3단계: the repository ships only a schema-shaped placeholder, and the
    document the switch names is the single authority. This suite therefore
    gives the host its own three-model document — built from placeholder
    identities (``example-a``/``example-b``) — so the console's writes are
    exercised against a catalog the host really serves. The shape is the private
    format (``version``/``tiers``) because that is the only document the app's
    reader accepts now.
    """
    first, second = _synthetic_session_keys()[:2]
    return {
        "version": "padiem.models.private.v1",
        "comment": "Synthetic owner catalog for the model-console suite (#7241).",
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
        "models": [
            _synthetic_model_row("example-a", "m1"),
            _synthetic_model_row("example-b", "m2"),
            _synthetic_model_row("example-b", "m3"),
        ],
        "tiers": {
            "free": {"primary": "example-a/m1", "fallback": ["example-b/m2"]},
            "plus": {"primary": "example-a/m1", "fallback": ["example-b/m2"]},
            "pro": {"primary": "example-b/m2", "fallback": ["example-b/m3"]},
            "max": {"primary": "example-b/m3", "fallback": ["example-b/m2"]},
        },
    }


@pytest.fixture
def registry(tmp_path, monkeypatch):
    """A host switched to its own synthetic catalog, with a writable overlay.

    The switch lives in a ``monkeypatch.context()`` that exits *before* the
    catalog is reinstalled (#7241 3b): restoring the environment afterwards
    would leave the snapshot and the installed catalog pointing at this
    temporary document, and every suite that ran later would read it too.
    """
    from app.pilot import model_registry_file

    base = tmp_path / "b14_models.json"
    # The console edits one document — the B14 base file — and the process
    # catalog is read from the switched document, so both name the same file.
    # The private loader refuses a document other users can read, so the host's
    # copy carries the deployment's owner-only mode (#7241 3b).
    base.write_text(json.dumps(_base_document()), encoding="utf-8")
    base.chmod(0o600)
    overlay = tmp_path / "b14_models.overrides.json"
    with process_catalog_restored():
        with monkeypatch.context() as switched:
            switched.setenv("PADIEM_MODELS_REGISTRY", str(base))
            # The private loader prefers OVERRIDE, and a process may already
            # carry one; clear it so the switched document is this host's file.
            switched.delenv("PADIEM_MODELS_REGISTRY_OVERRIDE", raising=False)
            switched.setenv("B14_REGISTRY_PATH", str(base))
            # Two readers see this host. The console's writer reads the base
            # file the process was switched to, so that is where the overlay
            # lands; the env override the suite pins is the same file, keeping
            # the edit and the read on one document (#7241 3b).
            switched.setenv("B14_REGISTRY_OVERLAY_PATH", str(overlay))
            model_registry_file._PRIVATE_SNAPSHOT = None
            model_registry_file.install_models()
            yield base
        # The switch is the process default again: rebuild from it, never from
        # the temporary document the test had installed.
        model_registry_file._PRIVATE_SNAPSHOT = None
        model_registry_file.install_models()


@pytest.fixture
def client(registry, monkeypatch, tmp_path):
    monkeypatch.setenv("PADIEM_B14_SERVICE_PROOF_SECRET", PROOF_SECRET)
    monkeypatch.delenv("B14_CREDENTIAL_ENV_FILE", raising=False)
    monkeypatch.delenv("B14_SECRET_DIR", raising=False)
    monkeypatch.delenv(SLOT_7, raising=False)
    # A write also mirrors the value into os.environ for the running process.
    # Absent keys are recorded via setenv so teardown really removes them and
    # the next test (which asserts on slot truth) sees the real environment.
    monkeypatch.setenv(SLOT_5, "")
    monkeypatch.setenv(SLOT_6, "")
    ops._RECEIPTS.clear()
    app = create_app()
    installed: list[dict] = []
    monkeypatch.setattr(ops, "_install", lambda effective: installed.append(effective))
    app.state.model_admin_installed = installed
    return TestClient(app)


def _proof(secret, raw: bytes, *, at=None):
    timestamp = str(int(time.time()) if at is None else int(at))
    return {
        PROOF_HEADER: compute_service_proof(secret, timestamp, raw),
        PROOF_TIME_HEADER: timestamp,
    }


def post(client, path, payload, *, secret=PROOF_SECRET, proof=True):
    raw = json.dumps(payload).encode("utf-8")
    headers = {"content-type": "application/json"}
    if proof:
        headers.update(_proof(secret, raw))
    return client.post(path, content=raw, headers=headers)


def get(client, path, *, secret=PROOF_SECRET):
    return client.get(path, headers=_proof(secret, b""))


def _receipt(model_row, provider_row=None):
    if provider_row is None:
        provider_row = read_registry()["providers"][model_row["provider_id"]]
    return {
        "expires": time.time() + 600,
        "fingerprint": ops._fingerprint(model_row),
        "model_id": model_row["id"],
        "provider_fingerprint": ops._fingerprint(provider_row),
        "actor_id": "service",
    }


# --- caller proof ------------------------------------------------------------

def test_every_route_requires_the_caller_proof(client):
    for path, payload in (
        (REGISTRY, None), (PROBE, {"model": MODEL}),
        (MODEL_APPLY, {"model": MODEL}), (MODEL_RETIRE, {"model_id": MODEL["id"]}),
        (PROVIDER_APPLY, {"provider": PROVIDER}), (CREDENTIAL_WRITE, {}),
        (AUDIT, None),
    ):
        response = (
            client.get(path) if payload is None
            else post(client, path, payload, proof=False)
        )
        assert response.status_code == 401, path
        assert response.json()["error"]["code"] == "b14_service_proof_required"


def test_unconfigured_proof_secret_fails_closed(client, monkeypatch):
    monkeypatch.delenv("PADIEM_B14_SERVICE_PROOF_SECRET")
    response = get(client, REGISTRY)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "b14_service_proof_unconfigured"


# --- registry read -----------------------------------------------------------

def test_registry_read_reports_the_effective_catalog(client):
    from app.pilot.credential_slots_admin import governed_slot_numbers

    response = get(client, REGISTRY)
    assert response.status_code == 200
    body = response.json()
    registry = read_registry()
    assert body["ok"] is True
    assert len(body["providers"]) == len(registry["providers"])
    assert len(body["models"]) == len(registry["models"])
    numbers = [slot["slot_number"] for slot in body["slot_usage"]]
    assert numbers == list(governed_slot_numbers())
    # tier-limit-keep: 1 already-issued slot names stay visible
    assert set(range(1, 15)).issubset(numbers)
    assert body["overlay"]["present"] is False
    assert SYNTHETIC_VALUE not in response.text


# --- provider ----------------------------------------------------------------

def test_provider_apply_writes_the_overlay_and_returns_counts(client):
    response = post(client, PROVIDER_APPLY, {"provider": PROVIDER})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider_id"] == "example"
    assert body["provider_count"] == len(read_registry()["providers"])
    assert body["overlay"]["present"] is True
    assert read_overlay()["providers"]["example"]["base_origin"] == "https://api.example.com"
    assert "example" in read_registry()["providers"]
    assert client.app.state.model_admin_installed[-1]["providers"]["example"]


def test_provider_apply_accepts_a_binding_beyond_the_legacy_range(client):
    row = {**PROVIDER, "credential_binding_name": "PADIEM_B14_CREDENTIAL_99"}
    response = post(client, PROVIDER_APPLY, {"provider": row})
    assert response.status_code == 200, response.text
    assert read_overlay()["providers"]["example"]["credential_binding_name"] == "PADIEM_B14_CREDENTIAL_99"


def test_provider_apply_refuses_a_malformed_binding(client):
    row = {**PROVIDER, "credential_binding_name": "PADIEM_B14_CREDENTIAL_001"}
    response = post(client, PROVIDER_APPLY, {"provider": row})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "provider_binding_not_a_governed_slot"
    assert not read_overlay()


def test_provider_apply_refuses_an_unknown_field(client):
    row = {**PROVIDER, "api_key": SYNTHETIC_VALUE}
    response = post(client, PROVIDER_APPLY, {"provider": row})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "provider_unknown_field"
    assert SYNTHETIC_VALUE not in response.text
    assert not read_overlay()


def test_provider_apply_accepts_a_slot_shared_by_many_providers(client):
    # #9346: a credential slot has no provider count of ours (was refused past 8).
    from app.pilot.model_registry_file import write_overlay

    filler = {
        f"filler{index}": {
            "base_origin": f"https://filler{index}.example.com",
            "allowed_hosts": [f"filler{index}.example.com"],
            "credential_source": "platform_secret",
            "credential_binding_name": SLOT_14,
            "enabled": False,
        }
        for index in range(50)
    }
    write_overlay({"providers": filler})
    payload = {"provider": {**PROVIDER, "credential_binding_name": SLOT_14}}
    response = post(client, PROVIDER_APPLY, payload)
    assert response.status_code == 200, response.text
    assert read_overlay()["providers"]["example"]["credential_binding_name"] == SLOT_14
    assert len([p for p in read_overlay()["providers"].values()
                if p.get("credential_binding_name") == SLOT_14]) == 51


def test_provider_apply_maps_a_registry_rejection(client, monkeypatch):
    def _reject(update, path=None):
        raise read_registry_error()

    from app.pilot.model_registry_file import ModelRegistryError

    read_registry_error = ModelRegistryError
    monkeypatch.setattr(ops._registry(), "write_overlay", _reject)
    response = post(client, PROVIDER_APPLY, {"provider": PROVIDER})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "provider_invalid"


# --- model registration needs a receipt for that exact row -------------------

def test_model_apply_refuses_without_a_probe_receipt(client):
    response = post(client, MODEL_APPLY, {"model": MODEL, "provider": PROVIDER})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "model_probe_required"
    assert not read_overlay()


def test_model_apply_refuses_a_receipt_for_a_different_row(client):
    other = {**MODEL, "context_window": 4096}
    ops._RECEIPTS["tkn"] = _receipt(other, PROVIDER)
    response = post(client, MODEL_APPLY, {
        "model": MODEL, "provider": PROVIDER, "probe_id": "tkn",
    })
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "model_probe_stale"
    assert not read_overlay()


def test_model_apply_with_a_matching_receipt_registers_the_model(client):
    cleaned, reason = ops._clean_model(MODEL)
    assert cleaned is not None, reason
    provider = {k: v for k, v in PROVIDER.items() if k != "provider_id"}
    ops._RECEIPTS["tkn"] = _receipt(cleaned, provider)
    response = post(client, MODEL_APPLY, {
        "model": MODEL, "provider": PROVIDER, "probe_id": "tkn",
    })
    assert response.status_code == 200, response.text
    assert response.json()["model"]["id"] == MODEL["id"]
    effective = read_registry()
    assert MODEL["id"] in {row["id"] for row in effective["models"]}
    assert "example" in effective["providers"]
    assert ops._RECEIPTS == {}


def test_model_apply_keeps_an_existing_reasoning_block(client):
    provider = {k: v for k, v in PROVIDER.items() if k != "provider_id"}
    reasoning = {
        "supported": True,
        "values": ["minimal", "low", "medium", "high"],
    }
    write_overlay({
        "providers": {"example": provider},
        "models": [{**MODEL, "reasoning": reasoning}],
    })
    assert read_overlay()["models"][0]["reasoning"] == reasoning

    cleaned, reason = ops._clean_model(MODEL)
    assert cleaned is not None, reason
    ops._RECEIPTS["tkn"] = _receipt(cleaned)

    response = post(client, MODEL_APPLY, {"model": MODEL, "probe_id": "tkn"})
    assert response.status_code == 200, response.text

    overlay_row = next(row for row in read_overlay()["models"] if row["id"] == MODEL["id"])
    assert overlay_row["reasoning"] == reasoning
    effective_row = next(row for row in read_registry()["models"] if row["id"] == MODEL["id"])
    assert effective_row["reasoning"] == reasoning


def test_model_apply_does_not_invent_a_reasoning_block(client):
    provider = {k: v for k, v in PROVIDER.items() if k != "provider_id"}
    write_overlay({"providers": {"example": provider}, "models": [MODEL]})
    assert "reasoning" not in read_overlay()["models"][0]

    cleaned, reason = ops._clean_model(MODEL)
    assert cleaned is not None, reason
    ops._RECEIPTS["tkn"] = _receipt(cleaned)

    response = post(client, MODEL_APPLY, {"model": MODEL, "probe_id": "tkn"})
    assert response.status_code == 200, response.text

    overlay_row = next(row for row in read_overlay()["models"] if row["id"] == MODEL["id"])
    assert "reasoning" not in overlay_row
    effective_row = next(row for row in read_registry()["models"] if row["id"] == MODEL["id"])
    assert "reasoning" not in effective_row


def test_model_apply_refuses_a_retired_identity(client):
    cleaned, reason = ops._clean_model(MODEL)
    assert cleaned is not None, reason
    provider = {k: v for k, v in PROVIDER.items() if k != "provider_id"}
    ops._RECEIPTS["tkn"] = _receipt(cleaned, provider)
    assert post(client, MODEL_APPLY, {
        "model": MODEL, "provider": PROVIDER, "probe_id": "tkn",
    }).status_code == 200

    retired = post(client, MODEL_RETIRE, {"model_id": MODEL["id"], "retire": True})
    assert retired.status_code == 200, retired.text

    ops._RECEIPTS["tkn2"] = _receipt(cleaned, provider)
    response = post(client, MODEL_APPLY, {
        "model": MODEL, "provider": PROVIDER, "probe_id": "tkn2",
    })
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "model_is_retired"


# --- retirement is reversible ------------------------------------------------

def test_retire_then_restore_round_trips_the_effective_catalog(client):
    retired_id = read_registry()["models"][0]["id"]

    retired = post(client, MODEL_RETIRE, {"model_id": retired_id, "retire": True})
    assert retired.status_code == 200, retired.text
    effective = read_registry()
    assert retired_id not in {row["id"] for row in effective["models"]}
    assert retired_id in effective["retired_models"]
    assert retired_id not in (read_overlay().get("models") or [])
    assert all(retired_id not in ids for ids in effective["groups"].values())

    restored = post(client, MODEL_RETIRE, {"model_id": retired_id, "retire": False})
    assert restored.status_code == 200, restored.text
    effective = read_registry()
    assert retired_id in {row["id"] for row in effective["models"]}
    assert retired_id not in (effective.get("retired_models") or [])


def test_verified_retirement_preserves_the_previous_512_entries(client):
    from app.pilot.model_registry_file import write_overlay

    retired = [f"fixture/retired-{i}" for i in range(512)]
    write_overlay({"retired_models": retired})
    target = read_registry()["models"][0]["id"]
    payload = {"model_id": target, "retire": True}
    assert post(client, MODEL_RETIRE, payload, proof=False).status_code == 401
    assert target not in read_overlay()["retired_models"]

    assert post(client, MODEL_RETIRE, payload).status_code == 200
    assert len(read_overlay()["retired_models"]) == 513
    assert set(read_registry()["retired_models"]) == {*retired, target}


def test_retire_an_unknown_model_is_not_reported_as_success(client):
    response = post(client, MODEL_RETIRE, {"model_id": "example/nope"})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "model_not_registered"


def test_restore_a_model_that_is_not_retired_is_a_conflict(client):
    response = post(client, MODEL_RETIRE, {"model_id": "example/nope", "retire": False})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "model_not_retired"


# --- credential slot write ---------------------------------------------------

@pytest.mark.parametrize("number", [15, 99, 100])
def test_credential_write_and_read_accept_higher_slot_numbers(client, tmp_path, monkeypatch, number):
    from app.pilot.credential_slots_admin import governed_slot_numbers
    from app.pilot.model_admin_ops import _slot_number

    monkeypatch.setenv("B14_CREDENTIAL_ENV_FILE", str(tmp_path / "b14.env"))
    monkeypatch.setenv(ops._slot_binding(number), "")
    response = post(client, CREDENTIAL_WRITE, {"slot_number": number, "value": SYNTHETIC_VALUE})
    assert response.status_code == 200, response.text
    assert response.json()["slot"] == f"PADIEM_B14_CREDENTIAL_{number:02d}"
    assert _slot_number(response.json()["slot"]) == number
    assert number in governed_slot_numbers()
    numbers = [slot["slot_number"] for slot in get(client, REGISTRY).json()["slot_usage"]]
    assert number in numbers


@pytest.mark.parametrize("bad", [0, -1, True, "5", 1.5])
def test_credential_write_refuses_a_malformed_slot_number(client, bad):
    response = post(client, CREDENTIAL_WRITE, {"slot_number": bad, "value": SYNTHETIC_VALUE})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "slot_not_governed"


@pytest.mark.parametrize("bad_binding", [
    "PADIEM_B14_CREDENTIAL_001",
    "PADIEM_B14_CREDENTIAL_0",
    "PADIEM_B14_CREDENTIAL_-1",
    "PADIEM_B14_CREDENTIAL_1x",
])
def test_slot_token_format_stays_strict(bad_binding):
    from app.pilot.model_admin_ops import _slot_number

    assert _slot_number(bad_binding) is None


def test_existing_legacy_slot_names_still_read():
    from app.pilot.model_admin_ops import _slot_number

    # tier-limit-keep: 1 already-issued slot names stay readable
    for number in range(1, 15):
        binding = f"PADIEM_B14_CREDENTIAL_{number:02d}"
        assert _slot_number(binding) == number


def test_credential_write_refuses_a_placeholder_value(client, tmp_path, monkeypatch):
    monkeypatch.setenv("B14_CREDENTIAL_ENV_FILE", str(tmp_path / "b14.env"))
    response = post(client, CREDENTIAL_WRITE, {"slot_number": 5, "value": "sk-your-key-here"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "credential_value_placeholder"


def test_credential_write_refuses_when_the_store_manages_the_slot(client, tmp_path, monkeypatch):
    from app.pilot import worker_env

    slot_binding = SLOT_5
    env_file = tmp_path / "b14.env"
    monkeypatch.setenv("B14_CREDENTIAL_ENV_FILE", str(env_file))

    def _status(name):
        return "resolved" if name == slot_binding else ""

    def _scoped(name):
        return "s" * 40 if name == slot_binding else None

    monkeypatch.setattr(worker_env, "secret_status", _status)
    monkeypatch.setattr(worker_env, "scoped_secret", _scoped)

    response = post(client, CREDENTIAL_WRITE, {"slot_number": 5, "value": SYNTHETIC_VALUE})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "credential_write_store_managed"
    assert not env_file.exists()


def test_credential_write_needs_a_configured_target(client):
    response = post(client, CREDENTIAL_WRITE, {"slot_number": 5, "value": SYNTHETIC_VALUE})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "credential_write_unconfigured"


def test_env_file_write_preserves_other_lines_backs_up_and_never_echoes(
    client, tmp_path, monkeypatch,
):
    env_file = tmp_path / "b14.env"
    env_file.write_text(
        f"OTHER_SETTING=keep-me\n{SLOT_5}=" + EXISTING_LINE_VALUE + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("B14_CREDENTIAL_ENV_FILE", str(env_file))

    response = post(client, CREDENTIAL_WRITE, {"slot_number": 5, "value": SYNTHETIC_VALUE})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {"ok": True, "slot": SLOT_5, "slot_number": 5, "configured": True}
    assert SYNTHETIC_VALUE not in response.text
    assert SYNTHETIC_VALUE[-4:] not in response.text

    text = env_file.read_text(encoding="utf-8")
    assert "OTHER_SETTING=keep-me" in text
    assert SLOT_5 + "=" + SYNTHETIC_VALUE in text
    assert EXISTING_LINE_VALUE not in text
    assert os.environ[SLOT_5] == SYNTHETIC_VALUE

    backups = list(tmp_path.glob("b14.env.bak.*"))
    assert len(backups) == 1
    assert EXISTING_LINE_VALUE in backups[0].read_text(encoding="utf-8")
    if os.name == "posix":
        assert stat.S_IMODE(backups[0].stat().st_mode) == 0o600
        assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


def test_secret_file_write_targets_one_slot_file(client, tmp_path, monkeypatch):
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    monkeypatch.setenv("B14_SECRET_DIR", str(secrets))

    response = post(client, CREDENTIAL_WRITE, {"slot_number": 6, "value": SYNTHETIC_VALUE})
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "slot": SLOT_6, "slot_number": 6, "configured": True}
    written = secrets / SLOT_6
    assert written.read_text(encoding="utf-8").strip() == SYNTHETIC_VALUE
    assert [p.name for p in secrets.iterdir() if p.name.startswith("PADIEM_")] == [
        SLOT_6
    ]


def test_the_value_never_reaches_the_audit_log(client, tmp_path, monkeypatch, caplog):
    env_file = tmp_path / "b14.env"
    monkeypatch.setenv("B14_CREDENTIAL_ENV_FILE", str(env_file))
    actor = "usr_fixture_admin"
    caplog.set_level("DEBUG")
    result = post(client, CREDENTIAL_WRITE, {
        "slot_number": 5, "value": SYNTHETIC_VALUE, "actor_id": actor,
    })
    assert result.status_code == 200
    audit = get(client, AUDIT)
    assert audit.status_code == 200
    entries = audit.json()["entries"]
    assert any(entry["action"] == "credential_write" for entry in entries)
    record = next(e for e in entries if e["action"] == "credential_write")
    assert record == {"at": record["at"], "action": "credential_write",
                      "result": "requested", "actor_id": actor, "slot": SLOT_5}
    audit_file = Path(os.environ["B14_REGISTRY_OVERLAY_PATH"]).with_name("model_admin_audit.jsonl")
    for text in (audit.text, result.text, audit_file.read_text(encoding="utf-8"), caplog.text):
        assert SYNTHETIC_VALUE not in text
        assert SYNTHETIC_VALUE[-4:] not in text


def test_admin_audit_read_is_uncapped_and_member_fallback_keeps_paging(client, monkeypatch):
    path = ops._overlay_audit_path()
    old_rows = [{"model_id": f"fixture/{i}", "detail": "x" * 1800} for i in range(120)]
    path.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in old_rows))
    whole = get(client, AUDIT)
    assert whole.status_code == 200
    assert [int(row["model_id"].split("/")[1]) for row in whole.json()["entries"]] == list(reversed(range(120)))
    assert whole.json()["next_cursor"] is None
    monkeypatch.setattr(
        "app.pilot.model_audit_pages.limits_for_admin",
        lambda _value: MEMBER_LIMITS,
    )
    seen = []
    endpoint = AUDIT
    for size in (50, 50, 20):
        page = get(client, endpoint)
        assert page.status_code == 200
        data = page.json()
        assert len(data["entries"]) == size
        seen.extend(int(row["model_id"].split("/")[1]) for row in data["entries"])
        cursor = data["next_cursor"]
        if len(seen) == 50:
            with path.open("ab") as stream:
                stream.write(b'{"model_id":"fixture/120"}\n')
        endpoint = f"{AUDIT}?before={cursor}"

    assert cursor is None
    assert seen == list(reversed(range(120)))
    assert get(client, f"{AUDIT}?before=invalid").status_code == 400
    assert get(client, AUDIT).json()["entries"][0]["model_id"] == "fixture/120"
    assert client.get(AUDIT).status_code == 401


def test_audit_refuses_a_proof_for_another_body(client):
    response = client.get(AUDIT, headers=_proof(PROOF_SECRET, b"another-body"))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "b14_service_proof_required"


@pytest.fixture
def fake_provider(monkeypatch):
    from app.pilot.model_admin_probe import check_connection

    state = {"requests": [], "status": 200, "error": None}

    async def complete(request):
        state["requests"].append((request.url.path, request.headers.get("authorization"), await request.json()))
        if state["error"]:
            raise state["error"]
        body = {"choices": [{"message": {"content": SYNTHETIC_VALUE}}]}
        if state["status"] != 200:
            body = {"error": {"message": SYNTHETIC_VALUE}}
        return JSONResponse(body, status_code=state["status"])

    provider = Starlette(routes=[Route("/v1/chat/completions", complete, methods=["POST"])])
    monkeypatch.setattr(ops, "check_connection", partial(check_connection, transport=httpx.ASGITransport(app=provider)))
    return state


def _register_fixture_provider(client, monkeypatch, tmp_path, **overrides):
    monkeypatch.setenv("B14_SECRET_DIR", str(tmp_path / "secrets"))
    result = post(client, CREDENTIAL_WRITE, {
        "slot_number": 7, "value": SYNTHETIC_VALUE, "actor_id": "usr_fixture",
    })
    assert result.status_code == 200
    provider = {
        "provider_id": "fixture-provider", "display_name": "시험 프로바이더",
        "base_origin": "https://provider.example/v1", "wire_format": "chat_completions",
        "credential_source": "platform_secret", "credential_binding_name": SLOT_7,
        "enabled": True, **overrides,
    }
    saved = post(client, PROVIDER_APPLY, {"provider": provider, "actor_id": "usr_fixture"})
    assert saved.status_code == 200, saved.text
    return provider


def _draft(**changes):
    return {
        "provider_id": "fixture-provider", "upstream_model": "fixture-model",
        "display_name": "시험 모델", "visible_tiers": ["plus", "admin"],
        "default_candidate": True, "enabled": True, **changes,
    }


def test_compact_registration_applies_to_the_private_overlay_and_served_catalog(
    client, fake_provider, tmp_path, registry, monkeypatch, caplog,
):
    from app.pilot import model_registry_file
    from app.pilot.tier_fallback import effective_tier_primaries

    monkeypatch.setattr(ops, "_install", model_registry_file.install_models)
    monkeypatch.setenv("B14_REGISTRY_PATH", str(tmp_path / "unused.json"))
    monkeypatch.delenv("B14_REGISTRY_OVERLAY_PATH")
    caplog.set_level("DEBUG")
    primaries = effective_tier_primaries()
    original_document = registry.read_bytes()

    provider = _register_fixture_provider(client, monkeypatch, tmp_path)
    assert model_registry_file.overlay_path().name == "b14_models.overrides.json"
    assert model_registry_file.overlay_path().is_file()
    assert registry.read_bytes() == original_document

    payload = {"model": _draft(), "actor_id": "usr_fixture"}
    assert post(client, MODEL_APPLY, payload).json()["error"]["code"] == "model_probe_required"
    probe = post(client, PROBE, payload)
    assert probe.json()["probe"] == {"status": "PASS", "latency_ms": probe.json()["probe"]["latency_ms"]}
    assert len(fake_provider["requests"]) == 1
    path, auth, body = fake_provider["requests"][0]
    assert path == "/v1/chat/completions"
    assert auth == "Bearer " + SYNTHETIC_VALUE and body["model"] == "fixture-model"
    assert len(body["messages"]) == 1 and body.get("stream") is not True

    receipt = {**payload, "probe_id": probe.json()["probe_id"]}
    assert post(client, MODEL_APPLY, {**receipt, "actor_id": "another_admin"}).json()["error"]["code"] == "model_probe_stale"
    saved = post(client, MODEL_APPLY, receipt)
    assert saved.status_code == 200, saved.text
    model_id = saved.json()["model"]["id"]
    assert model_id == "fixture-provider/fixture-model"
    assert saved.json()["model"]["context_window"] == 0
    assert saved.json()["model"]["input_price_usd_per_1m"] is None
    assert post(client, MODEL_APPLY, receipt).status_code == 409

    def snapshot():
        result = get(client, PREFIX + "/admin/models")
        assert result.status_code == 200
        return result.json()

    view = snapshot()
    row = next(row for row in view["registered_routes"] if row["id"] == model_id)
    assert row["visible_tiers"] == ["plus", "admin"]
    assert row["default_candidate"] is True
    assert model_id not in get(client, PREFIX + "/models").text
    assert effective_tier_primaries() == primaries

    edited = post(client, MODEL_APPLY, {"model": _draft(
        id=model_id, display_name="수정한 이름", visible_tiers=["max"], default_candidate=False,
    ), "actor_id": "usr_fixture"})
    assert edited.status_code == 200
    model_registry_file.install_models()
    updated = next(row for row in snapshot()["registered_routes"] if row["id"] == model_id)
    assert updated["visible_tiers"] == ["max"] and updated["default_candidate"] is False

    registered_probe = post(client, PROBE, {"model_id": model_id, "actor_id": "usr_fixture"})
    assert registered_probe.json()["registered"] is True
    assert set(registered_probe.json()["probe"]) == {"status", "latency_ms"}
    assert len(fake_provider["requests"]) == 2

    switched_off = post(client, MODEL_APPLY, {"model_id": model_id, "enabled": False, "actor_id": "usr_fixture"})
    assert switched_off.status_code == 200
    assert post(client, PROBE, {"model_id": model_id}).json()["error"]["code"] == "model_disabled"
    assert post(client, PROBE, {"model": _draft(id=model_id)}).json()["error"]["code"] == "model_disabled"
    normal = post(client, PREFIX + "/v1/chat/completions", {
        "model": model_id, "messages": [{"role": "user", "content": "fixture"}],
    })
    assert normal.status_code == 503
    assert normal.json()["error"]["reason_code"] == "model_disabled"
    assert normal.json()["error"]["upstream_called"] is False
    assert model_id not in {row["id"] for row in snapshot()["catalog"]}
    assert len(fake_provider["requests"]) == 2

    assert post(client, MODEL_APPLY, {"model_id": model_id, "enabled": True}).status_code == 200
    provider["enabled"] = False
    provider["display_name"] = "수정한 프로바이더"
    assert post(client, PROVIDER_APPLY, {"provider": provider, "actor_id": "usr_fixture"}).status_code == 200
    assert read_registry()["providers"]["fixture-provider"]["display_name"] == "수정한 프로바이더"
    assert post(client, PROBE, {"model_id": model_id}).json()["error"]["code"] == "model_disabled"
    assert model_id not in {row["id"] for row in snapshot()["catalog"]}
    assert len(fake_provider["requests"]) == 2

    audit = get(client, AUDIT)
    rows = audit.json()["entries"]
    changed = [row for row in rows if row["action"] == "model_update" and row.get("actor_id") == "usr_fixture"]
    assert {row["enabled"] for row in changed} == {True, False}
    assert next(row for row in rows if row["action"] == "credential_write")["slot"] == SLOT_7
    for surface in (probe.text, registered_probe.text, saved.text, audit.text, caplog.text,
                    ops._overlay_audit_path().read_text(encoding="utf-8"),
                    model_registry_file.overlay_path().read_text(encoding="utf-8")):
        assert SYNTHETIC_VALUE not in surface and SYNTHETIC_VALUE[-4:] not in surface


@pytest.mark.parametrize(("status", "error", "reason"), [
    (401, None, "authentication_failed"),
    (404, None, "model_not_found"),
    (200, httpx.ReadTimeout("synthetic timeout"), "timeout"),
    (200, httpx.ConnectError("synthetic address error"), "address_error"),
])
def test_trial_provides_only_a_classification_and_never_retries(
    client, fake_provider, monkeypatch, tmp_path, caplog, status, error, reason,
):
    _register_fixture_provider(client, monkeypatch, tmp_path)
    fake_provider.update(status=status, error=error)
    response = post(client, PROBE, {"model": _draft(), "actor_id": "usr_fixture"})
    assert response.status_code == 200
    data = response.json()
    assert data == {"ok": True, "probe": {
        "status": "BLOCKED", "reason": reason, "latency_ms": data["probe"]["latency_ms"],
    }, "registered": False}
    assert len(fake_provider["requests"]) == 1
    assert SYNTHETIC_VALUE not in response.text and SYNTHETIC_VALUE not in caplog.text
    assert not any(row["id"] == "fixture-provider/fixture-model" for row in read_registry()["models"])


def test_probe_receipt_cannot_follow_a_provider_change(client, fake_provider, monkeypatch, tmp_path):
    provider = _register_fixture_provider(client, monkeypatch, tmp_path)
    payload = {"model": _draft()}
    probe = post(client, PROBE, payload)
    assert probe.json()["probe"]["status"] == "PASS"
    provider["base_origin"] = "https://provider.example/next"
    assert post(client, PROVIDER_APPLY, {"provider": provider}).status_code == 200
    response = post(client, MODEL_APPLY, {**payload, "probe_id": probe.json()["probe_id"]})
    assert response.status_code == 409 and response.json()["error"]["code"] == "model_probe_stale"


@pytest.mark.parametrize("value", [None, [], ["plus", "plus"], ["unknown"], [1]])
def test_visibility_rejects_invalid_tier_permissions(client, fake_provider, monkeypatch, tmp_path, value):
    _register_fixture_provider(client, monkeypatch, tmp_path)
    response = post(client, PROBE, {"model": _draft(visible_tiers=value)})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "model_visibility_invalid"
    assert not fake_provider["requests"]
