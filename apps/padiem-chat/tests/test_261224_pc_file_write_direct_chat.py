"""#9124 files level 3: Chat's half of direct file changes - switch off and on, refusals, the jobs door."""
from __future__ import annotations

import base64
import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import app.pc_file_exchange_routes as exchange  # noqa: E402
import _support.pc_device_pairing as pairing  # noqa: E402
from _support.pc_change_dispatch_261224 import ROOT_DIR, change  # noqa: E402
from _support.pc_file_exchange import _Request, _answer, _state  # noqa: E402
from _support.pc_helper_door_take import CANCEL, FILES, FILES_LEVEL_HEADER, Queue, take  # noqa: E402
from app import pc_file_write_direct as direct  # noqa: E402
from app.oracle_mesh_pc_write import _pc_backup_dir, _pc_write_command  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402

SWITCH = wire.WRITE_SWITCH_ENV
CHANGES = {
    "write": {"op": "write", "path": "하위/글.txt", "content": "가나다\r\n"},
    "append": {"op": "write", "path": "글.txt", "content": "끝", "append": True},
    "edit": {"op": "edit", "path": "글.txt", "old_text": "가", "new_text": "나", "replace_all": True},
    "mkdir": {"op": "mkdir", "path": "새/폴더"},
    "move": {"op": "move", "path": "하위/글.txt", "destination": "문서/옮긴 글.txt"},
    "delete": {"op": "delete", "path": "하위"},
}


@pytest.fixture()
def on(monkeypatch):
    monkeypatch.setenv(SWITCH, "on")


@pytest.fixture()
def off(monkeypatch):
    monkeypatch.delenv(SWITCH, raising=False)


# -- the engine's file lane -----------------------------------------------------------------------------
@pytest.mark.parametrize("name", sorted(CHANGES))
@pytest.mark.parametrize("admin", [True, False])
def test_the_header_is_the_only_difference_the_switch_makes(monkeypatch, name, admin):
    texts = {}
    for value in ("", "off", "ON", "on"):
        monkeypatch.setenv(SWITCH, value)
        status, captured = change(monkeypatch, admin=admin, **CHANGES[name])
        assert status == 200
        texts[value] = captured["command"]
    plain = texts["off"]
    assert plain == texts[""] and plain.startswith("$ErrorActionPreference = 'Stop'; $ok = $false")
    operation, data = direct.staged_write(texts["on"])
    assert texts["on"] == texts["ON"] == wire.file_op_header(operation) + plain
    assert operation["root"] == ROOT_DIR and operation["relative"] == CHANGES[name]["path"]
    assert operation.get("create_parents", False) is (admin and operation["op"] == "write")
    if operation["op"] == "write":
        assert base64.b64decode(data["content"]).decode("utf-8") == CHANGES[name]["content"]


@pytest.mark.parametrize("destination", ["../밖.txt", "안/새.txt.", "안 /새.txt", "E:/밖.txt", ""])
def test_a_move_out_of_the_folder_or_onto_a_name_windows_trims_is_refused(on, monkeypatch, destination):
    status, captured = change(monkeypatch, admin=False, **{**CHANGES["move"], "destination": destination})
    assert status == 422 and captured == {}


def test_the_headers_own_level_is_what_a_helper_must_say(on, monkeypatch):
    levels = {name: wire.op_level(direct.staged_write(change(monkeypatch, admin=False, **given)[1]["command"])[0])
              for name, given in CHANGES.items()}
    assert levels == {"write": 3, "append": 3, "edit": 3, "mkdir": 3, "move": 4, "delete": 4}


@pytest.mark.parametrize("path", ["../밖.txt", "안/../../밖.txt", "글.txt:몰래", "E:/밖.txt", "글.txt.", "글.txt ./안.txt",
                                  "폴더 /글.txt", "폴더./글.txt", "..."])
@pytest.mark.parametrize("name", ["write", "mkdir", "edit", "move", "delete"])
def test_a_path_that_leaves_the_folder_or_names_something_else_is_refused_before_any_command(
        on, monkeypatch, name, path):
    status, captured = change(monkeypatch, admin=False, **{**CHANGES[name], "path": path})
    assert status == 422 and captured == {}


def test_off_a_trailing_dot_is_what_it_always_was(off, monkeypatch):
    status, captured = change(monkeypatch, admin=False, **{**CHANGES["write"], "path": "글.txt."})
    assert status == 200 and captured["command"].startswith("$ErrorActionPreference")


@pytest.mark.parametrize("given", [{"root": "//server/share"}, {"relative": "NUL"}, {"relative": "안/com1.txt"},
                                   {"relative": ""}, {"content": "가" * 400_000}],
                         ids=["share", "device-name", "device-name-below", "the-folder-itself", "longer-than-one-answer"])
