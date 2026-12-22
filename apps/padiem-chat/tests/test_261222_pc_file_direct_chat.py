"""#9124 files: Chat's half of the file lane's direct path (first slice), switch off and on.

Off, the three places that build a file command give back exactly the command they always did.
On, each carries one header that says the same thing in the helper's terms and nothing else
changes; operations the header cannot say (documents, shares) never carry one. The jobs door passes a helper's "I run file reads" and a read's
operation on only with its own switch, and drops anything that is not a checked operation.
"""
from __future__ import annotations

import asyncio
import base64
import json
import secrets
import sys
import time
from pathlib import Path

import httpx
import pytest
from starlette.applications import Starlette

sys.path.insert(0, str(Path(__file__).parent))

import app.pc_file_exchange_routes as exchange  # noqa: E402
import _support.pc_device_pairing as pairing  # noqa: E402
from _support.pc_file_exchange import QUARTERLY, _Request, _answer, _state  # noqa: E402
from app import claw_pc_read_command as read_command  # noqa: E402
from app.claw_pc_read_command import (  # noqa: E402
    PC_READ_CHUNK_MAX_BYTES, PC_READ_OFFSET_MAX, pc_read_chunk_command,
)
from app.direct_door import DirectDoorMiddleware  # noqa: E402
from app.oracle_mesh_pc_paths import PC_FILES_LIST_PAGE_SIZE, PC_FILES_MAX_PATH_CHARS  # noqa: E402
from app.oracle_mesh_pc_read import _pc_files_command  # noqa: E402
from app.oracle_mesh_pc_walk import list_pc_page  # noqa: E402
from app.pc_file_direct import files_switch_on, list_header, read_chunk_header  # noqa: E402
from app.pc_helper_jobs import (  # noqa: E402
    BROWSER_OPT_IN_HEADER, FILES_LEVEL_HEADER, FILES_OPT_IN_HEADER, PC_HELPER_JOBS_TAKE_PATH,
    install_pc_helper_jobs,
)
from app.pc_helper_update_routes import is_control_command  # noqa: E402
from app.pc_share_timeout import share_command_prefix  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS  # noqa: E402

SWITCH = wire.SWITCH_ENV
ROOT_DIR = "D:/문서"


@pytest.fixture()
def on(monkeypatch):
    monkeypatch.setenv(SWITCH, "on")


@pytest.fixture()
def off(monkeypatch):
    monkeypatch.delenv(SWITCH, raising=False)


def _page(root=ROOT_DIR, relative="하위", **payload):
    return list_pc_page(payload=payload, root=root, relative=relative, limits=MEMBER_LIMITS,
                        owner="owner", device="device", request_ref="ref")


def _legacy_page(root=ROOT_DIR, relative="하위", offset=0):
    return share_command_prefix([root]) + _pc_files_command(
        op="list", root=root, relative=relative, depth=1, offset=offset, limits=MEMBER_LIMITS)


# -- the header itself ----------------------------------------------------------------------
OP = {"v": 1, "op": "read_chunk", "root": ROOT_DIR, "relative": "a/b.txt", "offset": 7, "length": 100}


def test_a_header_round_trips_only_when_it_is_exactly_what_the_server_builds():
    header = wire.file_op_header(OP)
    assert header.startswith("<#padiem-file-op:v1:") and header.endswith("#>")
    assert "\n" not in header and "#" not in header[len("<#"):-len("#>")]
    assert wire.decode_file_op(header + "$ErrorActionPreference='SilentlyContinue'") == OP
    token = header[len(wire.HEADER_OPEN):-len(wire.HEADER_CLOSE)]
    # The same operation spelled any other way is not the server's header.
    loose = base64.urlsafe_b64encode(json.dumps(OP, ensure_ascii=True).encode()).decode()
    reordered = base64.urlsafe_b64encode(json.dumps(OP, separators=(",", ":")).encode()).decode()
    for other in (loose, reordered, token[:-2], token + "A", token.replace("e", "f", 1)):
        assert wire.decode_file_op(wire.HEADER_OPEN + other + wire.HEADER_CLOSE) is None
    assert wire.decode_file_op(" " + header) is None and wire.decode_file_op("x" + header) is None
    assert wire.decode_file_op(wire.HEADER_OPEN + token) is None          # never closed
    assert wire.decode_file_op(wire.HEADER_OPEN + "A" * 200_000 + wire.HEADER_CLOSE) is None
    assert wire.decode_file_op(None) is None and wire.decode_file_op(b"<#padiem") is None


