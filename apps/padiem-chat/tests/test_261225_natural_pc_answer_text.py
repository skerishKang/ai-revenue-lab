"""Three fixed natural PC questions answer in plain words on success.

Only the drive list, host name and database file search commands keep the raw
command-result frame when their answer is whole and successful. Every other
command, and every failed, timed-out, cancelled or unexpected answer, keeps
the existing raw text. The verified original bytes and digest stay raw.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from types import SimpleNamespace

import pytest

from app import oracle_mesh_read_return_routes as routes
from app import oracle_mesh_result_projection as projection
from app import oracle_mesh_result_routes as result_routes
from app.claw_general_pc_intent import (
    _DRIVE_LIST_QUERY, _HOSTNAME_QUERY, _natural_pc_query_command,
)

_DATABASE_SEARCH_QUERY = _natural_pc_query_command("내 PC에 데이터베이스가 있나?")

DISPATCH_ID = "dsp-" + "b" * 28
NONCE = "nonce-fixture-natural-0123456789"
CONVERSATION_ID = "chat_" + "c" * 32
OWNER = "owner-natural-1"
DEVICE = "node//" + "d" * 24
FAKE_PC = "가짜 작업실 PC"
FAKE_PC_2 = "가짜 서재 PC"
C_USED = 104953622528
C_FREE = 22032584704
C_TOTAL = C_USED + C_FREE
D_USED = 659706976665
D_FREE = 1319413953331
DRIVE_OUTPUT = json.dumps([
    {"Name": "C", "Root": "C:\\", "Used": C_USED, "Free": C_FREE},
    {"Name": "D", "Root": "D:\\", "Used": D_USED, "Free": D_FREE},
])
EXPECTED_DRIVE_TWO = (
    f"{FAKE_PC}의 드라이브\n"
    "- C: 전체 118GB 중 21GB 남음\n"
    "- D: 전체 1.8TB 중 1.2TB 남음"
)


def _dispatch(command_text: str) -> dict:
    return {
        "dispatch_id": DISPATCH_ID, "run_id": "run-natural-1", "user_id": OWNER,
        "claim": "first", "kind": "command", "command_id": "cmd-natural-1",
        "revision_ref": "rev-1", "command_text": command_text, "device_id": DEVICE,
    }


def _wire(output: str, termination: str = "no_exit_code",
          exit_code: int | None = None) -> dict:
    raw = output.encode("utf-8")
    return {
        "dispatch_id": DISPATCH_ID, "nonce": NONCE, "termination": termination,
        "exit_code": exit_code, "content_utf8": output,
        "content_sha256": hashlib.sha256(raw).hexdigest(), "content_bytes": len(raw),
    }


def _plain(command: str, output: str, *, termination: str = "no_exit_code",
           exit_code: int | None = None, name: str | None = FAKE_PC) -> str:
    dispatch = {"command_text": command, "_pc_natural_answer_allowed": True}
    if name is not None:
        dispatch["_pc_display_name"] = name
    return projection._command_result_content(
        dispatch, {"termination": termination, "exit_code": exit_code}, output,
    )


def _assert_raw(content: str, command: str, output: str, *, name: str | None = FAKE_PC):
    first = f"{name} 명령 실행 결과" if name is not None else "명령 실행 결과"
    assert content.splitlines()[0] == first
    assert "명령: " + command in content
    assert ("--- 출력 시작 ---" in content
            or "--- 출력 1/1 시작 ---" in content)
    assert output in content
    assert "--- 출력 끝 ---" in content


def test_two_drives_are_written_as_readable_lines():
    assert _plain(_DRIVE_LIST_QUERY, DRIVE_OUTPUT) == EXPECTED_DRIVE_TWO


def test_one_drive_object_is_written_as_readable_lines():
    output = json.dumps({"Name": "D", "Root": "D:\\", "Used": D_USED, "Free": D_FREE})
    assert _plain(_DRIVE_LIST_QUERY, output, name=FAKE_PC_2) == (
        f"{FAKE_PC_2}의 드라이브\n- D: 전체 1.8TB 중 1.2TB 남음"
    )


@pytest.mark.parametrize("drive", [
    {"Name": "C", "Root": "C:\\", "Used": None, "Free": None},
    {"Name": "C", "Root": "C:\\"},
    {"Name": "C", "Root": "C:\\", "Used": "12", "Free": C_FREE},
    {"Name": "C", "Root": "C:\\", "Used": -1, "Free": C_FREE},
    {"Name": "C", "Root": "C:\\", "Used": True, "Free": C_FREE},
    {"Name": "C", "Root": "C:\\", "Used": 0, "Free": 0},
])
def test_a_drive_without_a_size_says_so(drive):
    assert _plain(_DRIVE_LIST_QUERY, json.dumps(drive)) == (
        f"{FAKE_PC}의 드라이브\n- C: 크기를 알 수 없음"
    )


def test_a_full_drive_shows_zero_free():
    output = json.dumps({"Name": "C", "Root": "C:\\", "Used": C_TOTAL, "Free": 0})
    assert _plain(_DRIVE_LIST_QUERY, output) == (
        f"{FAKE_PC}의 드라이브\n- C: 전체 118GB 중 0GB 남음"
    )


def test_an_empty_drive_shows_its_free_size():
    output = json.dumps({"Name": "C", "Root": "C:\\", "Used": 0, "Free": C_TOTAL})
    assert _plain(_DRIVE_LIST_QUERY, output) == (
        f"{FAKE_PC}의 드라이브\n- C: 전체 118GB 중 118GB 남음"
    )


def test_sizes_below_one_gb_are_written_in_mb():
    mib = 1024 ** 2
    output = json.dumps({
        "Name": "C", "Root": "C:\\", "Used": 512 * mib, "Free": 256 * mib,
    })
    assert _plain(_DRIVE_LIST_QUERY, output) == (
        f"{FAKE_PC}의 드라이브\n- C: 전체 768MB 중 256MB 남음"
    )


def test_drive_without_a_pc_name_has_no_name_in_the_heading():
    assert _plain(_DRIVE_LIST_QUERY, DRIVE_OUTPUT, name=None) == (
        "드라이브\n- C: 전체 118GB 중 21GB 남음\n- D: 전체 1.8TB 중 1.2TB 남음"
    )


def test_non_json_drive_output_keeps_original_shape():
    output = '[{"Name":"C","Used":1,"Free":2}'
    content = _plain(_DRIVE_LIST_QUERY, output)
    _assert_raw(content, _DRIVE_LIST_QUERY, output)
    assert "의 드라이브" not in content


def test_truncated_drive_output_keeps_original_shape():
    output = '[{"Name":"C","Root":"C:\\\\","Used":1,"Free":2}'
    _assert_raw(_plain(_DRIVE_LIST_QUERY, output), _DRIVE_LIST_QUERY, output)
    _assert_raw(
        _plain(_DRIVE_LIST_QUERY, DRIVE_OUTPUT, termination="output_too_large", exit_code=0),
        _DRIVE_LIST_QUERY, DRIVE_OUTPUT,
    )


@pytest.mark.parametrize(("termination", "exit_code", "line"), [
    ("timed_out", None, "종료 상태: 대기 시간 초과"),
    ("cancelled", None, "종료 상태: 중지 요청됨"),
    ("exited", 1, "종료 상태: exited"),
])
def test_timeout_cancel_and_error_keep_original_shape(termination, exit_code, line):
    content = _plain(
        _DRIVE_LIST_QUERY, DRIVE_OUTPUT, termination=termination, exit_code=exit_code,
    )
    _assert_raw(content, _DRIVE_LIST_QUERY, DRIVE_OUTPUT)
    assert line in content
    assert "종료 코드: 1" in content if exit_code == 1 else "종료 코드: 확인되지 않음" in content
    assert "의 드라이브" not in content


def test_hostname_uses_the_command_output():
    content = _plain(_HOSTNAME_QUERY, "FAKE-HOST.example\r\n",
                     termination="exited", exit_code=0)
    assert content == "이 PC의 이름은 FAKE-HOST.example입니다."
    assert FAKE_PC not in content


def test_hostname_without_a_pc_name_uses_the_same_output():
    content = _plain(_HOSTNAME_QUERY, "FAKE-HOST.example\r\n",
                     termination="exited", exit_code=0, name=None)
    assert content == "이 PC의 이름은 FAKE-HOST.example입니다."


@pytest.mark.parametrize("output", ["", "   \r\n", "\r\n", "first\r\nsecond\r\n", "first\r\n\r\n"])
def test_unexpected_hostname_output_keeps_original_shape(output):
    content = _plain(_HOSTNAME_QUERY, output, termination="exited", exit_code=0)
    _assert_raw(content, _HOSTNAME_QUERY, output)


def test_database_files_are_one_per_line():
    output = "C:\\Data\\orders.db\r\nC:\\Data\\archive.sqlite\r\n"
    content = _plain(_DATABASE_SEARCH_QUERY, output, termination="exited", exit_code=0)
    assert content == (
        "C드라이브에서 찾은 데이터베이스 파일\n"
        "C:\\Data\\orders.db\nC:\\Data\\archive.sqlite"
    )


def test_database_with_no_files_says_it_found_none():
    for output in ("", "\r\n"):
        content = _plain(_DATABASE_SEARCH_QUERY, output)
        assert content == "C드라이브에서 데이터베이스 파일을 찾지 못했습니다."


def test_fifty_database_files_add_the_more_notice():
    paths = [f"C:\\Data\\db\\file-{index:02d}.db" for index in range(50)]
    content = _plain(_DATABASE_SEARCH_QUERY, "\r\n".join(paths) + "\r\n")
    assert content == (
        "C드라이브에서 찾은 데이터베이스 파일\n"
        + "\n".join(paths) + "\n더 있을 수 있습니다"
    )
    fewer = _plain(_DATABASE_SEARCH_QUERY, "\r\n".join(paths[:49]) + "\r\n")
    assert fewer == "C드라이브에서 찾은 데이터베이스 파일\n" + "\n".join(paths[:49])


@pytest.mark.parametrize("output", [
    "Get-ChildItem : Access to the path is denied.\r\n",
    '{"error":"denied"}\r\n',
])
def test_unexpected_database_output_keeps_original_shape(output):
    content = _plain(_DATABASE_SEARCH_QUERY, output, termination="exited", exit_code=0)
    _assert_raw(content, _DATABASE_SEARCH_QUERY, output)


@pytest.mark.parametrize(("command", "output", "termination", "exit_code"), [
    ("hostname", "FAKE-HOST\r\n", "exited", 0),
    (_DRIVE_LIST_QUERY + " | Out-String", DRIVE_OUTPUT, "no_exit_code", None),
    ("Get-ChildItem C:\\Data", "C:\\Data\\a.db\r\n", "exited", 0),
])
def test_backtick_or_other_commands_keep_the_raw_answer(
    command, output, termination, exit_code,
):
    content = _plain(command, output, termination=termination, exit_code=exit_code)
    _assert_raw(content, command, output)


@pytest.mark.parametrize("extra", [
    {"tool_call_ref": "call-model-1"},
    {"background": True},
    {"job_operation": {"op": "shell"}},
])
def test_model_or_connector_commands_keep_the_raw_answer(extra):
    dispatch = {
        "command_text": _HOSTNAME_QUERY, "_pc_display_name": FAKE_PC, **extra,
    }
    content = projection._command_result_content(
        dispatch, {"termination": "exited", "exit_code": 0}, "FAKE-HOST\r\n",
    )
    _assert_raw(content, _HOSTNAME_QUERY, "FAKE-HOST\r\n")


def test_user_mode_material_with_a_fixed_command_uses_plain_words():
    material = json.dumps({
        "shell": "powershell", "command": _DRIVE_LIST_QUERY, "cwd": None,
        "timeout_seconds": 0, "distro": None,
    }, separators=(",", ":"))
    assert _plain(material, DRIVE_OUTPUT) == EXPECTED_DRIVE_TWO


class FakeHistory:
    """Only the methods the result receipt and append boundary call."""

    def __init__(self, dispatch):
        self.dispatch = dispatch
        self.consumed = False
        self.appended = []
        self.originals = {}
        self.pinned = []
        self.finished = []
        self.message_ids = set()
        self.question = "내 PC 드라이브 목록 보여줘"
        self.run_row = {
            "run_id": self.dispatch["run_id"], "conversation_id": CONVERSATION_ID,
            "workspace_id": "ws-1", "status": "waiting", "action": "pc_command",
        }

    async def consume_oracle_mesh_dispatch(self, **kwargs):
        del kwargs
        if self.consumed:
            return None
        self.consumed = True
        return dict(self.dispatch)

    async def finish_oracle_mesh_dispatch(self, **kwargs):
        self.finished.append(kwargs)
        return True

    async def mark_oracle_mesh_store_failed(self, **kwargs):
        return True

    async def record_oracle_mesh_first_result(self, **kwargs):
        self.pinned.append(kwargs)
        return True

    async def store_oracle_mesh_original(self, **kwargs):
        raw = kwargs["raw"]
        data = raw.encode("utf-8") if isinstance(raw, str) else raw
        assert len(data) == kwargs["expected_bytes"]
        assert hashlib.sha256(data).hexdigest() == kwargs["expected_sha256"]
        self.originals[kwargs["dispatch_id"]] = data
        return "stored"

    async def get_claw_run(self, *args, **kwargs):
        del args, kwargs
        return dict(self.run_row)

    async def _chat_stream_turn(self, user_id, run_id):
        del user_id, run_id
        return None if self.question is None else {"conversation_id": CONVERSATION_ID, "content": self.question}

    async def append_local_task_result(self, **kwargs):
        message_id = kwargs.get("message_id")
        if message_id in self.message_ids:
            return False
        self.message_ids.add(message_id)
        self.appended.append(kwargs)
        return True

    async def seal_run_terminal(self, **kwargs):
        return True


class PairingStore:
    def __init__(self, links):
        self.links = links

    async def list_links(self, *, user_id):
        return [link for link in self.links if link["user_id"] == user_id]


class Request:
    def __init__(self, data, state):
        self.app = SimpleNamespace(state=state)
        raw = json.dumps(data).encode("utf-8")
        self.headers = {"content-type": "application/json",
                        "content-length": str(len(raw))}
        self._data = raw

    async def body(self):
        return self._data


def _link(name):
    return {"link_id": "link-fake", "user_id": OWNER, "mesh_node_id": DEVICE,
            "label": name, "state": "active"}


def _state(history, name=FAKE_PC):
    links = [] if name is None else [_link(name)]
    return SimpleNamespace(
        history_store=history,
        pc_device_pairing_store=PairingStore(links),
        oracle_mesh_return_source=SimpleNamespace(),
        control_plane_identity_authority=SimpleNamespace(),
        mesh_device_presence_store=None,
    )


def _patch_channel(monkeypatch):
    monkeypatch.setattr(routes, "_channel_source", lambda request: object())
    monkeypatch.setattr(routes, "_channel_proof", lambda request, source: True)
    monkeypatch.setattr(projection, "_channel_source", lambda request: object())
    monkeypatch.setattr(projection, "_channel_proof", lambda request, source: True)


def _request(history, wire, name=FAKE_PC):
    return Request(wire, _state(history, name))


def _channel(monkeypatch, command, output, *, termination="no_exit_code",
             exit_code=None, name=FAKE_PC):
    _patch_channel(monkeypatch)
    history = FakeHistory(_dispatch(command))
    request = _request(history, _wire(output, termination, exit_code), name)
    response = asyncio.run(routes.oracle_mesh_read_result(request))
    return response.status_code, json.loads(response.body), history


def _helper(monkeypatch, command, output, *, name=FAKE_PC):
    del monkeypatch
    history = FakeHistory(_dispatch(command))
    request = _request(history, _wire(output, "exited", 0), name)
    response = asyncio.run(result_routes.store_helper_result(
        SimpleNamespace(app=request.app), history, _wire(output, "exited", 0), None,
    ))
    return response.status_code, json.loads(response.body), history


def test_channel_helper_and_direct_projection_give_the_same_text(monkeypatch):
    dispatch = {**_dispatch(_DRIVE_LIST_QUERY), "_pc_display_name": FAKE_PC}
    wire = _wire(DRIVE_OUTPUT)
    allowed = projection._pc_natural_query_dispatch(
        dispatch, {"action": "pc_command"}, "내 PC 드라이브 목록 보여줘",
    )
    assert allowed["_pc_natural_answer_allowed"] is True
    direct = projection._command_result_content(allowed, wire, DRIVE_OUTPUT)
    resp, outcome = asyncio.run(projection._oracle_mesh_read_result_outcome(
        allowed, None, wire,
    ))
    assert resp is None and outcome["content"] == EXPECTED_DRIVE_TWO
    assert direct == EXPECTED_DRIVE_TWO
    status, _, channel = _channel(monkeypatch, _DRIVE_LIST_QUERY, DRIVE_OUTPUT)
    assert status == 200 and channel.appended[0]["content"] == EXPECTED_DRIVE_TWO
    status, _, helper = _helper(monkeypatch, _DRIVE_LIST_QUERY, DRIVE_OUTPUT)
    assert status == 200 and helper.appended[0]["content"] == EXPECTED_DRIVE_TWO


def test_the_verified_original_and_digest_stay_raw(monkeypatch):
    status, _, history = _channel(monkeypatch, _DRIVE_LIST_QUERY, DRIVE_OUTPUT)
    assert status == 200
    raw = DRIVE_OUTPUT.encode("utf-8")
    assert history.originals[DISPATCH_ID] == raw
    assert history.pinned[0]["content_sha256"] == hashlib.sha256(raw).hexdigest()
    assert history.pinned[0]["content_bytes"] == len(raw)
    assert history.appended[0]["content"] == EXPECTED_DRIVE_TWO


def test_a_duplicate_result_writes_one_answer(monkeypatch):
    _patch_channel(monkeypatch)
    history = FakeHistory(_dispatch(_DRIVE_LIST_QUERY))
    request = _request(history, _wire(DRIVE_OUTPUT))
    first = asyncio.run(routes.oracle_mesh_read_result(request))
    second = asyncio.run(routes.oracle_mesh_read_result(request))
    assert first.status_code == 200
    assert second.status_code == 409
    assert len(history.appended) == 1
    assert history.appended[0]["content"] == EXPECTED_DRIVE_TWO
    assert history.originals[DISPATCH_ID] == DRIVE_OUTPUT.encode("utf-8")


def test_an_explicit_backtick_command_keeps_raw_answer_in_the_route(monkeypatch):
    _patch_channel(monkeypatch)
    history = FakeHistory(_dispatch(_HOSTNAME_QUERY))
    history.question = "내 PC에서 `hostname.exe` 실행해줘"
    request = _request(history, _wire("FAKE-HOST\r\n", "exited", 0))
    response = asyncio.run(routes.oracle_mesh_read_result(request))
    assert response.status_code == 200
    content = history.appended[0]["content"]
    _assert_raw(content, _HOSTNAME_QUERY, "FAKE-HOST\r\n")
    assert "이 PC의 이름은" not in content


def test_a_bare_dispatch_without_a_chat_confirmation_keeps_raw_answer():
    dispatch = {"command_text": _HOSTNAME_QUERY, "_pc_display_name": FAKE_PC}
    content = projection._command_result_content(
        dispatch, {"termination": "exited", "exit_code": 0}, "FAKE-HOST.example\r\n",
    )
    _assert_raw(content, _HOSTNAME_QUERY, "FAKE-HOST.example\r\n")


def test_a_connector_run_keeps_raw_answer_even_for_a_json_fixed_command(monkeypatch):
    _patch_channel(monkeypatch)
    material = json.dumps({
        "shell": "powershell", "command": _HOSTNAME_QUERY, "cwd": None,
        "timeout_seconds": 0, "distro": None,
    }, separators=(",", ":"))
    history = FakeHistory(_dispatch(material))
    history.run_row["action"] = "pc_files_query"
    history.question = None
    request = _request(history, _wire("FAKE-HOST.example\r\n", "exited", 0))
    response = asyncio.run(routes.oracle_mesh_read_result(request))
    assert response.status_code == 200
    content = history.appended[0]["content"]
    _assert_raw(content, material, "FAKE-HOST.example\r\n")
    assert "이 PC의 이름은" not in content


def test_a_chat_run_with_an_unrelated_question_keeps_raw_answer(monkeypatch):
    _patch_channel(monkeypatch)
    history = FakeHistory(_dispatch(_HOSTNAME_QUERY))
    history.question = "안녕하세요"
    request = _request(history, _wire("FAKE-HOST.example\r\n", "exited", 0))
    response = asyncio.run(routes.oracle_mesh_read_result(request))
    assert response.status_code == 200
    content = history.appended[0]["content"]
    _assert_raw(content, _HOSTNAME_QUERY, "FAKE-HOST.example\r\n")


def test_a_chat_natural_hostname_question_uses_the_output(monkeypatch):
    _patch_channel(monkeypatch)
    history = FakeHistory(_dispatch(_HOSTNAME_QUERY))
    history.question = "내 PC hostname 알려줘"
    request = _request(history, _wire("FAKE-HOST.example\r\n", "exited", 0))
    response = asyncio.run(routes.oracle_mesh_read_result(request))
    assert response.status_code == 200
    assert history.appended[0]["content"] == "이 PC의 이름은 FAKE-HOST.example입니다."


def test_route_timeout_keeps_raw_answer(monkeypatch):
    status, _, history = _channel(
        monkeypatch, _DRIVE_LIST_QUERY, DRIVE_OUTPUT,
        termination="timed_out", exit_code=None,
    )
    assert status == 200
    content = history.appended[0]["content"]
    _assert_raw(content, _DRIVE_LIST_QUERY, DRIVE_OUTPUT)
    assert "종료 상태: 대기 시간 초과" in content
    assert "의 드라이브" not in content
