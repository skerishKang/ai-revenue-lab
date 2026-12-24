"""#9124 files, second slice: the header Chat puts before a search, a deep listing or a line read.

Off, each command is the one it always was. On, it is that same command behind one header. A search
goes on in the lane that began it, and what the header cannot say (a search inside files, a share,
a folder that is not approved) never carries one.
"""
from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from app import claw_pc_read_command as read_command  # noqa: E402
from app import oracle_mesh_pc_walk as walk  # noqa: E402
from app.claw_pc_read_command import pc_read_chunk_command  # noqa: E402
from app.pc_file_direct import find_header  # noqa: E402
from app.pc_helper_update_routes import is_control_command  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS  # noqa: E402

ROOT_DIR, SECOND_DIR = "D:/문서", "E:/사진"
ONE = [{"label": "문서", "path": ROOT_DIR}]
TWO = [*ONE, {"label": "사진", "path": SECOND_DIR}]
SHARE = [{"label": "공유", "path": "//server/share"}]
OLD = "3f2b8c1d9a704e5fb6c7d8e9f0a1b2c3"                      # what a PowerShell GUID looks like


@pytest.fixture()
def on(monkeypatch):
    monkeypatch.setenv(wire.SWITCH_ENV, "on")


def _search(roots=ONE, limits=MEMBER_LIMITS, mode="name", query="견적", owner="owner", approved=None, **payload):
    return walk.search_pc_page(
        payload=payload, roots=roots, query=query, mode=mode, limits=limits, owner=owner, device="device",
        legacy_device="old-device", request_ref="ref", approved=approved)


def _deep(limits=MEMBER_LIMITS, root=ROOT_DIR, relative="하위", owner="owner", **payload):
    return walk.list_pc_page(payload={"depth": 2, **payload}, root=root, relative=relative, limits=limits,
                             owner=owner, device="device", request_ref="ref")


def _lines(root=ROOT_DIR, relative="a/b.txt"):
    return pc_read_chunk_command(root=root, relative=relative, start_line=5, line_count=20)


def _helper_cursor(command, visited=7):
    operation = wire.decode_file_op(command)
    digits = "%08x0000f%08x32abcd" % (visited, 1_900_000_000) + operation["binding"][:5]
    return ("walk_" if operation["op"] == "walk" else "") + digits


MAKES = {
    "member-search": (_search, "search_page"),
    "member-two-folders": (lambda: _search(TWO), "walk"),
    "admin-search": (lambda: _search(limits=ADMIN_LIMITS), "walk"),
    "admin-two-folders": (lambda: _search(TWO, ADMIN_LIMITS), "walk"),
    "member-deep-list": (_deep, "list_deep"),
    "admin-deep-list": (lambda: _deep(ADMIN_LIMITS), "walk"),
    "lines": (_lines, "read_lines"),
}


@pytest.mark.parametrize("name", MAKES)
def test_off_is_the_old_command_and_on_is_the_same_command_behind_one_header(monkeypatch, name):
    make, op = MAKES[name]
    with monkeypatch.context() as bare:                       # the builders alone, no header function at all
        for module, names in ((walk, ("list_deep_header", "search_page_header", "walk_header", "list_header")),
                              (read_command, ("read_lines_header",))):
            for each in names:
                bare.setattr(module, each, lambda **fields: "")
        old = make()
    for value in (None, "off", "1", "true"):
        monkeypatch.delenv(wire.SWITCH_ENV, raising=False)
        if value is not None:
            monkeypatch.setenv(wire.SWITCH_ENV, value)
        assert make() == old and wire.HEADER_OPEN not in old
    monkeypatch.setenv(wire.SWITCH_ENV, "on")
    command = make()
    operation = wire.decode_file_op(command)
    assert operation["op"] == op and wire.op_level(operation) == 2
    assert command == wire.file_op_header(operation) + old
    assert is_control_command(command) is is_control_command(old) is False


