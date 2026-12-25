"""#4139 terminal lane — command dispatch, projection and its refusals.

No live Broker, Identity or MeshCentral: the deployment ownership map, the
canonical account scope and the history state machine are injected, so these
tests exercise the real route wiring and the real result projection.
"""
from __future__ import annotations

from app import oracle_mesh_dispatch as mesh_dispatch
from _support.pc_owner_crosscheck import active_owner_pairing, verified_4139_owner

import asyncio
import base64
import hashlib
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app import oracle_mesh_read_return_routes as routes
from app import oracle_mesh_result_routes as mesh_result_routes
from app.history import HistoryError, HistoryForbidden, MAX_MESH_ROW_BYTES

NOW = datetime(2026, 10, 17, 9, 0, tzinfo=timezone.utc)
NODE = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
FILE_PATH = "C:\\Users\\limone\\AppData\\Local\\Padiem\\MeshCentralTrial\\meshcentral-padiem-trial.txt"
SECRET = "deployment-channel-secret-value-261017"
CONVERSATION = "chat_" + "b" * 32
OWNER = "product-user-1"
ACCOUNT = "account-oracle-1"
WORKSPACE = "connector-ws-1"
TENANT_WS = "tenant-ws-1"
DEVICE = "device-oracle-1"
RUN = "run-command-1"
COMMAND = "cmd /c echo fixture-line"
STDOUT = "Padiem-Command-Center\r\n"


def _mapping(command_exec: bool = True) -> list[dict]:
    row = {
        "account_ref": ACCOUNT, "device_id": DEVICE, "node_ref": NODE,
        "root_ref": "meshcentral_private_trial",
        "path_relative": "meshcentral-padiem-trial.txt",
        "file_path": FILE_PATH,
    }
    if command_exec:
        row["command_exec"] = True
    return [row]


class Request:
    def __init__(self, data, state, *, secret=None):
        self.app = SimpleNamespace(state=state)
        raw = json.dumps(data).encode("utf-8")
        self.headers = {"content-type": "application/json", "content-length": str(len(raw))}
        if secret is not None:
            self.headers[routes.ORACLE_MESH_CHANNEL_HEADER] = secret
        self._data = raw

    async def body(self):
        return self._data


def call(handler, request):
    response = asyncio.run(handler(request))
    return response.status_code, json.loads(response.body), response.headers


async def _verified(request):
    del request
    return SimpleNamespace(session_id="session.canonical.owner.1"), None


async def _workspace(request, uid):
    del request, uid
    return TENANT_WS


