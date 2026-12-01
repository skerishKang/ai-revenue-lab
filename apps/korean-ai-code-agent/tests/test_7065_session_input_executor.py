"""Session input uses one-shot poll material and the existing tagged helper lane."""
from __future__ import annotations

import base64
import hashlib
import json
import importlib.util
import re
import sys
import threading
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from kagent.local_agent_meshcentral_command_port import MeshCentralCliCommandPort
from kagent.local_agent_oracle_mesh_executor import (
    OracleMeshChannelRefused, OracleMeshDispatch, OracleMeshExecutor, POLL_PATH,
)

SESSION = "1" * 32
NODE = "test-device@mesh"


def _material(op, *, text=None, secret=False, **fields):
    document = {"v": 1, "op": op, **fields}
    if op in {"input", "read", "stop"}:
        document.setdefault("session", SESSION)
    if op == "input":
        document["secret"] = secret
    material = {"shell": "session", "command": base64.b64encode(json.dumps(document).encode()).decode(),
                "cwd": None, "timeout_seconds": 0, "distro": None}
    if op == "status":
        material["session_scope"] = SESSION
    if text is not None:
        marker = {"ref": "c" * 32, "chars": len(text), "bytes": len(text.encode())}
        if not secret:
            marker["sha256_prefix"] = hashlib.sha256(text.encode()).hexdigest()[:8]
        material["session_input"] = marker
    return material


def _dispatch(op="input", *, text=None, secret=False, **fields):
    return OracleMeshDispatch(
        dispatch_id="dsp_" + SESSION, nonce="test-nonce", node_ref=NODE, file_path="command",
        command_id="command-test", run_id="run-test", kind="command", user_mode=True,
        command_text=json.dumps(_material(op, text=text, secret=secret, **fields)), session_input_text=text,
    )


class FakeHelper:
    """An in-memory helper process seam; no OS process or network is opened."""
    def __init__(self):
        self.calls = []
        self.requests = []
        self.output = ""
        self.alive = False
        self.unavailable = False
        self.status_body = None

    def build(self, **request):
        self.requests.append(request)
        return "user-helper-client"

    def run_command(self, **kwargs):
        self.calls.append(kwargs)
        if self.unavailable:
            output = b"user_session_unavailable: helper pipe is not available"
        else:
            request = self.requests[-1]
            operation = json.loads(base64.b64decode(request["command"]))
            op = operation["op"]
            if op == "start":
                self.alive = True
            elif op == "input":
                # Model a program that does not echo sensitive input.
                self.output += "accepted\n"
            elif op == "stop":
                self.alive = False
            offset = operation.get("offset", 0)
            raw = self.output.encode()
            chunk = raw[offset:offset + operation.get("length", 32768)]
            header = {"v": 1, "ok": True, "code": None, "op": op, "session": SESSION,
                      "alive": self.alive, "offset": offset, "next_offset": offset + len(chunk),
                      "end_offset": len(raw), "backend": "pipe"}
            body = json.dumps(header).encode() + b"\n" + chunk
            if op == "status":
                body = self.status_body or _status_body()
            output = json.dumps({"status": "ok", "request_id": request["request_id"], "exit_code": 0,
                                 "stdout_b64": base64.b64encode(body).decode(), "stderr_b64": ""}).encode()
        return SimpleNamespace(termination="exited", exit_code=0, output=output,
                               line_blocked=0, line_cleared=0)


def _executor(helper=None, *, pending_dir=None, enabled=True, transport=None):
    helper = helper or FakeHelper()
    executor = OracleMeshExecutor(
        chat_origin="https://chat.example.test", channel_secret="synthetic-channel-proof",
        read_port=SimpleNamespace(read_bytes=lambda *args, **kwargs: b""), command_port=helper,
        transport=transport or (lambda *_: (200, {"ok": True, "working": True})),
        pending_dir=str(pending_dir) if pending_dir is not None else None, session_enabled=enabled,
    )
    executor.build_user_helper_pipe_client_ps = helper.build
    executor.start_lease_renewal = lambda _: None
    return executor, helper