# -- what the header says is what the command says --------------------------------------------------
def test_a_members_search_says_the_same_folder_words_and_limits_as_its_command(on):
    operation = wire.decode_file_op(_search(page_size=9))
    assert (operation["root"], operation["relative"], operation["query"]) == (ROOT_DIR, "", "견적")
    assert (operation["page_size"], operation["cursor"], operation["cancel"]) == (9, None, False)
    assert operation["page_scan_cap"] == MEMBER_LIMITS.search_page_scan_cap
    assert operation["total_scan_cap"] == MEMBER_LIMITS.search_total_scan_cap
    assert operation["max_results"] == MEMBER_LIMITS.search_max_results
    assert operation["page_ms"] == MEMBER_LIMITS.search_page_seconds * 1000
    assert operation["session_ms"] == MEMBER_LIMITS.search_session_seconds * 1000


def test_a_walk_says_the_limits_of_the_grade_that_asked(on):
    member, admin = (wire.decode_file_op(_search(TWO, limits)) for limits in (MEMBER_LIMITS, ADMIN_LIMITS))
    assert [part["root"] for part in member["roots"]] == [ROOT_DIR, SECOND_DIR]
    assert [part["label"] for part in member["roots"]] == ["문서", "사진"]
    assert member["max_results"] == MEMBER_LIMITS.search_max_results
    assert member["session_ms"] == MEMBER_LIMITS.search_session_seconds * 1000
    assert admin["max_results"] is admin["total_scan_cap"] is admin["session_ms"] is None
    changed = replace(MEMBER_LIMITS, search_max_results=11)
    assert wire.decode_file_op(_search(TWO, changed))["max_results"] == 11


def test_a_search_below_an_approved_folder_names_the_approved_folder_and_the_rest(on):
    below = [{"label": "문서", "path": ROOT_DIR + "/하위/깊은"}]
    for limits in (MEMBER_LIMITS, ADMIN_LIMITS):
        operation = wire.decode_file_op(_search(below, limits, approved=TWO))
        part = operation if operation["op"] == "search_page" else operation["roots"][0]
        assert (part["root"], part["relative"]) == (ROOT_DIR, "하위/깊은")


@pytest.mark.parametrize("path", ["D:/문서2", "D:/문", "F:/다른", "D:/"])
@pytest.mark.parametrize("limits", [MEMBER_LIMITS, ADMIN_LIMITS], ids=["member", "admin"])
def test_a_folder_outside_every_approved_one_gets_no_header(on, path, limits):
    assert wire.HEADER_OPEN not in _search([{"label": "x", "path": path}], limits, approved=ONE)
    assert wire.HEADER_OPEN not in _search([*ONE, {"label": "x", "path": path}], limits, approved=ONE)


@pytest.mark.parametrize("make", [
    lambda: _search(SHARE, mode="content"), lambda: _search(SHARE, ADMIN_LIMITS, mode="content"),
    lambda: find_header(roots=SHARE, folder=None, term="견적"), lambda: _search(SHARE), lambda: _search(SHARE, ADMIN_LIMITS),
    lambda: _search([*ONE, *SHARE], ADMIN_LIMITS), lambda: _deep(root="//server/share"),
    lambda: _deep(ADMIN_LIMITS, root="//server/share"), lambda: _lines(root="//server/share"),
], ids=["share-content", "admin-share-content", "share-find", "share", "admin-share", "mixed-share", "deep-share",
        "admin-deep-share", "lines-share"])
def test_a_share_never_carries_a_header(on, make):
    assert wire.HEADER_OPEN not in make()


@pytest.mark.parametrize("roots,limits,word", [
    (ONE, MEMBER_LIMITS, "search_content"), (TWO, MEMBER_LIMITS, "walk_content"), (ONE, ADMIN_LIMITS, "walk_content")])