@pytest.mark.parametrize("change", [
    {"relative": "a/../b"}, {"relative": "/a"}, {"relative": "a//b"}, {"relative": "a:b"},
    {"relative": "a\\b"}, {"relative": ".. "}, {"relative": "a."}, {"relative": "a*"}, {"relative": ""},
    {"root": "//srv/share"}, {"root": "relative"}, {"root": "D:/a/.."}, {"root": "D:/a/"},
    {"offset": -1}, {"offset": True}, {"offset": 1 << 41}, {"length": 0}, {"length": True},
    {"length": 1_000_001}, {"op": "write"}, {"v": 2}, {"extra": 1},
])
def test_the_builder_refuses_what_the_header_cannot_say(change):
    with pytest.raises(ValueError):
        wire.file_op_header({**OP, **change})


def test_the_header_limits_are_the_ones_the_server_commands_hold():
    assert wire.READ_LENGTH_MAX == PC_READ_CHUNK_MAX_BYTES
    assert wire.OFFSET_MAX == PC_READ_OFFSET_MAX
    assert wire.PATH_CHARS_MAX == PC_FILES_MAX_PATH_CHARS
    assert wire.LIST_PAGE_ROWS_MAX == 2000
    _pc_files_command(op="list", root=ROOT_DIR, relative="", page_size=wire.LIST_PAGE_ROWS_MAX)
    with pytest.raises(ValueError):
        _pc_files_command(op="list", root=ROOT_DIR, relative="", page_size=wire.LIST_PAGE_ROWS_MAX + 1)
    assert pc_read_chunk_command(root=ROOT_DIR, relative="a.txt", offset=0, length=wire.READ_LENGTH_MAX)
    with pytest.raises(ValueError):
        pc_read_chunk_command(root=ROOT_DIR, relative="a.txt", offset=0, length=wire.READ_LENGTH_MAX + 1)


def test_the_comparison_spelling_of_a_folder_ignores_slashes_trailing_slash_and_ascii_case():
    assert wire.root_key("D:\\Docs\\") == wire.root_key("d:/DOCS") == "d:/docs"
    assert wire.root_key("D:/문서") != wire.root_key("D:/문서/하위")


# -- the switch is off: the commands are the commands they always were --------------------------
def test_switch_values_other_than_on_are_off(monkeypatch):
    for value in ("", "off", "ON-ish", "1", "true", "yes"):
        monkeypatch.setenv(SWITCH, value)
        assert files_switch_on() is False
    monkeypatch.setenv(SWITCH, " On ")
    assert files_switch_on() is True


def test_off_the_list_command_is_the_legacy_command_byte_for_byte(off):
    assert _page() == _legacy_page()
    assert _page(offset=100) == _legacy_page(offset=100)
    assert not _page().startswith(wire.HEADER_OPEN)
    assert list_header(root=ROOT_DIR, relative="", offset=0, page_size=50) == ""
    assert read_chunk_header(root=ROOT_DIR, relative="a", offset=0, length=5) == ""


def test_off_the_read_command_is_the_legacy_command_byte_for_byte(off, monkeypatch):
    produced = pc_read_chunk_command(root=ROOT_DIR, relative="a/b.txt", offset=7, length=100)
    monkeypatch.setattr(read_command, "read_chunk_header", lambda **fields: "")
    assert produced == pc_read_chunk_command(root=ROOT_DIR, relative="a/b.txt", offset=7, length=100)
    assert not produced.startswith(wire.HEADER_OPEN)


# -- the switch is on: one header in front, nothing else changed ----------------------------------
def test_on_a_folder_page_carries_its_header_and_the_legacy_command_after_it(on):
    command = _page(offset=100)
    operation = wire.decode_file_op(command)
    assert operation == {"v": 1, "op": "list", "root": ROOT_DIR, "relative": "하위", "offset": 100,
                         "page_size": PC_FILES_LIST_PAGE_SIZE}
    assert command == wire.file_op_header(operation) + _legacy_page(offset=100)


def test_on_a_text_range_carries_its_header_and_the_legacy_command_after_it(on, monkeypatch):
    command = pc_read_chunk_command(root=ROOT_DIR, relative="a/b.txt", offset=7, length=100)
    assert wire.decode_file_op(command) == OP
    monkeypatch.setattr(read_command, "read_chunk_header", lambda **fields: "")
    assert command == wire.file_op_header(OP) + pc_read_chunk_command(
        root=ROOT_DIR, relative="a/b.txt", offset=7, length=100)


def test_the_header_does_not_change_how_the_server_judges_the_command(on):
    plain = _legacy_page()
    assert is_control_command(_page()) is is_control_command(plain) is False


