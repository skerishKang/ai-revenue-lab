"""#10034: the remaining engine sites that swallowed a failure.

1. a12_stream_replay_production_smoke.s4_d1_row_state: a wrangler subprocess
   exception or missing-auth return now records s4_d1_check_unavailable as the
   skip reason and returns False. This is the deliberate behavior change: before
   the skip counted as PASS; now the run ends SKIPPED_UPSTREAM, never PASS. It
   also writes one stderr line with the exception kind and place instead of its
   message.
2. tenant_auth.admission_combined_rpc_enabled: the switch only selects the
   combined admission round trip; a failing env read keeps the default path and
   leaves one warning with the exception kind and place. The switch does not
   widen permission (both paths apply the same snapshot, reservation, and local
   grant gate).
"""
from __future__ import annotations

import importlib.util
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import tenant_auth

APP_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = APP_ROOT / "scripts" / "a12_stream_replay_production_smoke.py"
_spec = importlib.util.spec_from_file_location("a12_smoke_remaining_10034", SCRIPT_PATH)
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(smoke)

MARK = "fixture-message-must-not-leak"


@pytest.fixture(autouse=True)
def _clean_smoke_state():
    smoke._failures.clear()
    smoke._skips.clear()
    yield
    smoke._failures.clear()
    smoke._skips.clear()


def _records(caplog, logger):
    return [record for record in caplog.records if record.name == logger.name]


def _json_lines(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines() if line.startswith("{")]


# --- 1. a12 stream replay production smoke: S4 skip logging -------------------


def test_s4_subprocess_exception_logs_kind_and_place_without_message(
    monkeypatch, capsys
):
    def broken(*args, **kwargs):
        raise RuntimeError(MARK)

    monkeypatch.setattr(smoke.subprocess, "run", broken)
    assert smoke.s4_d1_row_state() is False
    assert smoke._skips == ["s4_d1_check_unavailable"]
    out, err = capsys.readouterr()
    entries = _json_lines(err)
    assert len(entries) == 1
    entry = entries[0]
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert entry["event"] == "a12_stream_replay_production_smoke"
    assert entry["stage"] == "s4_d1_row_state"
    assert entry["exception"] == "RuntimeError"
    assert entry["at"].startswith("test_10034_engine_remaining_swallowed_261219.py:")
    assert entry["at"].endswith(":broken")
    assert MARK not in out and MARK not in err
    assert "[S4] wrangler d1 check skipped" in out


def test_s4_auth_skip_logs_fixed_line(monkeypatch, capsys):
    monkeypatch.setattr(
        smoke.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=1, stderr="Authentication error", stdout=""),
    )
    assert smoke.s4_d1_row_state() is False
    assert smoke._skips == ["s4_d1_check_unavailable"]
    out, err = capsys.readouterr()
    entries = _json_lines(err)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["event"] == "a12_stream_replay_production_smoke"
    assert entry["stage"] == "s4_d1_row_state_auth"
    assert entry["exception"] == "WranglerAuthUnavailable"
    assert entry["at"] == "s4_d1_row_state"
    assert "[S4] D1 row-state check skipped" in out


def test_s4_success_logs_nothing_and_checks_row_state(monkeypatch, capsys):
    payload = [{"results": [{"state": "completed", "n": 1}]}]
    monkeypatch.setattr(
        smoke.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0, stderr="", stdout=json.dumps(payload)),
    )
    assert smoke.s4_d1_row_state() is True
    assert smoke._skips == []
    out, err = capsys.readouterr()
    assert _json_lines(err) == []
    assert "[S4] D1 row-state OK" in out


# --- 2. tenant_auth combined switch read --------------------------------------


def test_combined_switch_read_failure_logs_and_keeps_default(caplog):
    class BrokenSource:
        def get(self, key):
            raise RuntimeError(MARK)

    with caplog.at_level(logging.WARNING, logger=tenant_auth._LOG.name):
        assert tenant_auth.admission_combined_rpc_enabled(BrokenSource()) is True
    records = _records(caplog, tenant_auth._LOG)
    assert len(records) == 1
    message = records[0].getMessage()
    assert MARK not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        "tenant_auth", "admission_combined_rpc_enabled", "RuntimeError")
    assert entry["at"].startswith("test_10034_engine_remaining_swallowed_261219.py:")
    assert entry["at"].endswith(":get")


def test_combined_switch_normal_paths_stay_silent(caplog):
    with caplog.at_level(logging.WARNING, logger=tenant_auth._LOG.name):
        assert tenant_auth.admission_combined_rpc_enabled({}) is True
        assert tenant_auth.admission_combined_rpc_enabled(
            {"PADIEM_ENGINE_ADMISSION_COMBINED_RPC": "true"}) is True
        assert tenant_auth.admission_combined_rpc_enabled(
            {"PADIEM_ENGINE_ADMISSION_COMBINED_RPC": "false"}) is False
        assert tenant_auth.admission_combined_rpc_enabled(
            {"PADIEM_ENGINE_ADMISSION_COMBINED_RPC": "off"}) is False
    assert _records(caplog, tenant_auth._LOG) == []