def _header(outcome):
    return json.loads(outcome.body.split(b"\n", 1)[0])


def _status_body():
    return json.dumps({"v": 1, "ok": True, "code": None, "op": "status", "limit": 4,
                       "features": ["pipe"], "sessions": []}).encode()


def test_start_input_read_stop_flow_uses_the_same_helper_and_offsets():
    executor, helper = _executor()
    start = _dispatch("start", shell="cmd", command="echo-program", wait_ms=10000)
    assert _header(executor.execute(start))["alive"] is True
    assert helper.requests[-1]["request_id"] == "req_" + SESSION
    assert _header(executor.execute(_dispatch(text="hello", wait_ms=0)))["next_offset"] == 9
    outcome = executor.execute(_dispatch("read", offset=3, length=4, wait_ms=10000))
    assert outcome.body.split(b"\n", 1)[1] == b"epte"
    assert _header(executor.execute(_dispatch("stop")))["alive"] is False
    assert _header(executor.execute(_dispatch("status")))["op"] == "status"
    assert all(call["dispatch_id"].startswith("dsp_") and call["deliver_as_file"] for call in helper.calls)


@pytest.mark.parametrize("secret", [False, True])
def test_poll_value_is_inserted_only_into_the_helper_frame(secret):
    text = "synthetic input 한글\nsecond line"
    dispatch = _dispatch(text=text, secret=secret)
    wire = asdict(dispatch)
    executor, helper = _executor(transport=lambda path, _: (200, {"ok": True, "dispatch": wire})
                                 if path == POLL_PATH else (200, {"ok": True}))
    claimed = executor.poll_once()
    outcome = executor.execute(claimed)
    assert _header(outcome)["ok"]
    operation = json.loads(base64.b64decode(helper.requests[0]["command"]))
    assert base64.b64decode(operation["text_b64"]).decode() == text
    assert "session_input" not in helper.requests[0]
    assert "text_b64" not in base64.b64decode(json.loads(claimed.command_text)["command"]).decode()
    assert text not in repr(claimed)
    marker = json.loads(claimed.command_text)["session_input"]
    assert ("sha256_prefix" in marker) is not secret


def test_named_keys_need_no_one_shot_text_value():
    executor, helper = _executor()
    assert _header(executor.execute(_dispatch(key="enter")))["ok"] is True
    operation = json.loads(base64.b64decode(helper.requests[0]["command"]))
    assert operation["key"] == "enter" and "text_b64" not in operation


@pytest.mark.parametrize("inline", ["", "dGV4dA=="])
def test_inline_input_is_rejected_even_when_empty(inline):
    executor, helper = _executor()
    assert _header(executor.execute(_dispatch(text_b64=inline)))["error_code"] == "pc_session_bad_request"
    assert not helper.calls