@pytest.mark.parametrize("make", [
    lambda: _page(root="//server/share", relative=""),                    # a network share
    lambda: _page(root="D:/문서/../x"),                                    # not a clean folder
    lambda: pc_read_chunk_command(root=ROOT_DIR, relative="a.docx", offset=0, length=10),
    lambda: pc_read_chunk_command(root=ROOT_DIR, relative="a.pdf", page=1, page_count=1),
    lambda: pc_read_chunk_command(root=ROOT_DIR, relative="a.xlsx", xlsx_list=True),
    lambda: pc_read_chunk_command(root="//server/share", relative="a.txt", offset=0, length=10),
], ids=["share", "dirty-root", "office", "pdf", "xlsx-list", "share-read"])
def test_on_what_a_header_cannot_say_stays_a_plain_command(on, make):
    assert not make().startswith(wire.HEADER_OPEN)


# -- the file panel's folder listing -------------------------------------------------------------
def _browse(monkeypatch, body):
    state, captured, link_id, _ = _state(monkeypatch)
    status, answer = _answer(pairing.run(exchange.pc_file_exchange_browse(
        _Request(state, body={"link_id": link_id, **body}))))
    return status, answer, captured


def test_off_the_panel_listing_is_the_legacy_command(off, monkeypatch):
    status, _answer_body, captured = _browse(monkeypatch, {"path": "."})
    assert status == 200 and not captured[0]["command"].startswith(wire.HEADER_OPEN)


def test_on_the_panel_listing_carries_the_approved_folder_the_server_chose(on, monkeypatch):
    status, _answer_body, captured = _browse(monkeypatch, {"path": "."})
    assert status == 200
    operation = wire.decode_file_op(captured[0]["command"])
    assert operation["op"] == "list" and operation["root"] == QUARTERLY and operation["relative"] == ""
    assert operation["offset"] == 0 and operation["page_size"] == exchange._page_size()


def test_on_the_panel_listing_of_a_subfolder_names_it_relative_to_the_approved_folder(on, monkeypatch):
    _, _, captured = _browse(monkeypatch, {"path": "하위/깊은", "cursor": "50"})
    operation = wire.decode_file_op(captured[0]["command"])
    assert (operation["root"], operation["relative"], operation["offset"]) == (QUARTERLY, "하위/깊은", 50)


def test_on_a_name_filter_says_the_name_it_filters_by(on, monkeypatch):
    _, _, captured = _browse(monkeypatch, {"path": "하위", "filter": "견적", "cursor": "50"})
    command = captured[0]["command"]
    operation = wire.decode_file_op(command)
    assert operation == {"v": 1, "op": "list_named", "root": QUARTERLY, "relative": "하위", "offset": 50,
                         "page_size": exchange._page_size(), "term": "견적"}
    monkeypatch.setenv(SWITCH, "off")
    _, _, plain = _browse(monkeypatch, {"path": "하위", "filter": "견적", "cursor": "50"})
    assert command == wire.file_op_header(operation) + plain[0]["command"]
    assert not plain[0]["command"].startswith(wire.HEADER_OPEN)


def test_a_path_outside_the_approved_folder_never_gets_a_header(on, monkeypatch):
    status, answer, captured = _browse(monkeypatch, {"path": "../밖"})
    assert status == 422 and captured == []                                # refused before any command exists
    status, _, captured = _browse(monkeypatch, {"path": "D:/다른폴더"})
    assert status == 422 and captured == []


def test_another_accounts_link_gets_no_command_with_the_switch_on(on, monkeypatch):
    state, captured, link_id, _ = _state(monkeypatch, uid="usr_" + "b" * 32)
    status, answer = _answer(pairing.run(exchange.pc_file_exchange_browse(
        _Request(state, body={"link_id": link_id, "path": "."}))))
    assert status == 404 and answer["error"]["code"] == "pc_link_not_found" and captured == []


# -- the jobs door ---------------------------------------------------------------------------------
FILE_OP = {"v": 1, "op": "list", "root": ROOT_DIR, "relative": "", "offset": 0, "page_size": 50}


class Queue:
    def __init__(self, job_extra):
        self.calls, self.job_extra = [], job_extra

    async def call(self, name, **arguments):
        self.calls.append((name, arguments))
        job = {"dispatch_id": "dsp_" + "a" * 32, "attempt": 1, "lease_until": int(time.time()) + 60,
               "kind": "command", "command_text": wire.file_op_header(FILE_OP) + "Get-ChildItem",
               "operation": None, "read_only": True, "expires_at": "2099-01-01T00:00:00Z",
               **self.job_extra}
        return {"outcome": "taken", "job": job, "server_time": int(time.time())}


