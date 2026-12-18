"""#10034 — a swallowed exception in B14 leaves its kind and place, never its text.

Three things are pinned here:

* the helper logs exactly four fields (event, stage, exception, at), the place is
  ``file:line:function``, and an ``expected`` kind stays silent;
* each of the ten chosen sites logs one line on failure and returns the same value it
  returned before, and logs nothing on the normal path;
* the Cloudflare reserved-name check no longer drops out on an unreadable manifest:
  ``validate_name`` refuses the name instead of passing it.
"""
from __future__ import annotations

import json
import logging

import pytest

from app.pilot import call_ledger_store, com2_provider_settings, com2_secret_store
from app.pilot import credential_slots_admin, generic_task, model_admin_probe
from app.pilot.swallowed_failure_log import failure_at, log_swallowed_failure


def _records(caplog) -> list[dict]:
    out = []
    for record in caplog.records:
        text = record.getMessage()
        if text.startswith("{"):
            try:
                out.append(json.loads(text))
            except ValueError:
                continue
    return out


class _Boom(Exception):
    pass


# ---- the helper -----------------------------------------------------------------


def test_the_helper_logs_kind_and_place_and_never_the_message(caplog) -> None:
    logger = logging.getLogger("test.10034.helper")
    secret_text = "sk-live-0123456789abcdef"
    with caplog.at_level(logging.WARNING, logger=logger.name):
        try:
            raise _Boom(secret_text)
        except _Boom as exc:
            log_swallowed_failure(logger, event="unit", stage="helper", exc=exc)
    rows = _records(caplog)
    assert len(rows) == 1
    row = rows[0]
    assert set(row) == {"event", "stage", "exception", "at"}
    assert row["event"] == "unit" and row["stage"] == "helper"
    assert row["exception"] == "_Boom"
    assert secret_text not in json.dumps(row)
    assert row["at"].startswith("test_10034_b14_swallowed_failure_log.py:")
    assert row["at"].endswith(":test_the_helper_logs_kind_and_place_and_never_the_message")


def test_the_place_is_file_line_function_of_the_raise() -> None:
    try:
        raise _Boom("x")
    except _Boom as exc:
        at = failure_at(exc)
    assert at.startswith("test_10034_b14_swallowed_failure_log.py:")
    assert at.endswith(":test_the_place_is_file_line_function_of_the_raise")


def test_an_expected_kind_stays_silent(caplog) -> None:
    logger = logging.getLogger("test.10034.expected")
    with caplog.at_level(logging.WARNING, logger=logger.name):
        try:
            raise ValueError("shape")
        except ValueError as exc:
            log_swallowed_failure(
                logger, event="unit", stage="expected", exc=exc,
                expected=(ValueError,))
    assert _records(caplog) == []


# ---- the ten sites --------------------------------------------------------------


def _registry_raises(monkeypatch, module_name: str) -> None:
    """Make the registry reader raise for one call."""
    import app.pilot.model_registry_file as registry_file

    def boom(*_args, **_kwargs):
        raise _Boom("registry down")

    monkeypatch.setattr(registry_file, "read_registry", boom)


def test_declared_names_logs_and_returns_empty(monkeypatch, caplog) -> None:
    _registry_raises(monkeypatch, "model_registry_file")
    with caplog.at_level(logging.WARNING):
        assert com2_secret_store._declared_names() == {}
    rows = _records(caplog)
    assert len(rows) == 1
    assert rows[0]["event"] == "com2_secret_store"
    assert rows[0]["stage"] == "declared_names"
    assert rows[0]["exception"] == "_Boom"


def test_declared_names_is_silent_on_the_normal_path(monkeypatch, caplog) -> None:
    import app.pilot.model_registry_file as registry_file

    monkeypatch.setattr(registry_file, "read_registry", lambda: {"providers": {}, "models": []})
    with caplog.at_level(logging.WARNING):
        assert com2_secret_store._declared_names() == {}
    assert _records(caplog) == []


def test_model_rows_logs_and_returns_empty(monkeypatch, caplog) -> None:
    _registry_raises(monkeypatch, "model_registry_file")
    with caplog.at_level(logging.WARNING):
        assert com2_secret_store._model_rows() == []
    rows = _records(caplog)
    assert len(rows) == 1 and rows[0]["stage"] == "model_rows"


def test_model_rows_is_silent_on_the_normal_path(monkeypatch, caplog) -> None:
    import app.pilot.model_registry_file as registry_file

    monkeypatch.setattr(registry_file, "read_registry", lambda: {"providers": {}, "models": []})
    with caplog.at_level(logging.WARNING):
        assert com2_secret_store._model_rows() == []
    assert _records(caplog) == []


def test_cloudflare_declared_names_logs_and_says_unknown(monkeypatch, caplog) -> None:
    manifest = com2_secret_store.Path(com2_secret_store.__file__).resolve().parents[2] / "wrangler.toml"
    assert manifest.is_file(), "the fixture expects the checked-in manifest"
    import tomllib

    def boom(_handle):
        raise _Boom("bad toml")

    monkeypatch.setattr(tomllib, "load", boom)
    with caplog.at_level(logging.WARNING):
        assert com2_secret_store._cloudflare_declared_names() is None
    rows = _records(caplog)
    assert len(rows) == 1 and rows[0]["stage"] == "cloudflare_declared_names"


def test_validate_name_refuses_when_the_reserved_set_is_unreadable(monkeypatch, caplog) -> None:
    monkeypatch.setattr(com2_secret_store, "_cloudflare_declared_names", lambda: None)
    with caplog.at_level(logging.WARNING):
        code = com2_secret_store.validate_name("SOME_NEW_NAME", for_new_provider=True)
    assert code == com2_secret_store.CLOUDFLARE_UNREADABLE
    assert code != com2_secret_store.OK


