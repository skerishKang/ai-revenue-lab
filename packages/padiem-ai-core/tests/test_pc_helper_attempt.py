"""Compatibility fixtures for the PC helper handshake and #9138 receipts."""
from __future__ import annotations

import pytest

from padiem_ai_core.pc_helper_attempt import (
    classify_helper_capabilities,
    shell_console_release_acknowledged,
    shell_console_release_request,
    shell_process_exited,
    shell_retry_receipt_matches,
)


_FEATURES = ("start", "status", "stop", "output_resume")
_OLD_READY = {
    "task_present": True, "install_dir_present": True, "pipe_open": True,
    "interactive_session": True, "helper_build": "b" * 12,
    "helper_sha256": "b" * 64, "helper_version": "0.3.0",
}


def _reply(**modes):
    return {
        "helper_capabilities": {
            "protocol_version": 1,
            "generation": "fixture-generation-1",
            "modes": {mode: list(features) for mode, features in modes.items()},
        },
    }


@pytest.mark.parametrize(("reply", "system", "user"), [
    pytest.param(_OLD_READY, "legacy", "legacy", id="old-reply"),
    pytest.param(_reply(system=_FEATURES[:-1], user=_FEATURES[:-1]),
                 "legacy", "legacy", id="missing-output-resume"),
    pytest.param(_reply(system=_FEATURES), "supported", "legacy", id="system-only"),
    pytest.param(_reply(user=_FEATURES), "legacy", "supported", id="user-only"),
    pytest.param(_reply(system=_FEATURES, user=_FEATURES), "supported", "supported", id="both-modes"),
    pytest.param(_reply(system=_FEATURES + ("future_feature",), user=("start",)),
                 "supported", "legacy", id="features-per-mode"),
    pytest.param(None, "unverified", "unverified", id="no-verified-reply"),
    pytest.param({"helper_capabilities": None}, "unverified", "unverified", id="null-capabilities"),
    pytest.param(_reply(user=(*_FEATURES, 1)), "unverified", "unverified", id="non-string-feature"),
    pytest.param(_reply(admin=_FEATURES), "unverified", "unverified", id="unknown-mode"),
])
def test_capabilities_are_classified_per_mode(reply, system, user):
    assert classify_helper_capabilities(reply, user_mode=False) == system
    assert classify_helper_capabilities(reply, user_mode=True) == user


@pytest.mark.parametrize("overrides", [
    {"protocol_version": True}, {"protocol_version": 2}, {"generation": None}, {"modes": ["system"]},
])
def test_malformed_or_unknown_capabilities_cannot_select_the_helper(overrides):
    reply = _reply(system=_FEATURES)
    reply["helper_capabilities"].update(overrides)
    assert classify_helper_capabilities(reply, user_mode=False) == "unverified"


@pytest.mark.parametrize("changed_field", [
    None, "request_fingerprint", "account_ref", "workspace_ref", "device_id", "user_mode",
])
def test_retry_reuses_only_the_same_dispatch_receipt(changed_field):
    args = {
        "request_fingerprint": "a" * 64,
        "account_ref": "fixture-account",
        "workspace_ref": "fixture-workspace",
        "device_id": "node//fixture",
        "user_mode": True,
    }
    dispatch_id = "dsp_" + "1" * 32
    stored = {**args, "dispatch_id": dispatch_id, "user_mode": 1, "state": "done"}
    if changed_field is not None:
        stored[changed_field] = 0 if changed_field == "user_mode" else "different"
    assert shell_retry_receipt_matches(stored, **args) == (changed_field is None)
    assert stored["dispatch_id"] == dispatch_id


def test_9138_console_release_and_process_exit_are_distinct():
    dispatch_id = "dsp_" + "2" * 32
    nonce = "3" * 32
    assert shell_console_release_request(dispatch_id=dispatch_id, nonce=nonce) == {
        "dispatch_id": dispatch_id, "nonce": nonce, "console_released": True,
    }
    renewal = {"ok": True, "claimed_until": "2026-11-30T00:00:00Z"}
    release = {**renewal, "console_released": True}
    result = {"termination": "exited", "exit_code": 7, "body": b"child exited\n"}
    assert not shell_console_release_acknowledged(200, renewal)
    assert shell_console_release_acknowledged(200, release)
    assert not shell_console_release_acknowledged(409, release)
    assert not shell_console_release_acknowledged(200, {**renewal, "console_released": 1})
    assert not shell_process_exited(release)
    assert not shell_console_release_acknowledged(200, result)
    assert shell_process_exited(result)
    assert not shell_process_exited({**result, "exit_code": True})
    assert not shell_process_exited({**result, "termination": "timed_out"})
