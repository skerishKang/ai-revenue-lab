"""A refused browser step ends "failed" with the PC's exit code 1.

The stored answer of that step is the PC's own reason. The result read and the
job read return it with the stage it stopped at, and the console command that
starts the browser child always answers with a closed reason, even when the
child itself printed nothing.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
from padiem_ai_core.pc_browser_dispatch import BROWSER_COMMAND_PREFIX
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent))
from _support import pc_read_dispatch as fixtures  # noqa: E402
from app import claw_pc_browser_routes as browser  # noqa: E402
from app.claw_pc_browser_command import PC_BROWSER_OPS, pc_browser_command  # noqa: E402
from app.config import Settings  # noqa: E402
from app.mcp_browser_job import read_browser_job  # noqa: E402


class History(fixtures._History):
    async def create_oracle_mesh_dispatch(self, **fields):
        row = await super().create_oracle_mesh_dispatch(**fields)
        self.rows.pop(row["dispatch_id"])
        row["dispatch_id"] = "dsp_" + format(self._seq, "032x")
        self.rows[row["dispatch_id"]] = row
        return dict(row)

    async def store_pc_output(self, **_):
        raise AssertionError("typed browser JSON must not be text-previewed")


@pytest.fixture
def lane(monkeypatch):
    state = fixtures._state(monkeypatch, History())
    state.settings = Settings.from_values(runtime_mode="mock", auth_mode="password",
                                         public_base_url="https://chat.example.com",
                                         session_secret="synthetic-browser-test-session-secret")
    app = Starlette(routes=[Route("/internal/chat/engine-pc-browser",
                                  browser.oracle_mesh_engine_chat_browser_call, methods=["POST"])])
    for key, value in vars(state).items():
        setattr(app.state, key, value)
    with TestClient(app) as client:
        yield client, state


def dispatch():
    return {"subject_id": fixtures.SUBJECT, "run_id": fixtures.RUN, "device_id": fixtures.DEVICE,
            "mode": "dispatch", "op": "browser_open", "arguments": {"url": "https://example.com"},
            "page_url": None, "tool_call_ref": "pc_browser_" + "a" * 64}


def signed(client, payload):
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    stamp = str(int(time.time()))
    prefix = stamp.encode() + b"." + raw
    scope = json.dumps({"version": 1, "requested": "browser", "admitted": "browser", "source": "declared",
                        "ops": list(PC_BROWSER_OPS), "app_id": "padiem-chat"},
                       sort_keys=True, separators=(",", ":"))
    headers = {"Content-Type": "application/json", "X-Claw-Engine-Time": stamp,
               "X-Claw-Engine-Proof": hmac.new(fixtures.SECRET.encode(), prefix, hashlib.sha256).hexdigest(),
               "X-Claw-PC-Scope": scope,
               "X-Claw-PC-Scope-Proof": hmac.new(fixtures.SECRET.encode(), prefix + b"." + scope.encode(),
                                                 hashlib.sha256).hexdigest()}
    return client.post("/internal/chat/engine-pc-browser", content=raw, headers=headers)


def fail(state, dispatched, output: bytes, *, termination="exited", exit_code=1):
    dispatch_id = dispatched.json()["dispatch"]["dispatch_id"]
    state.history_store.originals[dispatch_id] = output
    state.history_store.rows[dispatch_id].update(
        state="failed", termination=termination, exit_code=exit_code,
        result_sha256=hashlib.sha256(output).hexdigest(), result_bytes=len(output))
    return {"subject_id": fixtures.SUBJECT, "run_id": fixtures.RUN,
            "mode": "result", "dispatch_id": dispatch_id}


def refusal(code):
    return json.dumps({"ok": "false", "code": code}).encode()


def test_result_of_a_refused_step_returns_the_pc_answer(lane):
    client, state = lane
    query = fail(state, signed(client, dispatch()), refusal("browser_child_missing"))
    response = signed(client, query)
    assert response.status_code == 200, response.text
    row = response.json()["dispatch"]
    assert row["state"] == "failed" and row["exit_code"] == 1
    assert json.loads(row["output"]) == {"ok": "false", "code": "browser_child_missing"}


def test_failed_step_without_the_child_answer_is_named(lane):
    client, state = lane
    # The answer the PC gave on 2026-12-02: an empty line and exit code 1.
    query = fail(state, signed(client, dispatch()), b"\r\n")
    response = signed(client, query)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "browser_child_no_answer"


def test_unfinished_step_is_still_not_ready(lane):
    client, state = lane
    opened = signed(client, dispatch())
    query = {"subject_id": fixtures.SUBJECT, "run_id": fixtures.RUN, "mode": "result",
             "dispatch_id": opened.json()["dispatch"]["dispatch_id"]}
    assert signed(client, query).status_code == 409


def _read_job(state, row):
    identity = {"user_id": fixtures.OWNER, "token_id": "test-owner-token", "device_id": fixtures.DEVICE}
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    return asyncio.run(asyncio.wait_for(
        read_browser_job(request, identity=identity, dispatch=row, private=row), timeout=10))


def test_job_read_of_a_refused_step_names_reason_and_stage(lane):
    client, state = lane
    opened = signed(client, dispatch())
    row = state.history_store.rows[opened.json()["dispatch"]["dispatch_id"]]
    fail(state, opened, refusal("browser_child_missing"))
    result = _read_job(state, row)
    assert result["status"] == "unavailable"
    assert result["code"] == "browser_child_missing" and result["stage"] == "pc_runtime"
    assert "설치되어 있지 않" in result["answer"]


def test_job_read_of_a_step_the_pc_never_finished(lane):
    client, state = lane
    opened = signed(client, dispatch())
    row = state.history_store.rows[opened.json()["dispatch"]["dispatch_id"]]
    fail(state, opened, b"", termination="skipped_turn_ended", exit_code=None)
    result = _read_job(state, row)
    assert result["code"] == "pc_command_skipped_turn_ended" and result["stage"] == "pc_command"


@pytest.mark.parametrize("code,answer_part", [
    ("browser_job_unavailable", "시작하지 않았습니다"),
    ("browser_child_timeout", "제한 시간"),
    ("browser_child_bundle_invalid", "검증할 수 없습니다"),
    ("browser_child_execution_failed", "응답을 읽지 못했습니다"),
])
def test_helper_runtime_refusal_reaches_result_and_job_reads(lane, code, answer_part):
    client, state = lane
    opened = signed(client, dispatch())
    receipt = {"ok": False, "code": code}
    query = fail(state, opened, json.dumps(receipt).encode())
    response = signed(client, query)
    assert response.status_code == 200, response.text
    assert json.loads(response.json()["dispatch"]["output"]) == receipt

    result = _read_job(state, state.history_store.rows[query["dispatch_id"]])
    assert result["status"] == "unavailable"
    assert result["code"] == code and result["stage"] == "pc_runtime"
    assert answer_part in result["answer"]


def test_signed_browser_dispatch_keeps_the_reviewed_command_prefix(lane):
    client, state = lane
    request = dispatch()
    opened = signed(client, request)
    assert opened.status_code == 200, opened.text
    row = state.history_store.rows[opened.json()["dispatch"]["dispatch_id"]]
    assert row["tool_request_ref"] == "pc_browser:browser_open:" + request["tool_call_ref"]
    assert row["command_text"].startswith(BROWSER_COMMAND_PREFIX)


def test_success_answer_beside_a_failed_exit_is_never_read_as_success(lane):
    client, state = lane
    opened = signed(client, dispatch())
    row = state.history_store.rows[opened.json()["dispatch"]["dispatch_id"]]
    answer = {"ok": "true", "result": {"state": "opened", "url": "https://example.com/", "title": "Example"}}
    fail(state, opened, json.dumps(answer).encode())
    result = _read_job(state, row)
    assert result["status"] == "unavailable" and result["code"] == "browser_result_unavailable"


def test_empty_child_output_is_counted_not_compared_to_null():
    command = pc_browser_command("browser_open", arguments={"url": "https://example.com"})
    assert "\n" not in command and "\r" not in command
    # An empty answer is an empty array, which "-eq $null" never matches.
    assert "$out -eq $null" not in command
    assert "$out.Count -gt 0" in command
    for code in ("browser_runtime_missing", "browser_child_missing", "browser_child_no_answer"):
        assert code in command


def _shell():
    return shutil.which("powershell") if os.name == "nt" else shutil.which("pwsh")


def _fake_python(folder: Path, answer: str | None) -> None:
    """A python that, like a PC without the browser child, prints nothing."""
    if os.name == "nt":
        lines = ["@echo off"]
        if answer is not None:
            lines.append('if "%2"=="-m" ( echo ' + answer + " & exit /b 17 )")
        lines += ['if "%2"=="-m" exit /b 1', 'if "%2"=="-c" exit /b %PADIEM_FAKE_IMPORT_EXIT%', "exit /b 9"]
        (folder / "python.cmd").write_text("\r\n".join(lines) + "\r\n", encoding="ascii")
        return
    lines = ["#!/bin/sh"]
    drain = "while IFS= read -r line; do :; done"
    if answer is not None:
        lines.append('if [ "$2" = "-m" ]; then ' + drain + "; echo '" + answer + "'; exit 17; fi")
    lines += ['if [ "$2" = "-m" ]; then ' + drain + '; exit 1; fi',
              'if [ "$2" = "-c" ]; then exit "$PADIEM_FAKE_IMPORT_EXIT"; fi', "exit 9"]
    target = folder / "python"
    target.write_text("\n".join(lines) + "\n", encoding="ascii")
    target.chmod(0o755)


@pytest.mark.parametrize("python,import_exit,code,exit_code", [
    ("none", 0, "browser_runtime_missing", 1),
    ("silent", 23, "browser_child_missing", 1),
    ("silent", 0, "browser_child_no_answer", 1),
    ("answers", 1, "browser_unavailable", 17),
])
def test_console_command_always_answers_with_a_reason(tmp_path, python, import_exit, code, exit_code):
    shell = _shell()
    if shell is None:
        pytest.skip("PowerShell is not installed on this runner")
    assert shell is not None

    if python != "none":
        _fake_python(tmp_path, '{"ok": "false", "code": "browser_unavailable"}' if python == "answers" else None)
    command = pc_browser_command("browser_open", arguments={"url": "https://example.com"})
    # Isolate the missing-helper branch even on a machine with a real installation.
    install_root = "Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'Padiem'"
    assert command.count(install_root) == 1
    command = command.replace(install_root, "$env:PADIEM_FAKE_BUNDLE_ROOT")
    script = tmp_path / "browser-step.ps1"
    script.write_text("$global:LASTEXITCODE=0;" + command + "\nexit $LASTEXITCODE\n", encoding="utf-8-sig")
    done = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        cwd=tmp_path, capture_output=True, text=True, errors="replace", timeout=120,
        env={**os.environ, "PATH": str(tmp_path), "PADIEM_FAKE_IMPORT_EXIT": str(import_exit),
             "PADIEM_FAKE_BUNDLE_ROOT": str(tmp_path / "absent-bundle")},
    )
    assert not done.stderr, done.stderr
    answer = json.loads(done.stdout.strip())
    assert answer["ok"] == "false" and answer["code"] == code
    assert done.returncode == exit_code, done.stderr