def _take(files_switch, headers, queue):
    app = Starlette(routes=[])
    app.state.pc_helper_door_enabled = True
    app.state.queue_client = queue
    assert install_pc_helper_jobs(app, {"MESH_QUEUE_PC_HELPER_JOBS": "on",
                                        **({"MESH_QUEUE_PC_HELPER_FILES": files_switch} if files_switch else {})})
    door = DirectDoorMiddleware(app, port=9443, doors={"door.invalid": {PC_HELPER_JOBS_TAKE_PATH}})
    body = json.dumps({"node": "node//helper-direct-alpha"}).encode()
    sent = {"X-Padiem-Device-Public-Key": secrets.token_hex(32), "X-Padiem-Device-Time": str(int(time.time())),
            "X-Padiem-Device-Nonce": secrets.token_hex(16), "X-Padiem-Device-Proof": secrets.token_hex(64),
            "Content-Type": "application/json", "CF-Connecting-IP": "203.0.113.7", **headers}

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=door, client=("127.0.0.1", 443)),
                                     base_url="https://door.invalid:9443") as http:
            return await http.post(PC_HELPER_JOBS_TAKE_PATH, headers=sent, content=body)

    answer = asyncio.run(run())
    return answer.status_code, answer.json()


CANCEL = {"X-Padiem-Device-Cancel": "1"}
FILES = {**CANCEL, FILES_OPT_IN_HEADER: "1"}


def test_the_door_passes_the_files_opt_in_and_the_operation_only_with_its_switch_on():
    queue = Queue({"file_op": FILE_OP})
    status, answer = _take("on", FILES, queue)
    assert status == 200 and answer["job"]["file_op"] == FILE_OP
    assert queue.calls[0][1]["files_opt_in"] is True and queue.calls[0][1]["cancel_opt_in"] is True


@pytest.mark.parametrize("switch,headers", [
    ("off", FILES), (None, FILES), ("on", CANCEL), ("on", {FILES_OPT_IN_HEADER: "1"}),
    ("on", {**CANCEL, FILES_OPT_IN_HEADER: "0"}), ("on", {**CANCEL, FILES_OPT_IN_HEADER: "true"}),
], ids=["switch-off", "switch-missing", "no-opt-in", "no-stop-opt-in", "opt-in-zero", "opt-in-true"])
def test_without_both_the_switch_and_the_helpers_own_word_nothing_about_files_is_passed(switch, headers):
    queue = Queue({"file_op": FILE_OP})
    status, answer = _take(switch, headers, queue)
    assert status == 200 and "file_op" not in answer["job"]
    assert "files_opt_in" not in queue.calls[0][1]


@pytest.mark.parametrize("bad", [
    {**FILE_OP, "relative": ".."}, {**FILE_OP, "op": "write"}, {**FILE_OP, "root": "//srv/share"},
    {**FILE_OP, "extra": 1}, "list", None, [], {},
])
def test_an_operation_the_queue_sends_that_is_not_a_checked_one_is_dropped(bad):
    status, answer = _take("on", FILES, Queue({"file_op": bad}))
    assert status == 200 and "file_op" not in answer["job"]


def test_a_browser_helper_without_the_files_word_gets_no_file_operation():
    status, answer = _take("on", {**CANCEL, BROWSER_OPT_IN_HEADER: "1"}, Queue({"file_op": FILE_OP}))
    assert status == 200 and "file_op" not in answer["job"]


# -- the level: a helper of the first slice is told apart from one that runs the second -----------------
DEEP_OP = {"v": 1, "op": "list_deep", "root": ROOT_DIR, "relative": "", "depth": 2, "max_rows": 200}


@pytest.mark.parametrize("said,level,given", [
    ({FILES_LEVEL_HEADER: "2"}, 2, True), ({}, None, False), ({FILES_LEVEL_HEADER: "1"}, None, False),
    ({FILES_LEVEL_HEADER: "3"}, None, False), ({FILES_LEVEL_HEADER: "two"}, None, False),
])
def test_a_second_slice_read_is_passed_only_to_a_helper_that_says_the_second_level(said, level, given):
    queue = Queue({"file_op": DEEP_OP})
    status, answer = _take("on", {**FILES, **said}, queue)
    assert status == 200 and (answer["job"].get("file_op") == DEEP_OP) is given
    assert queue.calls[0][1].get("files_level") == level


def test_the_level_alone_says_nothing_without_the_files_word_or_the_switch():
    for switch, headers in (("on", CANCEL), ("off", FILES), (None, FILES)):
        queue = Queue({"file_op": DEEP_OP})
        _, answer = _take(switch, {**headers, FILES_LEVEL_HEADER: "2"}, queue)
        assert "file_op" not in answer["job"] and "files_level" not in queue.calls[0][1]