def test_server_newline_marker_reaches_real_helper_before_the_named_key(monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[3]
    monkeypatch.syspath_prepend(str(root / "apps" / "claw-connect"))
    from claw_connect.user_session_manager import SessionManager
    from kagent.local_agent_session_request import prepare_session_command
    spec = importlib.util.spec_from_file_location(
        "session_server_contract", root / "apps" / "padiem-chat" / "app" / "mcp_gateway_session.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    calls = []

    class Backend:
        name = "pipe"
        def __init__(self, argv, cwd, *, on_exit, **kwargs):
            self.on_exit = on_exit
        def supports_key(self, key):
            return True
        def send_text(self, text, enter):
            calls.append(("text", text, enter))
        def send_key(self, key):
            calls.append(("key", key))
        def poll(self):
            return None
        def terminate(self):
            self.on_exit(0)
        def close(self):
            pass

    manager = SessionManager(argv_builder=lambda *args, **kwargs: ["fake"],
                             backends={"pipe": Backend}, reaper_interval=None)
    try:
        start = manager.handle({"v": 1, "op": "start", "terminal": False, "wait_ms": 0},
                               request_id="req_" + SESSION, cwd=str(tmp_path))
        assert start.header["ok"] is True
        # The server represents a blank submitted line as newline + enter=False.
        operation = {"v": 1, "op": "input", "session": SESSION, "enter": False,
                     "key": "tab", "wait_ms": 0}
        marker = server.input_marker("\n", "c" * 32, secret=False)
        queued = server.build_session_material(operation, marker=marker)
        command = prepare_session_command(json.loads(queued), dispatch_id="dsp_" + "2" * 32,
                                          text="\n", background=False)
        reply = manager.handle_command(command, request_id="req_" + "2" * 32)
        assert reply.header["ok"] is True
        assert calls == [("text", "\n", False), ("key", "tab")]
    finally:
        manager.shutdown()


def test_marker_hash_and_exact_dispatch_number_are_checked():
    executor, helper = _executor()
    dispatch = _dispatch(text="valid")
    material = json.loads(dispatch.command_text)
    material["session_input"]["sha256_prefix"] = "0" * 8
    assert _header(executor.execute(replace(dispatch, command_text=json.dumps(material))))["error_code"] == "pc_session_input_uncertain"
    assert _header(executor.execute(replace(_dispatch("start"), dispatch_id="dsp_abc")))["error_code"] == "pc_session_bad_request"
    assert not helper.calls


def test_helper_frame_limit_counts_utf8_base64_without_double_expanding_korean():
    executor, helper = _executor()
    outcome = executor.execute(_dispatch("start", command="x" * 40000))
    assert _header(outcome)["error_code"] == "pc_session_bad_request"
    assert not helper.calls
    command = "한" * 10000
    assert _header(executor.execute(_dispatch("start", command=command)))["ok"] is True
    encoded = helper.requests[-1]["command"]
    assert len(encoded) <= 50000
    assert json.loads(base64.b64decode(encoded))["command"] == command


@pytest.mark.parametrize("lose_part_reply", [False, True])
def test_large_input_reaches_real_helper_once_after_all_parts(monkeypatch, tmp_path, lose_part_reply):
    root = Path(__file__).resolve().parents[3]
    monkeypatch.syspath_prepend(str(root / "apps" / "claw-connect"))
    from claw_connect.user_session_manager import PipeBackend, SessionManager

    code = "import hashlib, sys; print(hashlib.sha256(sys.stdin.buffer.readline()).hexdigest())"
    manager = SessionManager(
        argv_builder=lambda *_a, **_kw: [sys.executable, "-u", "-c", code],
        backends={"pipe": PipeBackend}, reaper_interval=None,
    )
    helper = FakeHelper()
    frames = []

    def run_command(**kwargs):
        request = helper.requests[-1]
        op = json.loads(base64.b64decode(request["command"]))
        frames.append(op)
        reply = manager.handle_command(request["command"], request_id=request["request_id"])
        if op.get("part") == 1 and lose_part_reply:
            output = b""
        else:
            output = json.dumps({"status": "ok", "request_id": request["request_id"],
                "exit_code": reply.exit_code, "stdout_b64": base64.b64encode(reply.to_body()).decode()}).encode()
        return SimpleNamespace(termination="exited", exit_code=0, output=output)

    helper.run_command = run_command
    executor, _ = _executor(helper)
    build = OracleMeshExecutor.build_user_helper_pipe_client_ps

    def build_pipe_command(**request):
        helper.requests.append(request)
        return build(**request)

    executor.build_user_helper_pipe_client_ps = build_pipe_command
    try:
        started = manager.handle({"v": 1, "op": "start", "terminal": False, "wait_ms": 0},
                                 request_id="req_" + SESSION, cwd=str(tmp_path))
        assert started.ok
        line = "🙂" * 4000 + "tail"
        dispatch = _dispatch(text=line, wait_ms=4000)
        material = json.loads(dispatch.command_text)
        marker = material["session_input"]
        marker["parts"] = [marker.pop("ref")]
        dispatch = replace(dispatch, command_text=json.dumps(material))
        outcome = executor.execute(dispatch)
        assert [frame.get("part") for frame in frames[:2]] == [0, 1]
        assert len({req["request_id"] for req in helper.requests}) == len(frames)
        if lose_part_reply:
            assert len(frames) == 2 and _header(outcome)["error_code"] == "pc_session_input_uncertain"
            return
        assert len(frames) == 3 and frames[2]["part_count"] == 2
        assert _header(outcome)["ok"] is True
        expected = hashlib.sha256((line + "\n").encode()).hexdigest().encode()
        assert outcome.body.partition(b"\n")[2].strip() == expected
    finally:
        manager.shutdown()


def test_secret_input_never_enters_trace_or_failed_submission_recovery(tmp_path, capsys):
    value = "synthetic-sensitive-input-unique"
    executor, helper = _executor(pending_dir=tmp_path, transport=lambda *_: (503, {"ok": False}))
    dispatch = _dispatch(text=value, secret=True)
    outcome = executor.execute(dispatch)
    executor.submit(dispatch, outcome)
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert files
    for path in files:
        stored = path.read_bytes()
        assert value.encode() not in stored
        assert base64.b64encode(value.encode()) not in stored
        assert b"session_input_text" not in stored
    assert value not in str(capsys.readouterr())
    assert json.loads(base64.b64decode(helper.requests[0]["command"]))["secret"] is True


@pytest.mark.parametrize("bad_text", ["a" * 4001, "bad\x00value", "bad\rvalue", 7, {"text": "bad"}])
def test_poll_refuses_invalid_input_without_logging_it(bad_text):
    wire = asdict(_dispatch(text="valid"))
    wire["session_input_text"] = bad_text
    executor, helper = _executor(transport=lambda *_: (200, {"ok": True, "dispatch": wire}))
    with pytest.raises(OracleMeshChannelRefused, match="invalid session input projection"):
        executor.poll_once()
    assert not helper.calls


@pytest.mark.parametrize("mutation", ["missing", "different", "background", "inline", "hash_for_secret"])
def test_uncertain_or_persisted_input_is_never_executed(mutation):
    dispatch = _dispatch(text="private-test-value", secret=True)
    material = json.loads(dispatch.command_text)
    if mutation == "missing":
        dispatch = replace(dispatch, session_input_text=None)
    elif mutation == "different":
        dispatch = replace(dispatch, session_input_text="changed")
    elif mutation == "background":
        dispatch = replace(dispatch, background=True, owner_ref="test-owner")
    elif mutation == "hash_for_secret":
        material["session_input"]["sha256_prefix"] = "f" * 8
    else:
        document = json.loads(base64.b64decode(material["command"]))
        document["text_b64"] = base64.b64encode(b"stored-value").decode()
        material["command"] = base64.b64encode(json.dumps(document).encode()).decode()
    dispatch = replace(dispatch, command_text=json.dumps(material))
    executor, helper = _executor()
    assert executor.execute(dispatch).termination == "not_executed"
    assert not helper.calls


def test_background_input_is_refused_before_any_job_receipt_is_written(tmp_path):
    dispatch = replace(_dispatch(text="sensitive-test-value", secret=True), background=True, owner_ref="owner")
    executor, helper = _executor(pending_dir=tmp_path)
    executor.poll_once = lambda: dispatch
    executor._background_manager = lambda: pytest.fail("input reached durable background storage")
    executor.run_once()
    assert not helper.calls
    assert not list(tmp_path.rglob("*"))


@pytest.mark.parametrize("fields", [{"wait_ms": 10001}, {"wait_ms": -1}, {"wait_ms": True},
                                    {"length": 65537}, {"offset": -1}, {"session": "short"}])
def test_invalid_read_bounds_never_reach_the_helper(fields):
    executor, helper = _executor()
    assert _header(executor.execute(_dispatch("read", **fields)))["error_code"] == "pc_session_bad_request"
    assert not helper.calls


def test_missing_helper_never_falls_back_to_a_system_command():
    executor, helper = _executor()
    helper.unavailable = True
    assert _header(executor.execute(_dispatch("start")))["error_code"] == "user_session_unavailable"
    assert len(helper.calls) == 1 and helper.calls[0]["command"] == "user-helper-client"


def test_lost_input_response_is_uncertain_and_is_never_retried():
    executor, helper = _executor()
    def no_reply(**kwargs):
        helper.calls.append(kwargs)
        raise OSError("synthetic port failure")
    helper.run_command = no_reply
    outcome = executor.execute(_dispatch(text="one-shot"))
    assert _header(outcome)["error_code"] == "pc_session_input_uncertain"
    assert len(helper.calls) == 1


def test_status_is_scoped_before_submission_and_recovery_storage(tmp_path):
    foreign = "f" * 32
    submitted = []
    def transport(path, payload):
        submitted.append(payload)
        return 503, {"ok": False}
    executor, helper = _executor(pending_dir=tmp_path, transport=transport)
    own = {"session": SESSION, "alive": True, "ended": None, "exit_code": None,
           "backend": "pipe", "end_offset": 0, "idle_ms": 0, "unknown": foreign}
    other = {**own, "session": foreign}
    header = json.loads(_status_body())
    header.update(sessions=[own, other], unknown=foreign, features=["pipe", foreign, {"private": foreign}])
    helper.status_body = json.dumps(header).encode() + b"\n" + foreign.encode()
    dispatch = _dispatch("status")
    outcome = executor.execute(dispatch)
    assert _header(outcome)["sessions"] == [{key: value for key, value in own.items() if key != "unknown"}]
    assert foreign.encode() not in outcome.body
    assert "session_scope" not in helper.requests[0]
    assert json.loads(base64.b64decode(helper.requests[0]["command"])) == {"v": 1, "op": "status"}
    executor.submit(dispatch, outcome)
    assert foreign not in json.dumps(submitted)
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert foreign.encode() not in path.read_bytes()


@pytest.mark.parametrize("scope", [None, "invalid", True])
def test_status_without_a_valid_authenticated_scope_does_not_reach_helper(scope):
    executor, helper = _executor()
    dispatch = _dispatch("status")
    material = json.loads(dispatch.command_text)
    material["session_scope"] = scope
    assert _header(executor.execute(replace(dispatch, command_text=json.dumps(material))))["error_code"] == "pc_session_bad_request"
    assert not helper.calls


def test_off_switch_and_system_mode_do_not_execute_a_session(monkeypatch):
    monkeypatch.delenv("PADIEM_MCP_PC_SESSION_ENABLED", raising=False)
    executor, helper = _executor(enabled=None)
    assert _header(executor.execute(_dispatch("start")))["error_code"] == "pc_session_unsupported"
    assert _header(executor.execute(replace(_dispatch("start"), user_mode=False)))["error_code"] == "pc_session_user_mode_only"
    assert not helper.calls


def test_session_start_waits_for_the_same_pc_console_lock():
    executor, helper = _executor()
    dispatch = replace(_dispatch("start"), background=True, owner_ref="owner")
    lock = executor._node_execution_lock(dispatch)
    lock.acquire()
    finished = threading.Event()
    result = []
    def run():
        result.append(executor._run_background_dispatch(asdict(dispatch), cancel_probe=lambda: False))
        finished.set()
    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert not finished.wait(0.1)
        assert not helper.calls
    finally:
        lock.release()
        thread.join(3)
    assert finished.is_set() and result[0]["termination"] == "exited"


def test_session_and_ordinary_commands_select_their_own_envelopes_on_one_pc():
    own_reply = json.dumps({"status": "ok", "exit_code": 0, "request_id": "req_" + SESSION,
                            "stdout_b64": base64.b64encode(_status_body()).decode()})
    foreign_tag = "dsp_" + "f" * 32 + ":" + "e" * 32
    def frame(tag, body, code):
        return ("PADIEM_B64=" + tag + ":" + base64.b64encode(body).decode()
                + "\n__PADIEM_EXIT__" + str(code) + "\n").encode()
    calls = []
    def runner(argv, **kwargs):
        tag = re.search(r"dsp_[0-9a-f]{32}:[0-9a-f]{32}", " ".join(argv)).group()
        body = own_reply.encode() if not calls else b"ordinary-result"
        calls.append(tag)
        stdout = frame(foreign_tag, b"foreign-result", 9) + frame(tag, body, 0) + frame(foreign_tag, b"foreign-after", 8)
        return SimpleNamespace(returncode=0, stdout=stdout, stderr=b"")
    port = MeshCentralCliCommandPort(
        command_runner=runner, meshctrl_js="test-meshctrl.js", login_user="test-user",
        password_provider=lambda: "synthetic-password", url="wss://127.0.0.1:4443",
    )
    executor, _ = _executor()
    executor._command_port = port
    assert _header(executor.execute(_dispatch("status")))["ok"] is True
    ordinary = replace(_dispatch("status"), dispatch_id="dsp_" + "2" * 32,
                       user_mode=False, command_text="echo ordinary")
    outcome = executor.execute(ordinary)
    assert outcome.exit_code == 0 and outcome.body == b"ordinary-result"
    assert calls[0] != calls[1]


# #8953: the PC agent validates and forwards closed prompt metadata.
@pytest.mark.parametrize("op", ["read", "input"])
def test_prompt_wait_state_passes_through_pc_agent_without_raw_prompt(op):
    from kagent.local_agent_user_helper_outcome import parse_session_helper_outcome

    operation = _material(op, **({"text": "one"} if op == "input" else {}))
    request_id = "req_" + SESSION
    header = {
        "v": 1, "ok": True, "code": None, "op": op, "session": SESSION,
        "alive": True, "backend": "conpty", "input_state": "waiting_likely",
        "waiting_hint": "input", "prompt_kind": "secret", "idle_ms": 350,
        "ends_with_newline": False, "offset": 0, "next_offset": 0, "end_offset": 0,
    }
    def frame(body):
        return json.dumps({"status": "ok", "request_id": request_id, "exit_code": 0,
            "stdout_b64": base64.b64encode(body).decode(), "stderr_b64": ""}).encode()

    outcome = parse_session_helper_outcome(
        frame(json.dumps(header).encode() + b"\nPassword: "),
        operation, None, request_id,
    )
    public = _header(outcome)
    assert public["input_state"] == "waiting_likely"
    assert public["waiting_hint"] == "input"
    assert public["prompt_kind"] == "secret"
    assert "Password:" in outcome.body.decode()

    for bad in ("yes", "certain", "active", False, 1, ""):
        malformed = frame(json.dumps({**header, "input_state": bad}).encode() + b"\n")
        rejected = _header(parse_session_helper_outcome(
            malformed, operation, None, request_id))
        assert rejected.get("error_code"), rejected


def test_scoped_status_keeps_only_owned_prompt_state():
    from kagent.local_agent_user_helper_outcome import scoped_status_outcome
    from kagent.local_agent_oracle_mesh_executor import OracleMeshExecutionOutcome

    own = {"session": SESSION, "alive": True, "ended": None, "exit_code": None,
           "backend": "pipe", "end_offset": 3, "idle_ms": 320,
           "input_state": "waiting_likely"}
    other = {**own, "session": "f" * 32, "input_state": "unknown"}
    header = {"v": 1, "ok": True, "code": None, "op": "status", "limit": 4,
              "features": ["pipe"], "sessions": [own, other]}
    outcome = OracleMeshExecutionOutcome(termination="exited", exit_code=0,
        body=json.dumps(header).encode() + b"\n")
    scoped = scoped_status_outcome(outcome, SESSION)
    reply = _header(scoped)
    assert reply["sessions"] == [own]
    assert ("f" * 32).encode() not in scoped.body