def test_a_search_inside_files_says_its_own_operation_and_size_bound(on, monkeypatch, roots, limits, word):
    command = _search(roots, limits, mode="content")
    operation, by_name = wire.decode_file_op(command), wire.decode_file_op(_search(roots, limits))
    assert operation["op"] == word and wire.op_level(operation) == 6
    assert operation["content_max_bytes"] == limits.search_max_content_file_bytes
    assert operation["binding"] != by_name["binding"]             # a cursor of one never goes on in the other
    monkeypatch.delenv(wire.SWITCH_ENV)
    assert command == wire.file_op_header(operation) + _search(roots, limits, mode="content")


def test_the_panels_search_names_the_approved_folders_first_and_then_one_place_below_them(on, monkeypatch):
    first, below = (wire.decode_file_op(find_header(roots=TWO, folder=folder, term="견적*"))
                    for folder in (None, ROOT_DIR + "/하위/깊은"))
    assert first["roots"] == [{"root": ROOT_DIR, "relative": ""}, {"root": SECOND_DIR, "relative": ""}]
    assert (first["deep"], below["deep"], below["term"]) == (False, True, "견적*")
    assert below["roots"] == [{"root": ROOT_DIR, "relative": "하위/깊은"}]
    assert find_header(roots=TWO, folder="F:/다른", term="견적") == ""
    monkeypatch.delenv(wire.SWITCH_ENV)
    assert find_header(roots=TWO, folder=None, term="견적") == ""


# -- a search goes on where it began -------------------------------------------------------------------
SEARCHES = pytest.mark.parametrize("roots,limits,prefix", [
    (ONE, MEMBER_LIMITS, ""), (TWO, MEMBER_LIMITS, "walk_"), (ONE, ADMIN_LIMITS, "walk_"),
], ids=["member", "member-two", "admin"])


@SEARCHES
def test_a_page_after_a_helpers_page_may_go_to_a_helper_again(on, roots, limits, prefix):
    cursor = _helper_cursor(_search(roots, limits))
    assert cursor.startswith(prefix)
    for cancel in (False, True):
        operation = wire.decode_file_op(_search(roots, limits, cursor=cursor, cancel=cancel))
        assert operation["cursor"] == cursor and operation["cancel"] is cancel


@SEARCHES
def test_a_page_after_the_old_commands_page_stays_with_the_old_command(on, monkeypatch, roots, limits, prefix):
    for cancel in (False, True):
        command = _search(roots, limits, cursor=prefix + OLD, cancel=cancel)
        assert wire.HEADER_OPEN not in command
        monkeypatch.setenv(wire.SWITCH_ENV, "off")
        assert command == _search(roots, limits, cursor=prefix + OLD, cancel=cancel)
        monkeypatch.setenv(wire.SWITCH_ENV, "on")


@SEARCHES
def test_the_old_commands_cursor_is_told_apart_even_when_its_last_digits_happen_to_match(on, roots, limits, prefix):
    ending = _helper_cursor(_search(roots, limits))[-5:]
    assert wire.HEADER_OPEN not in _search(roots, limits, cursor=prefix + OLD[:-5] + ending)


@SEARCHES
def test_a_helpers_cursor_of_another_search_or_another_person_gets_no_header(on, roots, limits, prefix):
    cursor = _helper_cursor(_search(roots, limits))
    assert wire.HEADER_OPEN not in _search(roots, limits, query="다른 말", cursor=cursor)
    assert wire.HEADER_OPEN not in _search(roots, limits, owner="somebody", cursor=cursor)


def test_a_deep_listing_goes_on_in_its_own_lane_too(on):
    cursor = _helper_cursor(_deep(ADMIN_LIMITS))
    assert wire.decode_file_op(_deep(ADMIN_LIMITS, cursor=cursor))["cursor"] == cursor
    assert wire.HEADER_OPEN not in _deep(ADMIN_LIMITS, cursor="walk_" + OLD)
    assert wire.HEADER_OPEN not in _deep(ADMIN_LIMITS, relative="딴곳", cursor=cursor)