def test_what_a_header_cannot_say_stays_the_plain_command(on, given):
    root, relative = given.get("root", ROOT_DIR), given.get("relative", "글.txt")
    parts = dict(op="write", root=root, target=root + "/" + relative, relative=relative,
                 backup_dir=_pc_backup_dir(root, "2026-12-24"), append=False,
                 content_b64=base64.b64encode(given.get("content", "x").encode("utf-8")).decode("ascii"))
    assert direct.led_write_command(_pc_write_command, **parts) == _pc_write_command(**parts)


# -- the file panel --------------------------------------------------------------------------------------
def test_the_panels_save_carries_the_header_only_with_the_switch_on(monkeypatch):
    texts = []
    for value in ("off", "on"):
        monkeypatch.setenv(SWITCH, value)
        state, captured, link_id, _ = _state(monkeypatch)
        status, _body = _answer(pairing.run(exchange.pc_file_exchange_save(
            _Request(state, body={"path": "축사.txt", "content": "본문입니다", "link_id": link_id}))))
        assert status == 200
        texts.append(captured[0]["command"])
    operation, data = direct.staged_write(texts[1])
    assert texts[1] == wire.file_op_header(operation) + texts[0]
    assert base64.b64decode(data["content"]).decode("utf-8") == "본문입니다"
    state, captured, link_id, _ = _state(monkeypatch)
    status, _body = _answer(pairing.run(exchange.pc_file_exchange_save(
        _Request(state, body={"path": "축사.txt.", "content": "x", "link_id": link_id}))))
    assert status == 422 and captured == []


@pytest.mark.parametrize("name,call,body", [
    ("move", "pc_file_exchange_move", {"path": "글.txt", "destination": "하위/글.txt"}),
    ("delete", "pc_file_exchange_delete", {"path": "글.txt"})])
def test_the_panels_move_and_delete_carry_the_header_only_with_the_switch_on(monkeypatch, name, call, body):
    texts = []
    for value in ("off", "on"):
        monkeypatch.setenv(SWITCH, value)
        state, captured, link_id, _ = _state(monkeypatch)
        status, _body = _answer(pairing.run(getattr(exchange, call)(_Request(state, body={**body, "link_id": link_id}))))
        assert status == 200
        texts.append(captured[0]["command"])
    operation, data = direct.staged_write(texts[1])
    assert (operation["op"], data) == (name, {}) and texts[1] == wire.file_op_header(operation) + texts[0]


# -- chat attachments --------------------------------------------------------------------------------------
def _transfer(monkeypatch, body, path="첨부.bin"):
    import asyncio

    from app import mcp_pc_attachment as attachment

    staged = []

    async def dispatch(_request, *, command, **more):
        staged.append((command, more.get("job_operation")))
        return {"dispatch_id": "dsp_" + "a" * 32}, None

    monkeypatch.setattr(attachment, "_dispatch", dispatch)
    monkeypatch.setattr(attachment, "new_attachment_transfer_token", lambda: "0123456789abcdef")
    answer, failure = asyncio.run(attachment.queue_attachment_commands(
        None, run_id="run", device_id="device", trusted_owner=None, attachment_id="att", path=path,
        loaded={"body": body, "size": len(body), "sha256": hashlib.sha256(body).hexdigest()},
        target={"root": ROOT_DIR, "relative": path, "target_path": ROOT_DIR + "/" + path, "target": {}}))
    return staged, failure


def test_every_step_of_an_attachment_carries_its_header_only_with_the_switch_on(monkeypatch):
    body = bytes(range(256)) * 600
    monkeypatch.setenv(SWITCH, "off")
    plain, _ = _transfer(monkeypatch, body)
    monkeypatch.setenv(SWITCH, "on")
    led, _ = _transfer(monkeypatch, body)
    assert len(led) == len(plain) == 4
    joined = b""
    for (command, _job), (before, _same) in zip(led, plain):
        operation, data = direct.staged_write(command)
        assert command == wire.file_op_header(operation) + before and wire.op_level(operation) == 4
        if operation["op"] == "attachment_chunk":
            assert operation["offset"] == len(joined)
            joined += base64.b64decode(data["content"])
    assert joined == body and operation["op"] == "attachment_commit"
    assert (operation["bytes"], operation["sha256"]) == (len(body), hashlib.sha256(body).hexdigest())


def test_an_attachment_name_windows_would_trim_is_refused_with_the_switch_on(on, monkeypatch):
    staged, failure = _transfer(monkeypatch, b"x", path="첨부.bin.")
    assert staged == [] and failure["code"] == "pc_path_invalid"