def setup_auth(monkeypatch):
    monkeypatch.setattr(routes, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(mesh_result_routes, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(mesh_dispatch, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(routes, "_verified_owner_request", _verified)
    monkeypatch.setattr(mesh_dispatch, "_verified_owner_request", _verified)
    monkeypatch.setattr(routes, "_resolve_memory_workspace", _workspace)
    monkeypatch.setattr(mesh_dispatch, "_resolve_memory_workspace", _workspace)


class Identity:
    async def resolve_connector_owner_scope(self, *, session_id):
        del session_id
        return {"account_ref": ACCOUNT, "workspace_ref": WORKSPACE}


class History:
    def __init__(self):
        self.rows: dict[str, dict] = {}
        self.appended: list[dict] = []
        self.finished: list[tuple[str, str]] = []
        self.originals: dict[str, bytes] = {}
        self.streams: list[dict] = []
        self.stream_store_error = None
        self.fail_store = False
        self._seq = 0

    async def get_claw_run(self, user_id, run_id):
        if user_id != OWNER or run_id != RUN:
            return None
        return {"run_id": RUN, "conversation_id": CONVERSATION,
                "workspace_id": TENANT_WS, "status": "waiting"}

    async def get_local_task_correlation(self, user_id, run_id):
        del user_id, run_id
        return None

    async def create_oracle_mesh_dispatch(self, **fields):
        # The real store refuses a row over D1's documented row ceiling before
        # it writes; the double has to raise the same error or the route's named
        # 413 mapping is never exercised.
        row_bytes = sum(
            len(value.encode("utf-8"))
            for value in fields.values() if isinstance(value, str)
        )
        if row_bytes > MAX_MESH_ROW_BYTES:
            raise HistoryError("oracle mesh dispatch row exceeds the storage row bound")
        self._seq += 1
        dispatch_id = "dsp-%d" % self._seq
        row = {**fields, "dispatch_id": dispatch_id, "state": "pending",
               "nonce_sha256": None, "result_sha256": None, "result_bytes": None,
               "created_at": NOW.isoformat()}
        self.rows[dispatch_id] = row
        return dict(row)

    async def oldest_pending_oracle_mesh_dispatch(self):
        for row in self.rows.values():
            if row["state"] == "pending" and row["nonce_sha256"] is None:
                return dict(row)
        return None

    async def claim_oracle_mesh_dispatch(self, *, dispatch_id, nonce_sha256):
        row = self.rows.get(dispatch_id)
        if row is None or row["state"] != "pending" or row["nonce_sha256"] is not None:
            return False
        row["nonce_sha256"] = nonce_sha256
        return True

    async def consume_oracle_mesh_dispatch(self, *, dispatch_id, nonce, node_ref=None):
        row = self.rows.get(dispatch_id)
        if row is None or not row.get("nonce_sha256"):
            return None
        if node_ref is not None and row.get("node_ref") != node_ref:
            return None
        if hashlib.sha256(nonce.encode("utf-8")).hexdigest() != row["nonce_sha256"]:
            return None
        if row["state"] == "store_failed":
            row["state"] = "received"
            return {**dict(row), "claim": "retry"}
        if row["state"] != "pending":
            return None
        row["state"] = "received"
        return {**dict(row), "claim": "first"}

    async def mark_oracle_mesh_store_failed(self, *, dispatch_id):
        row = self.rows.get(dispatch_id)
        if row is None or row["state"] != "received":
            return False
        row["state"] = "store_failed"
        return True

    async def record_oracle_mesh_first_result(self, *, dispatch_id, content_sha256, content_bytes):
        if not isinstance(content_sha256, str) or not content_sha256:
            raise HistoryError("content_sha256 is required")
        row = self.rows.get(dispatch_id)
        if row is None:
            return False
        if row.get("result_sha256") is None:
            row["result_sha256"] = content_sha256
            row["result_bytes"] = content_bytes
            return True
        return row["result_sha256"] == content_sha256

    async def finish_oracle_mesh_dispatch(self, *, dispatch_id, outcome):
        self.finished.append((dispatch_id, outcome))
        row = self.rows.get(dispatch_id)
        if row is not None:
            row["state"] = outcome
        return True

    async def store_oracle_mesh_original(self, *, user_id, dispatch_id,
                                         conversation_id, message_id,
                                         raw, expected_sha256, expected_bytes):
        if self.fail_store:
            raise HistoryError("private store unavailable")
        row = self.rows.get(dispatch_id)
        if row is None or row.get("user_id") != user_id:
            raise HistoryForbidden("mesh dispatch is not owned by current user")
        if (row.get("result_sha256") != expected_sha256
                or row.get("result_bytes") != expected_bytes):
            raise HistoryError("mesh original does not match the pinned result")
        data = raw.encode("utf-8")
        if (len(data) != expected_bytes
                or hashlib.sha256(data).hexdigest() != expected_sha256):
            raise HistoryError("mesh original bytes do not match the pinned result")
        self.originals[dispatch_id] = data
        return "claw-model-context/v1/%s/%s.utf8" % (conversation_id, message_id)

    async def store_oracle_mesh_stream_bytes(self, **fields):
        if self.stream_store_error is not None:
            raise self.stream_store_error
        self.streams.append(fields)
        return "claw-model-context/v1/stream"

    async def read_oracle_mesh_original(self, *, user_id, dispatch_id,
                                        conversation_id, message_id):
        del conversation_id, message_id
        row = self.rows.get(dispatch_id)
        if row is None or row.get("user_id") != user_id:
            return None
        data = self.originals.get(dispatch_id)
        if data is None:
            if row.get("result_sha256"):
                raise HistoryError("mesh original missing from store")
            return None
        return data, row["result_sha256"]

    async def get_oracle_mesh_dispatch_for_owner(self, *, user_id, dispatch_id):
        row = self.rows.get(dispatch_id)
        if row is None or row.get("user_id") != user_id:
            return None
        return dict(row)

    async def append_local_task_result(self, **fields):
        if any(m["message_id"] == fields["message_id"] for m in self.appended):
            return False
        self.appended.append(fields)
        return True


def _state_with(mapping, *, pairing=None, public_base=None):
    source = routes.build_oracle_mesh_return_source(
        mapping, SECRET, routes.EXECUTION_MODE_MESH)
    assert source is not None
    ns = SimpleNamespace(
        oracle_mesh_return_source=source,
        control_plane_identity_authority=Identity(),
        history_store=History(),
        connector_txt_read_source=None,
        pc_device_pairing_store=pairing if pairing is not None else active_owner_pairing(OWNER, DEVICE),
    )
    # #7215: the poll reads the canonical public address from settings to build the
    # user-mode client's cancel-poll URL. Only attached when a test asks for it, so
    # every existing poll keeps its exact older response (no cancel fields).
    if public_base is not None:
        ns.settings = SimpleNamespace(public_base_url=public_base)
    return ns


def _state(command_exec: bool = True):
    return _state_with(_mapping(command_exec))


class Links:
    def __init__(self, links):
        self.links = links

    async def links_for_owner(self, *, user_id):
        return list(self.links) if user_id == OWNER else []
    list_helper_update_preferences = links_for_owner


def _owner_keyed_map(*, command_exec=True, device_id=None):
    """The deployment map keyed on the verified product user id (the token owner).

    The connector scope answers a different account-ref axis, so this map can
    only be found through the same owner fallback the grant lane uses.
    """
    row = {
        "account_ref": OWNER,
        "node_ref": "padiem-command-target",
        "root_ref": "meshcentral_private_trial",
        "path_relative": "meshcentral-padiem-trial.txt",
        "file_path": FILE_PATH,
    }
    if device_id is not None:
        row["device_id"] = device_id
    if command_exec:
        row["command_exec"] = True
    return [row]


def _dispatch_to(state, device):
    wire = {"run_id": RUN, "device_id": device, "confirmed": True}
    response = asyncio.run(routes.dispatch_oracle_mesh_command_intent(
        Request(wire, state), command=COMMAND, wire=wire,
    ))
    return response.status_code, json.loads(response.body), response.headers


def _dispatch(state, command: str = COMMAND):
    response = asyncio.run(routes.dispatch_oracle_mesh_command_intent(
        Request({"run_id": RUN, "device_id": None, "confirmed": True}, state),
        command=command,
        wire={"run_id": RUN, "device_id": None, "confirmed": True},
    ))
    return response.status_code, json.loads(response.body), response.headers


def _submit(state, dispatch_row, *, termination, exit_code, body: bytes):
    nonce = "n" * 32
    state.history_store.rows[dispatch_row["dispatch_id"]]["nonce_sha256"] = (
        hashlib.sha256(nonce.encode("utf-8")).hexdigest()
    )
    payload = {
        "dispatch_id": dispatch_row["dispatch_id"],
        "nonce": nonce,
        "termination": termination,
        "exit_code": exit_code,
        "content_utf8": body.decode("utf-8"),
        "content_sha256": hashlib.sha256(body).hexdigest(),
        "content_bytes": len(body),
    }
    return call(routes.oracle_mesh_read_result, Request(payload, state, secret=SECRET))


def test_command_dispatch_requires_the_separate_deployment_grant(monkeypatch):
    setup_auth(monkeypatch)
    denied = _state(command_exec=False)
    status, body, _ = _dispatch(denied)
    assert status == 403
    assert body["error"]["code"] == "oracle_mesh_command_unverified"
    assert denied.history_store.rows == {}

    allowed = _state(command_exec=True)
    status, body, _ = _dispatch(allowed)
    assert status == 200, body
    row = allowed.history_store.rows[body["dispatch"]["dispatch_id"]]
    assert row["kind"] == "command"
    assert row["command_text"] == COMMAND
    # The file columns carry the documented sentinel, never a real path.
    assert row["root_ref"] == routes._COMMAND_ROOT_REF
    assert row["path_relative"] == routes._COMMAND_PATH_RELATIVE
    assert row["file_path"] == routes._COMMAND_FILE_SENTINEL


def test_poll_hands_the_command_to_the_executor(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    _dispatch(state)
    status, body, _ = call(
        routes.oracle_mesh_read_poll, Request({}, state, secret=SECRET))
    assert status == 200, body
    dispatch = body["dispatch"]
    assert dispatch["kind"] == "command"
    assert dispatch["command_text"] == COMMAND


# ------------------------------------ #7215: the user-mode client's self-cancel wiring
PUBLIC_BASE = "https://chat.padiem.net"


def _dispatch_user_mode(state, command: str = COMMAND):
    response = asyncio.run(routes.dispatch_oracle_mesh_command_intent(
        Request({"run_id": RUN, "device_id": None, "confirmed": True}, state),
        command=command,
        wire={"run_id": RUN, "device_id": None, "confirmed": True},
        user_mode=True,
    ))
    return response.status_code, json.loads(response.body), response.headers


def test_user_mode_poll_projects_the_cancel_poll_url_and_a_per_dispatch_token(monkeypatch):
    """A user-mode command is handed the public URL and its own token to poll the stop.

    #7215: the PC's console lane echoes input instead of running it, so the executor's
    ``taskkill`` never reaches a user-mode command that has left the queue. The poll
    therefore hands the client a per-dispatch token and the canonical public URL, and
    the client asks that endpoint every few seconds whether this dispatch is cancelled.
    """
    setup_auth(monkeypatch)
    state = _state_with(_mapping(), public_base=PUBLIC_BASE + "/")
    status, body, _ = _dispatch_user_mode(state)
    assert status == 200, body
    status, body, _ = call(
        routes.oracle_mesh_read_poll, Request({}, state, secret=SECRET))
    assert status == 200, body
    dispatch = body["dispatch"]
    assert dispatch["user_mode"] is True
    assert dispatch["kind"] == "command"
    # The canonical public base (trailing slash trimmed) + the one fixed path.
    assert dispatch["cancel_poll_url"] == PUBLIC_BASE + routes.ORACLE_MESH_READ_CANCEL_POLL_PATH
    # The token is THIS dispatch's own, verifiable by the same source the server checks with.
    source = state.oracle_mesh_return_source
    assert source.cancel_check_token_matches(dispatch["dispatch_id"], dispatch["cancel_token"])
    assert dispatch["cancel_token"] != SECRET


def test_user_mode_poll_without_a_public_base_omits_the_cancel_fields(monkeypatch):
    """No public base configured keeps the exact older response; the client never self-cancels."""
    setup_auth(monkeypatch)
    state = _state()  # no settings.public_base_url
    status, body, _ = _dispatch_user_mode(state)
    assert status == 200, body
    status, body, _ = call(
        routes.oracle_mesh_read_poll, Request({}, state, secret=SECRET))
    assert status == 200, body
    dispatch = body["dispatch"]
    assert dispatch["user_mode"] is True
    assert "cancel_poll_url" not in dispatch
    assert "cancel_token" not in dispatch


def test_system_mode_poll_never_carries_the_cancel_fields(monkeypatch):
    """SYSTEM lane is out of #7215 scope: even with a public base, it is projected as before."""
    setup_auth(monkeypatch)
    state = _state_with(_mapping(), public_base=PUBLIC_BASE)
    _dispatch(state)  # default user_mode=False
    status, body, _ = call(
        routes.oracle_mesh_read_poll, Request({}, state, secret=SECRET))
    assert status == 200, body
    dispatch = body["dispatch"]
    assert dispatch["user_mode"] is False
    assert "cancel_poll_url" not in dispatch
    assert "cancel_token" not in dispatch


def test_clean_command_result_is_delivered_once_with_its_output(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    _, created, _ = _dispatch(state)
    row = state.history_store.rows[created["dispatch"]["dispatch_id"]]

    status, body, _ = _submit(state, row, termination="exited", exit_code=0,
                              body=STDOUT.encode("utf-8"))
    assert status == 200, body
    assert len(state.history_store.appended) == 1
    appended = state.history_store.appended[0]
    assert appended["status"] == "completed"
    assert appended["preserve_edges"] is True
    assert "종료 코드: 0" in appended["content"]
    assert "PowerShell" in appended["content"]
    # The PC output is preserved byte-for-byte inside the delimiters.
    assert STDOUT in appended["content"]

    # A duplicate submit is refused and appends nothing a second time.
    status, body, _ = _submit(state, row, termination="exited", exit_code=0,
                              body=STDOUT.encode("utf-8"))
    assert status == 409
    assert len(state.history_store.appended) == 1


def test_nonzero_exit_is_reported_as_a_real_failure(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    _, created, _ = _dispatch(state)
    row = state.history_store.rows[created["dispatch"]["dispatch_id"]]
    status, body, _ = _submit(state, row, termination="exited", exit_code=3,
                              body=b"denied")
    assert status == 200, body
    appended = state.history_store.appended[0]
    assert appended["status"] == "failed"
    assert "종료 코드: 3" in appended["content"]
    assert state.history_store.finished[-1][1] == "failed"


def test_no_reply_never_invents_an_exit_code(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    _, created, _ = _dispatch(state)
    row = state.history_store.rows[created["dispatch"]["dispatch_id"]]
    status, body, _ = _submit(state, row, termination="no_reply", exit_code=None,
                              body=b"")
    assert status == 200, body
    appended = state.history_store.appended[0]
    assert appended["status"] == "failed"
    assert "확인되지 않음" in appended["content"]
    assert "종료 코드: 0" not in appended["content"]


def test_exit_code_is_required_for_every_other_termination(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    _, created, _ = _dispatch(state)
    row = state.history_store.rows[created["dispatch"]["dispatch_id"]]
    status, body, _ = _submit(state, row, termination="exited", exit_code=None,
                              body=b"")
    assert status == 400
    assert body["error"]["code"] == "oracle_mesh_invalid_body"


def test_read_lane_projection_is_unchanged(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    text = "PADIEM TXT\n"
    row = asyncio.run(state.history_store.create_oracle_mesh_dispatch(
        user_id=OWNER, run_id=RUN, command_id="c", tool_request_ref="t",
        request_id="r", revision_ref="rev", evidence_ref=None,
        request_fingerprint="f", account_ref=ACCOUNT, workspace_ref=WORKSPACE,
        device_id=DEVICE, binding_ref=None, node_ref=NODE,
        root_ref="meshcentral_private_trial",
        path_relative="meshcentral-padiem-trial.txt", file_path=FILE_PATH,
        expires_at="2099-01-01T00:00:00.000Z",
    ))
    status, body, _ = _submit(state, row, termination="exited", exit_code=0,
                              body=text.encode("utf-8"))
    assert status == 200, body
    appended = state.history_store.appended[0]
    assert appended["status"] == "completed"
    # The read lane is wrapped in the same markers as a command result so its
    # own edges survive the shared history projection.
    assert appended["content"] == (
        "PC 파일 읽기 결과\n--- 출력 1/1 시작 ---\n" + text + "\n--- 출력 끝 ---"
    )
    assert appended["preserve_edges"] is False


def test_intent_requires_an_explicit_delimited_command():
    from app.claw_general_pc_intent import _requested_local_command

    assert _requested_local_command("내 PC에서 `hostname.exe` 실행해줘") == (True, "hostname.exe")
    assert _requested_local_command("COM1에서 `hostname.exe` 실행해 주세요") == (True, "hostname.exe")
    # Prose about running something is not an execution order.
    assert _requested_local_command("내 PC에서 실행 계획을 알려줘") == (False, None)
    # No delimiter, two commands, or no PC marker: not this lane.
    assert _requested_local_command("내 PC에서 hostname.exe 실행해줘") == (False, None)
    assert _requested_local_command("내 PC에서 `a.exe` `b.exe` 실행해줘") == (False, None)
    assert _requested_local_command("`hostname.exe` 실행해줘") == (False, None)
    # A command is ordinary text: Korean, spaces and quotes are allowed.
    assert _requested_local_command("내 PC에서 `type 보고서.txt` 실행해줘") == (True, "type 보고서.txt")
    assert _requested_local_command('내 PC에서 `echo "한글 경로 테스트"` 실행해줘') == (
        True, 'echo "한글 경로 테스트"',
    )
    # NUL and carriage return never reach the PC.
    assert _requested_local_command("내 PC에서 `host\x00name` 실행해줘") == (False, None)
    assert _requested_local_command("내 PC에서 `host\rname` 실행해줘") == (False, None)


def test_timeout_is_stored_without_an_exit_code(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    _, created, _ = _dispatch(state)
    row = state.history_store.rows[created["dispatch"]["dispatch_id"]]
    status, body, _ = _submit(state, row, termination="timed_out", exit_code=None,
                              body=b"partial output")
    assert status == 200, body
    appended = state.history_store.appended[0]
    assert appended["status"] == "failed"
    assert "대기 시간 초과" in appended["content"]
    assert "확인되지 않음" in appended["content"]
    assert "종료 코드: 0" not in appended["content"]
    assert state.history_store.finished[-1][1] == "failed"
    code, raw, _ = _retrieve(state, row["dispatch_id"])
    assert (code, raw) == (200, b"partial output")


def test_output_too_large_is_an_explicit_result(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    _, created, _ = _dispatch(state)
    row = state.history_store.rows[created["dispatch"]["dispatch_id"]]
    status, body, _ = _submit(state, row, termination="output_too_large", exit_code=0,
                              body=b"")
    assert status == 200, body
    appended = state.history_store.appended[0]
    assert appended["status"] == "completed"
    assert "전송 한도를 초과" in appended["content"]
    assert "종료 코드: 0" in appended["content"]
    assert "출력 시작" not in appended["content"]


def test_an_answer_without_an_exit_code_is_not_reported_as_no_answer(monkeypatch):
    """PowerShell records `$LASTEXITCODE` only for a native program or script.

    A cmdlet-only pipeline answers completely and reports no number. That must
    arrive as a delivered result whose code is unobserved, never as a silent
    console and never as exit 0.
    """
    setup_auth(monkeypatch)
    state = _state()
    _, created, _ = _dispatch(state)
    row = state.history_store.rows[created["dispatch"]["dispatch_id"]]
    status, body, _ = _submit(state, row, termination="no_exit_code",
                              exit_code=None, body="결과\n".encode("utf-8"))
    assert status == 200, body
    content = state.history_store.appended[0]["content"]
    assert "종료 코드: 확인되지 않음" in content
    assert "콘솔 응답 없음" not in content
    assert state.history_store.appended[0]["status"] == "completed"
    assert state.history_store.finished == [(row["dispatch_id"], "done")]
    assert row["result_sha256"] == hashlib.sha256(
        "결과\n".encode("utf-8")
    ).hexdigest()


def test_a_command_refused_before_the_pc_is_reported_as_not_executed(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    _, created, _ = _dispatch(state)
    row = state.history_store.rows[created["dispatch"]["dispatch_id"]]
    status, body, _ = _submit(state, row, termination="not_executed",
                              exit_code=None, body=b"")
    assert status == 200, body
    content = state.history_store.appended[0]["content"]
    assert "실행되지 않음" in content
    assert "콘솔 응답 없음" not in content
    assert "종료 코드: 0" not in content


def test_a_large_output_is_split_into_several_messages(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    _, created, _ = _dispatch(state)
    row = state.history_store.rows[created["dispatch"]["dispatch_id"]]
    lines = []
    for index in range(3500):
        lines.append("line-%04d" % index + "x" * 12)
    big = ("\n".join(lines) + "\n").encode("utf-8")
    status, body, _ = _submit(state, row, termination="exited", exit_code=0, body=big)
    assert status == 200, body
    appended = state.history_store.appended
    assert len(appended) > 1
    ids = [item["message_id"] for item in appended]
    assert len(set(ids)) == len(ids)
    assert all(item["message_id"].startswith("msg_ltr_") for item in appended)
    assert all(len(item["content"]) <= 8000 for item in appended)
    rebuilt = "".join(
        item["content"].split(" 시작 ---\n", 1)[1].rsplit("\n--- 출력 끝 ---", 1)[0]
        for item in appended
    )
    # The parts are a byte-exact partition, not a line-rejoined approximation:
    # concatenating them reproduces the output including every terminator, and
    # the digest the server pinned belongs to those same bytes.
    assert rebuilt == big.decode("utf-8")
    assert len(rebuilt.encode("utf-8")) == len(big)
    assert hashlib.sha256(rebuilt.encode("utf-8")).hexdigest() == (
        state.history_store.rows[row["dispatch_id"]]["result_sha256"]
    )
    code, raw, _ = _retrieve(state, row["dispatch_id"])
    assert (code, raw) == (200, big)


def test_a_long_txt_read_is_split_and_preserved(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    row = asyncio.run(state.history_store.create_oracle_mesh_dispatch(
        user_id=OWNER, run_id=RUN, command_id="c", tool_request_ref="t",
        request_id="r", revision_ref="rev", evidence_ref=None,
        request_fingerprint="f", account_ref=ACCOUNT, workspace_ref=WORKSPACE,
        device_id=DEVICE, binding_ref=None, node_ref=NODE,
        root_ref="meshcentral_private_trial",
        path_relative="보고서.txt", file_path="C:\\사용자\\보고서.txt",
        expires_at="2099-01-01T00:00:00.000Z",
    ))
    text = ("한글 문서 라인 " * 900 + "\n")
    status, body, _ = _submit(state, row, termination="exited", exit_code=0,
                              body=text.encode("utf-8"))
    assert status == 200, body
    appended = state.history_store.appended
    assert len(appended) > 1
    assert all(item["content"].startswith("PC 파일 읽기 결과") for item in appended)


def test_a_duplicate_submit_still_appends_nothing(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    _, created, _ = _dispatch(state)
    row = state.history_store.rows[created["dispatch"]["dispatch_id"]]
    big = ("y" * 9000 + "\n").encode("utf-8")
    _submit(state, row, termination="exited", exit_code=0, body=big)
    first = len(state.history_store.appended)
    status, body, _ = _submit(state, row, termination="exited", exit_code=0, body=big)
    assert status in (200, 409)
    assert len(state.history_store.appended) == first


def _big_body(parts=300, width=7380):
    lines = []
    for index in range(parts):
        lines.append("LINE-%06d-" % index + "x" * width)
    return ("\n".join(lines) + "\n").encode("utf-8")


def _retrieve(state, dispatch_id):
    req = Request({}, state)
    req.path_params = {"dispatch_id": dispatch_id}
    response = asyncio.run(routes.oracle_mesh_read_original(req))
    return response.status_code, response.body, dict(response.headers)


def test_over_budget_output_is_stored_with_preview_and_retrievable(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    _, created, _ = _dispatch(state)
    row = state.history_store.rows[created["dispatch"]["dispatch_id"]]
    body = _big_body()
    digest = hashlib.sha256(body).hexdigest()
    status, payload, _ = _submit(state, row, termination="exited", exit_code=0, body=body)
    assert status == 200, payload
    # The original is stored before any completion is reported.
    assert state.history_store.originals.get(row["dispatch_id"]) == body
    assert state.history_store.finished[-1] == (row["dispatch_id"], "done")
    # The conversation carries one preview message with the retrieval ref.
    assert len(state.history_store.appended) == 1
    notice = state.history_store.appended[0]
    assert notice["status"] == "completed"
    assert notice["message_id"].startswith("msg_ltr_")
    assert "_p" not in notice["message_id"]
    assert "미리보기" in notice["content"]
    assert digest in notice["content"]
    assert str(len(body)) in notice["content"]
    assert ("/api/claw/connector/mesh-results/" + row["dispatch_id"]) in notice["content"]
    assert "dispatch에 그대로 보관" not in notice["content"]
    # The owner reads the whole original back: full bytes and digest match.
    status, raw, headers = _retrieve(state, row["dispatch_id"])
    assert status == 200
    assert raw == body
    assert headers.get("x-oracle-mesh-content-sha256") == digest
    assert headers.get("content-type", "").startswith("text/plain")


def test_original_retrieval_refuses_foreign_and_unknown_ids(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    _, created, _ = _dispatch(state)
    row = state.history_store.rows[created["dispatch"]["dispatch_id"]]
    body = _big_body()
    status, payload, _ = _submit(state, row, termination="exited", exit_code=0, body=body)
    assert status == 200, payload
    monkeypatch.setattr(routes, "current_user_id", lambda request: "foreign-user")
    monkeypatch.setattr(mesh_result_routes, "current_user_id", lambda request: "foreign-user")
    monkeypatch.setattr(mesh_dispatch, "current_user_id", lambda request: "foreign-user")
    status, _, _ = _retrieve(state, row["dispatch_id"])
    assert status == 404
    monkeypatch.setattr(routes, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(mesh_result_routes, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(mesh_dispatch, "current_user_id", lambda request: OWNER)
    status, _, _ = _retrieve(state, "dsp-unknown")
    assert status == 404


def test_original_store_failure_parks_and_retry_recovers(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    _, created, _ = _dispatch(state)
    row = state.history_store.rows[created["dispatch"]["dispatch_id"]]
    body = _big_body()
    state.history_store.fail_store = True
    status, payload, _ = _submit(state, row, termination="exited", exit_code=0, body=body)
    assert status == 503
    assert payload["error"]["code"] == "oracle_mesh_original_unavailable"
    assert row["state"] == "store_failed"
    assert state.history_store.appended == []
    assert state.history_store.finished == []
    # The resend carries the SAME bytes; the PC command is not re-run and no
    # completion was ever reported for the parked attempt.
    state.history_store.fail_store = False
    status, payload, _ = _submit(state, row, termination="exited", exit_code=0, body=body)
    assert status == 200, payload
    assert state.history_store.finished[-1] == (row["dispatch_id"], "done")
    assert state.history_store.originals[row["dispatch_id"]] == body
    assert len(state.history_store.appended) == 1


def test_withheld_output_states_non_delivery(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    _, created, _ = _dispatch(state)
    row = state.history_store.rows[created["dispatch"]["dispatch_id"]]
    status, payload, _ = _submit(state, row, termination="output_too_large", exit_code=0,
                                body=b"")
    assert status == 200, payload
    appended = state.history_store.appended[0]
    assert appended["status"] == "completed"
    assert "전송 한도를 초과" in appended["content"]
    assert "다시 조회할 수 없습니다" in appended["content"]
    assert "출력 시작" not in appended["content"]
    assert row["dispatch_id"] not in state.history_store.originals


def test_duplicate_over_budget_submit_appends_nothing(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    _, created, _ = _dispatch(state)
    row = state.history_store.rows[created["dispatch"]["dispatch_id"]]
    body = _big_body()
    status, payload, _ = _submit(state, row, termination="exited", exit_code=0, body=body)
    assert status == 200, payload
    status, payload, _ = _submit(state, row, termination="exited", exit_code=0, body=body)
    assert status == 409
    assert len(state.history_store.appended) == 1


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


def test_command_intent_falls_back_to_the_verified_owner_and_pins_the_active_link(monkeypatch):
    setup_auth(monkeypatch)
    state = _state_with(_owner_keyed_map(), pairing=Links([
        {"link_id": "link-owner", "mesh_node_id": NODE, "state": "active"},
    ]))
    status, body, _ = _dispatch_to(state, NODE)
    assert status == 200, body
    row = state.history_store.rows[body["dispatch"]["dispatch_id"]]
    # The unpinned map row authorizes the command; the owner's own active link
    # names the PC, so the placeholder node never reaches the executor.
    assert row["device_id"] == NODE
    assert row["node_ref"] == NODE


def test_command_intent_keeps_requiring_the_map_command_grant(monkeypatch):
    setup_auth(monkeypatch)
    state = _state_with(_owner_keyed_map(command_exec=False), pairing=Links([
        {"link_id": "link-owner", "mesh_node_id": NODE, "state": "active"},
    ]))
    status, body, _ = _dispatch_to(state, NODE)
    assert status == 403
    assert body["error"]["code"] == "oracle_mesh_command_unverified"
    assert state.history_store.rows == {}


def test_command_intent_refuses_when_the_map_pins_another_pc(monkeypatch):
    setup_auth(monkeypatch)
    state = _state_with(_owner_keyed_map(device_id=DEVICE), pairing=Links([
        {"link_id": "link-owner", "mesh_node_id": NODE, "state": "active"},
    ]))
    status, body, _ = _dispatch_to(state, NODE)
    assert status == 403
    assert body["error"]["code"] == "oracle_mesh_command_unverified"


def test_command_intent_owner_fallback_without_a_link_is_denied(monkeypatch):
    setup_auth(monkeypatch)
    state = _state_with(_owner_keyed_map(), pairing=Links([]))
    status, body, _ = _dispatch_to(state, NODE)
    assert status == 409 and body["error"]["code"] == "pc_connection_required"
    assert state.history_store.rows == {}  # A deployment map alone no longer authorizes queueing.


def test_no_reply_short_body_is_kept_as_the_readable_original(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    _, created, _ = _dispatch(state)
    dispatch_id = created["dispatch"]["dispatch_id"]
    row = state.history_store.rows[dispatch_id]
    body = b"Authentication token required, use --token [number]."
    status, response, _ = _submit(state, row, termination="no_reply",
                                  exit_code=None, body=body)
    assert status == 200, response
    # The MCP output read needs the stored original; without it a completed
    # failure is reported as "output not verified" instead of this message.
    assert state.history_store.originals[dispatch_id] == body
    assert row["result_sha256"] == hashlib.sha256(body).hexdigest()
    assert state.history_store.finished[-1][1] == "failed"


@pytest.mark.parametrize("denial_at", [None, "owner", "target", "helper"])
def test_dispatch_extraction_preserves_authority_order_and_fingerprint(monkeypatch, denial_at):
    from app import pc_helper_update_routes

    events = []
    history = History()
    original_create = history.create_oracle_mesh_dispatch
    async def create(**fields):
        events.append("dispatch")
        return await original_create(**fields)
    async def owner(*args, **kwargs):
        events.append("owner")
        return None if denial_at == "owner" else {"account_ref": ACCOUNT, "workspace_ref": WORKSPACE}
    async def target(*args, **kwargs):
        events.append("target")
        return None if denial_at == "target" else _mapping()[0]
    async def helper(*args, **kwargs):
        events.append("helper")
        return (409, "helper_update_required") if denial_at == "helper" else None
    monkeypatch.setattr(history, "create_oracle_mesh_dispatch", create)
    monkeypatch.setattr(mesh_dispatch, "mode_connector_read", owner)
    monkeypatch.setattr(mesh_dispatch, "_owner_command_target", target)
    monkeypatch.setattr(pc_helper_update_routes, "command_update_denial", helper)
    source = routes.build_oracle_mesh_return_source(_mapping(), SECRET, routes.EXECUTION_MODE_MESH)
    state = SimpleNamespace(oracle_mesh_return_source=source, history_store=history,
                            control_plane_identity_authority=Identity(), pc_device_pairing_store=active_owner_pairing(OWNER, DEVICE))
    session = SimpleNamespace(session_id="session.owner", tenant_id=TENANT_WS)
    assert routes.dispatch_oracle_mesh_command_intent is mesh_dispatch.dispatch_oracle_mesh_command_intent
    response = asyncio.run(routes.dispatch_oracle_mesh_command_intent(
        Request({}, state), command=COMMAND, wire={"run_id": RUN, "device_id": DEVICE},
        trusted_owner=(session, OWNER, TENANT_WS), tool_call_ref="call-order-1"))
    expected = ["owner", "target", "helper", "dispatch"]
    if denial_at:
        assert events == expected[:expected.index(denial_at) + 1]
        assert response.status_code in (403, 409, 503)
        assert not history.rows
    else:
        assert events == expected
        assert response.status_code == 200
        row, = history.rows.values()
        assert row["request_fingerprint"] == hashlib.sha256(
            (ACCOUNT + "|" + NODE + "|" + COMMAND).encode("utf-8")).hexdigest()
        assert row["tool_request_ref"] == "call-order-1"


@pytest.mark.parametrize("user_mode", [False, True])
def test_large_mcp_shell_input_is_staged_only_for_the_owner_and_redeemed_once(user_mode):
    import base64
    import time

    from app import mcp_gateway_shell as shell
    from app import oracle_mesh_shell_input as inputs
    from app.queue_store_proxy import QueueUnavailable

    job_id = "dsp_" + "a" * 32

    class BackgroundHistory(History):
        stopped = False

        async def create_oracle_mesh_dispatch(self, **fields):
            if job_id in self.rows:
                assert fields["retain_shell_receipt"] is True
                return dict(self.rows[job_id])
            row = await super().create_oracle_mesh_dispatch(**fields)
            self.rows.pop(row["dispatch_id"])
            row["dispatch_id"] = job_id
            row["created_at"] = datetime.now(timezone.utc).isoformat()
            self.rows[job_id] = row
            return dict(row)

        async def renew_oracle_mesh_claim(self, *, dispatch_id, nonce_sha256):
            row = self.rows.get(dispatch_id)
            if row and row["state"] == "pending" and row["nonce_sha256"] == nonce_sha256:
                return row["expires_at"]
            return None

        async def oracle_mesh_dispatch_cancellation(self, *, dispatch_id):
            assert dispatch_id == job_id
            return self.stopped

    class TemporaryStore:
        reject_body = False

        def __init__(self):
            self.entries = {}

        async def call(self, method, *, ref, scope, **fields):
            key = (ref, scope)
            if method == "deposit_shell_input":
                if self.reject_body:
                    raise QueueUnavailable("fixture queue body limit", status_code=413)
                assert key not in self.entries and inputs.shell_input_ref(fields["marker"]) is not None
                self.entries[key] = fields["material"]
                return True
            if method == "discard_shell_input":
                self.entries.pop(key, None)
                return None
            assert method == "take_shell_input" and fields["dispatch_id"] == job_id
            assert fields["nonce_sha256"] == state.history_store.rows[job_id]["nonce_sha256"]
            return self.entries.pop(key, None)

    state = _state_with(_mapping(), public_base="https://chat.example.test")
    state.pc_device_pairing_store = active_owner_pairing(OWNER, DEVICE)
    state.history_store = BackgroundHistory()
    state.queue_client = TemporaryStore()

    long_command = "#" + "x" * 50_001 + "\nWrite-Output 'reference-tail'"
    cwd = "D:/" + "/".join(["long-cwd"] * 400)
    arguments = {
        "command": long_command, "cwd": cwd, "shell": "powershell",
        "mode": "user" if user_mode else "system", "retry_key": "large-receipt",
    }
    assert shell.validate_pc_shell_start_arguments(arguments, user_mode_enabled=True)
    assert "maxLength" not in shell.pc_shell_start_properties()["command"]
    assert "maxLength" not in shell.pc_shell_start_properties()["cwd"]

    def start(owner=OWNER, args=None):
        return asyncio.run(shell.execute_pc_shell_start(
            Request({}, state), uid=owner, workspace_id=TENANT_WS, device_id=DEVICE,
            run_id=RUN, session=SimpleNamespace(session_id="owner-session", tenant_id="tenant"),
            conversation_id=CONVERSATION, arguments=arguments if args is None else args,
        ))

    assert start(owner="foreign-owner")["status"] == "unavailable"
    assert not state.queue_client.entries and not state.history_store.rows
    state.queue_client.reject_body = True
    assert start()["deny_reason"] == "pc_shell_input_queue_body_too_large"
    assert not state.queue_client.entries and not state.history_store.rows
    state.queue_client.reject_body = False
    first = start()
    assert first["status"] == "queued" and first["job_id"] == job_id
    row = state.history_store.rows[job_id]
    marker = inputs.shell_input_ref(row["command_text"])
    assert marker is not None and len(row["command_text"]) < 256
    assert long_command not in str(row) and cwd not in str(row)
    key, = state.queue_client.entries
    assert start()["job_id"] == job_id
    assert list(state.queue_client.entries) == [key]
    assert start(args={**arguments, "command": long_command + "!"})["code"] == "pc_shell_retry_conflict"
    assert list(state.queue_client.entries) == [key]

    status, reply, _ = call(routes.oracle_mesh_read_poll, Request({}, state, secret=SECRET))
    assert status == 200
    dispatch = reply["dispatch"]
    assert dispatch["user_mode"] is user_mode and len(dispatch["command_text"]) < 20_000
    if user_mode:
        script = json.loads(dispatch["command_text"])["command"]
    else:
        encoded = dispatch["command_text"].split("'", 2)[1]
        script = base64.b64decode(encoded).decode("utf-8")
    assert long_command not in script and cwd not in script and SECRET not in script
    wire = json.loads(script.splitlines()[1].split("'", 2)[1])

    def fetch(body):
        return asyncio.run(inputs.fetch_shell_input(Request(body, state)))

    assert fetch({**wire, "nonce": "9" * 32}).status_code == 404
    expired = {**wire, "expires": int(time.time()) - 1}
    expired["proof"] = state.oracle_mesh_return_source.shell_input_token(inputs._claim(expired))
    assert fetch(expired).status_code == 404
    stored_nonce = row["nonce_sha256"]
    row["nonce_sha256"] = "0" * 64
    assert fetch(wire).status_code == 404
    row["nonce_sha256"] = stored_nonce
    state.history_store.stopped = True
    assert fetch(wire).status_code == 404
    state.history_store.stopped = False
    assert list(state.queue_client.entries) == [key]
    content = fetch(wire)
    assert content.status_code == 200 and content.headers["cache-control"] == "no-store"
    assert json.loads(content.body) == {"shell": "powershell", "cwd": cwd, "command": long_command}
    assert fetch(wire).status_code == 404 and not state.queue_client.entries


def _submit_streams(state, dispatch_row, *, body: bytes, streams: dict):
    nonce = "n" * 32
    state.history_store.rows[dispatch_row["dispatch_id"]]["nonce_sha256"] = (
        hashlib.sha256(nonce.encode("utf-8")).hexdigest()
    )
    payload = {
        "dispatch_id": dispatch_row["dispatch_id"], "nonce": nonce,
        "termination": "exited", "exit_code": 0,
        "content_utf8": body.decode("utf-8"),
        "content_sha256": hashlib.sha256(body).hexdigest(), "content_bytes": len(body),
        **streams,
    }
    return call(routes.oracle_mesh_read_result, Request(payload, state, secret=SECRET))


def _stream_fields(stdout: bytes, stderr: bytes) -> dict:
    fields = {}
    for name, raw in (("stdout", stdout), ("stderr", stderr)):
        fields[name + "_b64"] = base64.b64encode(raw).decode("ascii")
        fields[name + "_sha256"] = hashlib.sha256(raw).hexdigest()
        fields[name + "_bytes"] = len(raw)
    return fields


def _dispatched_row(state):
    _, created, _ = _dispatch(state)
    return state.history_store.rows[created["dispatch"]["dispatch_id"]]


def test_stream_store_failure_still_delivers_the_result(monkeypatch):
    # #9124-10 follow-up: the raw streams are a bonus. A store that throws
    # must never fail or park the command result itself.
    setup_auth(monkeypatch)
    state = _state()
    row = _dispatched_row(state)
    state.history_store.stream_store_error = RuntimeError("store down")
    status, body, _ = _submit_streams(
        state, row, body=STDOUT.encode("utf-8"),
        streams=_stream_fields(STDOUT.encode("cp949"), b"err\r\n"))
    assert status == 200, body
    assert len(state.history_store.appended) == 1
    assert STDOUT in state.history_store.appended[0]["content"]
    assert state.history_store.streams == []


def test_broken_stream_pair_is_dropped_and_the_result_is_delivered(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    row = _dispatched_row(state)
    fields = _stream_fields(STDOUT.encode("cp949"), b"err\r\n")
    fields["stderr_sha256"] = hashlib.sha256(b"other").hexdigest()
    status, body, _ = _submit_streams(
        state, row, body=STDOUT.encode("utf-8"), streams=fields)
    assert status == 200, body
    assert len(state.history_store.appended) == 1
    assert state.history_store.appended[0]["status"] == "completed"
    assert [call["stream"] for call in state.history_store.streams] == ["stdout"]


def test_oversize_stream_without_b64_is_delivered_and_not_stored(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    row = _dispatched_row(state)
    fields = {
        "stdout_sha256": hashlib.sha256(b"x" * 10).hexdigest(),
        "stdout_bytes": 6_000_001,
        "stderr_b64": base64.b64encode(b"err\r\n").decode("ascii"),
        "stderr_sha256": hashlib.sha256(b"err\r\n").hexdigest(),
        "stderr_bytes": 5,
    }
    status, body, _ = _submit_streams(
        state, row, body=STDOUT.encode("utf-8"), streams=fields)
    assert status == 200, body
    assert len(state.history_store.appended) == 1
    assert [call["stream"] for call in state.history_store.streams] == ["stderr"]


def test_foreign_stream_store_is_still_forbidden(monkeypatch):
    setup_auth(monkeypatch)
    state = _state()
    row = _dispatched_row(state)
    state.history_store.stream_store_error = HistoryForbidden("not owned")
    status, body, _ = _submit_streams(
        state, row, body=STDOUT.encode("utf-8"),
        streams=_stream_fields(STDOUT.encode("cp949"), b"err\r\n"))
    assert status == 403, body
    assert state.history_store.appended == []