def test_validate_name_still_passes_a_free_name_when_the_set_is_readable(monkeypatch) -> None:
    monkeypatch.setattr(com2_secret_store, "_cloudflare_declared_names", lambda: frozenset({"TAKEN"}))
    assert com2_secret_store.validate_name("SOME_NEW_NAME", for_new_provider=True) == com2_secret_store.OK
    assert com2_secret_store.validate_name("TAKEN", for_new_provider=True) == com2_secret_store.CLOUDFLARE_RESERVED


def test_registry_bindings_logs_and_returns_empty(monkeypatch, caplog) -> None:
    _registry_raises(monkeypatch, "model_registry_file")
    with caplog.at_level(logging.WARNING):
        assert credential_slots_admin._registry_bindings() == set()
    rows = _records(caplog)
    assert len(rows) == 1 and rows[0]["stage"] == "registry_bindings"


def test_providers_by_slot_logs_and_returns_unavailable(monkeypatch, caplog) -> None:
    _registry_raises(monkeypatch, "model_registry_file")
    with caplog.at_level(logging.WARNING):
        mapping, state = credential_slots_admin._providers_by_slot()
    assert state == "unavailable"
    assert isinstance(mapping, dict)
    # governed_slot_bindings() also reads the registry, so both stages log.
    stages = [row["stage"] for row in _records(caplog)]
    assert "providers_by_slot" in stages
    assert all(row["exception"] == "_Boom" for row in _records(caplog))


def test_provider_settings_prepare_logs_and_refuses(monkeypatch, caplog) -> None:
    import app.pilot.model_registry_file as registry_file

    monkeypatch.setattr(registry_file, "read_registry", lambda: {"providers": {}, "models": []})
    monkeypatch.setattr(registry_file, "validate_registry", lambda _data: (_ for _ in ()).throw(_Boom("bad")))
    with caplog.at_level(logging.WARNING):
        candidate, code = com2_provider_settings.prepare(
            provider_id="new-provider", base_origin="https://example.invalid",
            allowed_hosts=["example.invalid"], credential_binding_name="SOME_NEW_NAME",
            provider_name="New", models=[{
                "upstream_model": "m1", "display_name": "M1", "capabilities": ["chat"],
                "context_window": 4096, "input_price_usd_per_1m": 0,
                "output_price_usd_per_1m": 0, "source": "https://example.invalid/docs",
                "source_checked_at": "2026-12-18",
            }],
        )
    assert candidate is None
    assert code == com2_provider_settings.REGISTRY_INVALID
    rows = _records(caplog)
    assert len(rows) == 1 and rows[0]["stage"] == "prepare"


class _ExplodingBinding:
    """A D1 handle whose every statement raises: the storage-fault path."""

    def prepare(self, _sql):
        raise _Boom("d1 down")


def _call_record():
    from app.pilot.call_ledger import CallRecord, new_log_id, utc_now_iso

    return CallRecord(
        log_id=new_log_id(), request_id="b14req_fixture01",
        endpoint="/api/pilot/chat/completions", started_at=utc_now_iso(),
    )


@pytest.mark.asyncio
async def test_call_ledger_record_logs_and_returns_storage_unavailable(caplog) -> None:
    store = call_ledger_store.CallLedgerStore(_ExplodingBinding())
    with caplog.at_level(logging.WARNING):
        result = await store.record(_call_record())
    assert result == "storage_unavailable"
    rows = _records(caplog)
    assert len(rows) == 1 and rows[0]["stage"] == "record"


@pytest.mark.asyncio
async def test_record_call_logs_and_returns_storage_unavailable(monkeypatch, caplog) -> None:
    monkeypatch.setattr(
        call_ledger_store, "ledger_binding", lambda _env=None: _ExplodingBinding())

    class _BrokenStore:
        def __init__(self, _binding):
            raise _Boom("store init")

    monkeypatch.setattr(call_ledger_store, "CallLedgerStore", _BrokenStore)
    with caplog.at_level(logging.WARNING):
        result = await call_ledger_store.record_call(_call_record())
    assert result == "storage_unavailable"
    rows = _records(caplog)
    assert len(rows) == 1 and rows[0]["stage"] == "record_call"


@pytest.mark.asyncio
async def test_check_connection_logs_and_keeps_address_error(monkeypatch, caplog) -> None:
    import httpx

    def boom(*_args, **_kwargs):
        raise _Boom("transport")

    monkeypatch.setattr(model_admin_probe, "send_provider_request", boom)
    with caplog.at_level(logging.WARNING):
        outcome = await model_admin_probe.check_connection(
            "https://example.invalid", {}, None, max_tokens=8,
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={})),
        )
    assert outcome["status"] == "BLOCKED"
    assert outcome["reason"] == "address_error"
    rows = _records(caplog)
    assert len(rows) == 1 and rows[0]["stage"] == "check_connection"


def test_arguments_match_schema_logs_and_returns_false(caplog) -> None:
    with caplog.at_level(logging.WARNING):
        assert generic_task._arguments_match_schema({"type": "object"}, "not-an-object") is False
    rows = _records(caplog)
    assert len(rows) == 1
    assert rows[0]["event"] == "generic_task"
    assert rows[0]["stage"] == "arguments_match_schema"


def test_arguments_match_schema_is_silent_on_the_normal_path(caplog) -> None:
    with caplog.at_level(logging.WARNING):
        assert generic_task._arguments_match_schema({"type": "string"}, "ok") is True
    assert _records(caplog) == []