# -- what a connected app is told ----------------------------------------------------------------------------
def test_the_delete_tool_says_recycle_bin_only_while_the_switch_is_on(monkeypatch):
    from types import SimpleNamespace

    from app.mcp_gateway_transport import _TOOL_LIST, _visible_tools

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=None)))
    listed = {}
    for value in ("", "off", "on"):
        monkeypatch.setenv(SWITCH, value)
        listed[value] = {tool["name"]: tool for tool in _visible_tools(request)}
    before = "기존 백업 절차를 거쳐 파일이나 폴더를 지웁니다(폴더는 휴지통으로). 사전 위임 밖이면 PADIEM에서 확인합니다."
    assert listed[""] == listed["off"] and listed["off"]["pc_delete"]["description"] == before
    assert next(tool for tool in _TOOL_LIST if tool["name"] == "pc_delete")["description"] == before
    assert "휴지통으로 보냅니다" in listed["on"]["pc_delete"]["description"]
    assert {name for name in listed["on"] if listed["on"][name] != listed["off"][name]} == {"pc_delete"}
    assert listed["on"]["pc_delete"]["inputSchema"] == listed["off"]["pc_delete"]["inputSchema"]


# -- the jobs door ----------------------------------------------------------------------------------------
def _staged(text="가나다"):
    raw = text.encode("utf-8")
    parts = dict(op="write", root=ROOT_DIR, target=ROOT_DIR + "/글.txt", relative="글.txt",
                 backup_dir=_pc_backup_dir(ROOT_DIR, "2026-12-24"), append=False,
                 content_b64=base64.b64encode(raw).decode("ascii"))
    return direct.staged_write(direct.led_write_command(_pc_write_command, **parts))


THIRD = {**FILES, FILES_LEVEL_HEADER: "3"}


def test_a_change_leaves_the_door_with_its_bytes_and_without_the_command(on):
    operation, data = _staged()
    queue = Queue({"file_op": operation, "file_data": data, "read_only": False, "command_text": "$left = 'over'"})
    status, answer = take(None, THIRD, queue, **{SWITCH: "on"})
    assert status == 200
    assert (answer["job"]["file_op"], answer["job"]["file_data"], answer["job"]["command_text"]) == (
        operation, data, None)
    assert queue.calls[0][1]["files_opt_in"] is True and queue.calls[0][1]["files_level"] == 3


def test_the_longest_change_the_header_allows_fits_the_answer_the_helper_reads(on):
    text = "가" * 240_000
    while True:                                              # the last length that still gets a header
        try:
            operation, data = _staged(text)
            break
        except TypeError:
            text = text[1000:]
    queue = Queue({"file_op": operation, "file_data": data, "read_only": False, "command_text": None})
    status, answer = take(None, THIRD, queue, **{SWITCH: "on"})
    assert status == 200 and len(str(answer).encode("utf-8")) < wire.READ_LENGTH_MAX
    assert len(text.encode("utf-8")) > 700_000


@pytest.mark.parametrize("switches,headers", [
    ({SWITCH: "off"}, THIRD), ({}, THIRD), ({SWITCH: "on"}, {**FILES, FILES_LEVEL_HEADER: "2"}), ({SWITCH: "on"}, FILES),
    ({SWITCH: "on"}, CANCEL), ({SWITCH: "on"}, {FILES_LEVEL_HEADER: "3", "X-Padiem-Device-Files": "1"}),
], ids=["switch-off", "switch-missing", "level-two", "no-level", "no-files-word", "no-stop-read"])
def test_without_the_switch_and_the_third_level_no_change_is_asked_for_or_given(on, switches, headers):
    operation, data = _staged()
    queue = Queue({"file_op": operation, "file_data": data, "read_only": False})
    _status, answer = take("on", headers, queue, **switches)
    assert "file_op" not in answer["job"] and "file_data" not in answer["job"]
    assert queue.calls[0][1].get("files_level") != 3


def test_a_level_four_change_is_not_given_to_a_level_three_helper(on):
    parts = dict(op="delete", root=ROOT_DIR, target=ROOT_DIR + "/글.txt", relative="글.txt",
                 backup_dir=_pc_backup_dir(ROOT_DIR, "2026-12-24"))
    operation, data = direct.staged_write(direct.led_write_command(_pc_write_command, **parts))
    for level, given in (("3", False), ("4", True), ("5", True), ("6", True), ("7", False)):
        queue = Queue({"file_op": operation, "file_data": data, "read_only": False})
        _status, answer = take("on", {**FILES, FILES_LEVEL_HEADER: level}, queue, **{SWITCH: "on"})
        assert (answer["job"].get("file_op") == operation) is given


@pytest.mark.parametrize("data", [None, {}, {"content": base64.b64encode("다른 글".encode("utf-8")).decode("ascii")}])
def test_a_change_whose_bytes_are_not_the_ones_it_names_is_no_job(on, data):
    status, answer = take(None, THIRD, Queue({"file_op": _staged()[0], "file_data": data, "read_only": False}),
                          **{SWITCH: "on"})
    assert status == 404 and "job" not in answer
