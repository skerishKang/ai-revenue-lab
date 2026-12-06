"""#9124 18a — one long shell material is staged, scoped, and never logged.

The reference launcher test already executes the staged bytes. These checks
cover the server side around it: the inline boundary is the existing constant,
a marker only launches for the account/run/PC/mode that staged it, and staging
emits neither the material nor its digest to a log.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import oracle_mesh_shell_input as inputs


def _dispatch(*, owner="owner-1", run="run-1", device="device-1", user_mode=False):
    expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")
    return {
        "dispatch_id": "dsp_" + "c" * 32, "user_id": owner, "run_id": run,
        "device_id": device, "user_mode": user_mode, "expires_at": expires,
        "background": True, "kind": "command",
    }


def test_the_inline_boundary_is_the_existing_byte_constant():
    bound = inputs._INLINE_COMMAND_BYTES
    assert not inputs.requires_reference({"command": "x" * bound})
    assert inputs.requires_reference({"command": "x" * (bound + 1)})
    # Korean counts as UTF-8 bytes, not characters.
    assert not inputs.requires_reference({"command": "가" * (bound // 3)})
    assert inputs.requires_reference({"command": "가" * (bound // 3 + 1)})


def _staged_marker(*, owner="owner-1", run="run-1", device="device-1", user_mode=False):
    scope = inputs._scope(owner, run, device, user_mode)
    return inputs.ShellInput("a" * 32, scope, "b" * 64, "powershell")


@pytest.mark.parametrize("field", ["owner", "run", "device", "user_mode"])
def test_a_marker_from_another_account_run_or_pc_cannot_launch(field):
    marker = _staged_marker()
    changed = {"owner": "owner-2", "run": "run-2", "device": "device-2", "user_mode": True}
    dispatch = _dispatch(**{field: changed[field]})
    with pytest.raises(ValueError):
        asyncio.run(inputs.shell_input_launch(
            SimpleNamespace(), dispatch, "d" * 32, SimpleNamespace(), marker,
        ))


def test_staging_keeps_the_material_out_of_logs_and_the_marker(caplog):
    material = json.dumps(
        {"shell": "bash", "command": "#" + "가" * 50_000, "cwd": None},
        ensure_ascii=False, separators=(",", ":"),
    )
    deposited = {}

    class Queue:
        async def call(self, method, **fields):
            deposited.update(method=method, **fields)
            return True

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        queue_client=Queue(),
        settings=SimpleNamespace(public_base_url="https://chat.example.test"),
    )))
    with caplog.at_level(logging.DEBUG):
        ref = asyncio.run(inputs.stage_shell_input(
            request, material=material, owner="owner-1", run_id="run-1",
            device_id="device-1", user_mode=False,
        ))
    assert ref is not None and deposited["method"] == "deposit_shell_input"
    assert deposited["marker"] == ref.marker()
    assert "가" not in deposited["marker"]
    assert material not in caplog.text and "가가가" not in caplog.text
    assert ref.digest not in caplog.text
