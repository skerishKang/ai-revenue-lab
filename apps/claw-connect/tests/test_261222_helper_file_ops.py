"""#9124 files: the helper's own file reads (first slice) - what it prints, what it refuses.

Real temporary folders and real files (Korean names, BOMs, a junction and a symbolic link where
the platform lets this test make one). No server, no PC and no secret is touched.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parents[1]
for _path in (str(APP), str(ROOT / "packages" / "padiem-ai-core")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from claw_connect import helper_direct_jobs as direct  # noqa: E402
from claw_connect import helper_file_ops as ops  # noqa: E402
from claw_connect import helper_file_wire as mine  # noqa: E402
from claw_connect.helper_door_client import DoorAnswer  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402


def _op(root, relative, op="list", **more):
    base = {"v": 1, "op": op, "root": str(root).replace("\\", "/"), "relative": relative, "offset": 0}
    base.update({"page_size": 50} if op == "list" else {"length": 1000})
    base.update(more)
    return base


def _run(op, **options):
    return json.loads(ops.run_file_op(op, **options).decode("utf-8"))


@pytest.fixture()
def tree(tmp_path):
    root = tmp_path / "승인 폴더"
    (root / "하위" / "깊은").mkdir(parents=True)
    (root / "하위" / "가나다.txt").write_bytes("안녕하세요 PADIEM\n두번째 줄".encode("utf-8"))
    (root / "b.txt").write_bytes(b"\xef\xbb\xbfhello bom")
    (root / "utf16.txt").write_bytes("유니코드 텍스트".encode("utf-16"))
    (root / "utf16be.txt").write_bytes(b"\xfe\xff" + "유니코드".encode("utf-16-be"))
    (root / "bin.dat").write_bytes(b"ab\x00cd")
    (root / "empty.txt").write_bytes(b"")
    (root / "Zeta.txt").write_text("z", encoding="utf-8")
    (root / "alpha.txt").write_text("a", encoding="utf-8")
    (root / "outside-name").mkdir()
    (tmp_path / "밖").mkdir()
    (tmp_path / "밖" / "secret.txt").write_text("밖의 비밀", encoding="utf-8")
    return root


# -- list -----------------------------------------------------------------------------------
def test_a_folder_page_lists_folders_first_then_names_without_regard_to_case(tree):
    page = _run(_op(tree, ""))
    names = [item["Name"] for item in page["items"]]
    assert names[:3] == ["outside-name", "하위", "alpha.txt"] or names[:2] == ["outside-name", "하위"]
    assert names[2:] == sorted(names[2:], key=lambda name: name.casefold())
    assert set(page) == {"offset", "total", "has_more", "target_is_file", "items"}
    folder = next(item for item in page["items"] if item["Name"] == "하위")
    assert folder["PSIsContainer"] is True and folder["Length"] is None
    entry = next(item for item in page["items"] if item["Name"] == "b.txt")
    assert entry["Length"] == 12 and entry["PSIsContainer"] is False
    assert set(entry) == {"Name", "Length", "Modified", "PSIsContainer"}
    assert entry["Modified"].endswith("Z") and "T" in entry["Modified"]


def test_paging_covers_every_entry_once_and_says_when_it_is_the_last_page(tree):
    seen, offset = [], 0
    while True:
        page = _run(_op(tree, "", offset=offset, page_size=3))
        seen += [item["Name"] for item in page["items"]]
        assert page["offset"] == offset and page["total"] == len(os.listdir(tree))
        if not page["has_more"]:
            break
        offset += 3
    assert sorted(seen) == sorted(os.listdir(tree)) and len(seen) == len(set(seen))


def test_korean_folder_and_file_names_come_back_as_they_are(tree):
    page = _run(_op(tree, "하위"))
    assert [item["Name"] for item in page["items"]] == ["깊은", "가나다.txt"]


def test_a_missing_folder_and_a_file_target_answer_like_the_powershell_command(tree):
    assert _run(_op(tree, "없는폴더")) == {"error": "path_not_found"}
    one = _run(_op(tree, "하위/가나다.txt"))
    assert one["target_is_file"] is True and one["total"] == 1
    assert one["items"][0]["Name"] == "가나다.txt"


# -- read_chunk -----------------------------------------------------------------------------
def test_a_text_file_is_read_in_ranges_cut_on_character_boundaries(tree):
    big = tree / "긴글.txt"
    text = "가나다라마바사 PADIEM 한글 문장 입니다.\n" * 400
    big.write_bytes(text.encode("utf-8"))
    collected, offset = [], 0
    while True:
        part = _run(_op(tree, "긴글.txt", "read_chunk", offset=offset, length=1000))
        assert part["ok"] is True and part["unit"] == "bytes"
        assert part["size_bytes"] == big.stat().st_size and part["offset"] == offset
        collected.append(part["text"])
        assert part["next_offset"] == offset + part["length_bytes"]
        if part["eof"]:
            break
        offset = part["next_offset"]
    assert "".join(collected) == text


def test_the_first_range_of_a_small_file_is_the_whole_file(tree):
    part = _run(_op(tree, "하위/가나다.txt", "read_chunk"))
    assert part["text"] == "안녕하세요 PADIEM\n두번째 줄" and part["eof"] is True
    assert part["length_bytes"] == part["size_bytes"] == part["next_offset"]


def test_a_utf8_bom_is_dropped_and_utf16_files_are_decoded_by_their_bom(tree):
    assert _run(_op(tree, "b.txt", "read_chunk"))["text"] == "hello bom"
    little = _run(_op(tree, "utf16.txt", "read_chunk"))
    assert little["text"] == "유니코드 텍스트" and little["encoding"] == "utf-16-le"
    big = _run(_op(tree, "utf16be.txt", "read_chunk"))
    assert big["text"] == "유니코드" and big["encoding"] == "utf-16-be"
    odd = _run(_op(tree, "utf16.txt", "read_chunk", offset=3))
    assert odd["error"] == "utf16_offset_unaligned"


def test_binary_empty_and_out_of_range_files_get_the_same_closed_answers(tree):
    assert _run(_op(tree, "bin.dat", "read_chunk")) == {
        "ok": False, "error": "binary_text_rejected", "size_bytes": 5}
    empty = _run(_op(tree, "empty.txt", "read_chunk"))
    assert empty["ok"] is True and empty["text"] == "" and empty["eof"] is True
    assert _run(_op(tree, "Zeta.txt", "read_chunk", offset=99)) == {
        "ok": False, "error": "offset_out_of_range", "size_bytes": 1}
    assert _run(_op(tree, "하위", "read_chunk")) == {"ok": False, "error": "not_a_file"}
    assert _run(_op(tree, "nothing.txt", "read_chunk")) == {"ok": False, "error": "not_a_file"}


# -- confinement ------------------------------------------------------------------------------
@pytest.mark.parametrize("relative", [
    "../밖/secret.txt", "하위/../../밖/secret.txt", "..", ".", "하위/./가나다.txt", "하위//가나다.txt",
    "/하위", "하위/", "C:/Windows/win.ini", "하위/가나다.txt:stream", "a*b", "a?b", "하위\\가나다.txt",
    ".. ", "하위/.. /x", "name.", "name ", "...", "하위\x00", "하위\n",
])
def test_a_path_that_leaves_or_disguises_the_folder_is_refused_before_any_file_call(tree, relative):
    for kind in ("list", "read_chunk"):
        with pytest.raises(ops.FileOpRefused) as refused:
            ops.run_file_op(_op(tree, relative, kind))
        assert refused.value.code == "file_op_invalid"


@pytest.mark.parametrize("root", ["//server/share", "\\\\server\\share", "relative/dir", "", "D:/a/../b",
                                  "D:\n", "C:/x/*", "/etc"])
def test_a_folder_that_is_not_a_local_drive_path_is_refused(root):
    with pytest.raises(ops.FileOpRefused):
        ops.run_file_op({"v": 1, "op": "list", "root": root, "relative": "", "offset": 0, "page_size": 5})


@pytest.mark.parametrize("change", [{"v": 2}, {"op": "write"}, {"extra": 1}, {"offset": -1},
                                    {"offset": True}, {"page_size": 0}, {"page_size": 2001}])
def test_a_malformed_operation_is_refused(tree, change):
    op = {**_op(tree, ""), **change}
    with pytest.raises(ops.FileOpRefused):
        ops.run_file_op(op)


def test_a_missing_key_and_a_long_length_are_refused(tree):
    op = _op(tree, "b.txt", "read_chunk")
    del op["length"]
    with pytest.raises(ops.FileOpRefused):
        ops.run_file_op(op)
    with pytest.raises(ops.FileOpRefused):
        ops.run_file_op(_op(tree, "b.txt", "read_chunk", length=1_000_001))


def _make_symlink(link, target) -> bool:
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        return False
    return True


def _make_junction(link, target) -> bool:
    if sys.platform != "win32":
        return False
    done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                          capture_output=True)
    return done.returncode == 0


def _remove_junction(link) -> None:
    if os.path.lexists(link):
        os.rmdir(link)


@pytest.mark.parametrize("maker", [_make_symlink, _make_junction], ids=["symlink", "junction"])
def test_a_link_between_the_folder_and_the_target_is_refused_for_both_reads(tree, tmp_path, maker):
    link = tree / "shortcut"
    if not maker(link, tmp_path / "밖"):
        pytest.skip("this platform or account cannot make this kind of link")
    try:
        listing = _run(_op(tree, "shortcut"))
        assert listing == {"error": ops.LINK_MESSAGE_LIST}
        inside = _run(_op(tree, "shortcut/secret.txt", "read_chunk"))
        assert inside["ok"] is False and inside["error"] == "link_refused"
        assert "밖의 비밀" not in json.dumps(inside, ensure_ascii=False)
        deeper = _run(_op(tree, "shortcut/없음/x.txt", "read_chunk"))
        assert deeper["error"] == "link_refused"
    finally:
        _remove_junction(link)


def test_a_resolved_path_outside_the_folder_is_not_inside_it(tree, tmp_path):
    assert ops._inside(str(tree / "하위"), str(tree)) is True
    assert ops._inside(str(tmp_path / "밖"), str(tree)) is False
    assert ops._inside(str(tree) + "-sibling", str(tree)) is False


def test_the_system_account_and_the_system_profile_are_recognised():
    assert ops.running_as_system({"USERNAME": "SYSTEM"}) is True
    assert ops.running_as_system({"USERNAME": "PC-07$"}) is True
    assert ops.running_as_system({"USERNAME": "홍길동",
                                  "USERPROFILE": "C:\\Windows\\System32\\config\\systemprofile"}) is True
    assert ops.running_as_system({"USERNAME": "홍길동", "USERPROFILE": "C:\\Users\\홍길동"}) is False


@pytest.mark.skipif(sys.platform != "win32", reason="the system-account refusal is a Windows rule")
def test_a_read_in_the_system_account_is_refused_before_anything_is_opened(tree):
    with pytest.raises(ops.FileOpRefused) as refused:
        ops.run_file_op(_op(tree, ""), env={"USERNAME": "SYSTEM"})
    assert refused.value.code == "file_op_not_user_session"


# -- stop, deadline and the frames ---------------------------------------------------------------
class Sink:
    def __init__(self, stop=None):
        self.frames, self.stop = [], stop or threading.Event()

    def send(self, frame):
        self.frames.append(frame)
        return True


def test_a_finished_read_is_started_then_stdout_then_ok_with_exit_code_zero(tree):
    sink = Sink()
    ops.serve_file_op(_op(tree, "하위/가나다.txt", "read_chunk"), sink)
    assert [frame["status"] for frame in sink.frames] == ["started", "stdout", "ok"]
    body = json.loads(base64.b64decode(sink.frames[1]["data_b64"]).decode("utf-8"))
    assert body["text"] == "안녕하세요 PADIEM\n두번째 줄"
    assert sink.frames[2]["exit_code"] == 0


def test_a_stop_signal_ends_the_read_as_cancelled_and_prints_nothing(tree):
    stop = threading.Event()
    stop.set()
    sink = Sink(stop)
    ops.serve_file_op(_op(tree, ""), sink)
    assert [frame["status"] for frame in sink.frames] == ["started", "cancelled"]


def test_a_read_that_runs_past_its_deadline_ends_as_an_error_with_a_closed_word(tree):
    ticks = iter(range(0, 10_000, ops.FILE_OP_DEADLINE_SECONDS + 1))
    with pytest.raises(ops.FileOpRefused) as refused:
        ops.run_file_op(_op(tree, ""), clock=lambda: next(ticks))
    assert refused.value.code == "file_op_timed_out"


def test_an_invalid_operation_in_the_sink_is_an_error_frame_not_a_crash(tree):
    sink = Sink()
    ops.serve_file_op({"v": 1, "op": "write"}, sink)
    assert [frame["status"] for frame in sink.frames] == ["started", "error"]
    assert base64.b64decode(sink.frames[1]["stderr_b64"]) == b"file_op_invalid"


# -- the wire is a copy of the server's -----------------------------------------------------------
CORPUS = [
    {"v": 1, "op": "list", "root": "D:/문서", "relative": "", "offset": 0, "page_size": 50},
    {"v": 1, "op": "list", "root": "D:", "relative": "a/b", "offset": 100, "page_size": 2000},
    {"v": 1, "op": "list", "root": "D:/문서", "relative": "a", "offset": 0, "page_size": 2001},
    {"v": 1, "op": "read_chunk", "root": "D:\\문서", "relative": "a.txt", "offset": 0, "length": 1_000_000},
    {"v": 1, "op": "read_chunk", "root": "D:/문서", "relative": "", "offset": 0, "length": 5},
    {"v": 1, "op": "read_chunk", "root": "D:/문서", "relative": "a.txt", "offset": 1 << 40, "length": 1},
    {"v": 1, "op": "read_chunk", "root": "D:/문서", "relative": "a.txt", "offset": (1 << 40) + 1, "length": 1},
    {"v": 1, "op": "read_chunk", "root": "//srv/share", "relative": "a.txt", "offset": 0, "length": 5},
    {"v": 1, "op": "read_chunk", "root": "D:/문서", "relative": "a/../b", "offset": 0, "length": 5},
    {"v": 1, "op": "read_chunk", "root": "D:/문서", "relative": "a. /b", "offset": 0, "length": 5},
    {"v": True, "op": "list", "root": "D:", "relative": "", "offset": 0, "page_size": 5},
    {"v": 1, "op": "list", "root": "D:", "relative": "", "offset": False, "page_size": 5},
    {"v": 1, "op": "delete", "root": "D:", "relative": "a", "offset": 0, "length": 5},
    "list", None, [], {},
]


@pytest.mark.parametrize("operation", CORPUS, ids=[str(index) for index in range(len(CORPUS))])
def test_the_helper_and_the_server_judge_every_operation_the_same_way(operation):
    assert ops.checked_op(operation) == wire.checked_file_op(operation)


def test_the_helper_and_the_server_hold_the_same_limits():
    for name in ("LIST_PAGE_ROWS_MAX", "READ_LENGTH_MAX", "OFFSET_MAX", "PATH_CHARS_MAX", "ROOT_CHARS_MAX"):
        assert getattr(mine, name) == getattr(wire, name), name


def test_the_helper_runs_what_the_server_header_carries(tree):
    header = wire.file_op_header(_op(tree, "하위"))
    carried = wire.decode_file_op(header + "$ErrorActionPreference='SilentlyContinue'")
    assert [item["Name"] for item in _run(carried)["items"]] == ["깊은", "가나다.txt"]


# -- the direct helper hands such a job to this code and nothing else ------------------------------
JOB = {"dispatch_id": "dsp_" + "a" * 32, "attempt": 1, "lease_until": 2_000_000_000, "kind": "command",
       "command_text": "<#padiem-file-op:v1:x#>Get-ChildItem", "operation": None, "read_only": True,
       "expires_at": "2099-01-01T00:00:00Z"}


def test_file_request_needs_a_read_only_command_with_a_checked_operation(tree):
    op = _op(tree, "")
    assert ops.file_request({**JOB, "file_op": op}) == op
    assert ops.file_request({**JOB, "file_op": op, "read_only": False}) is None
    assert ops.file_request({**JOB, "file_op": op, "kind": "read"}) is None
    assert ops.file_request({**JOB, "file_op": {**op, "relative": ".."}}) is None
    assert ops.file_request({**JOB}) is None


class FakeDoor:
    def now(self):
        return 1_900_000_000

    def learn(self, answer, server_time=None):
        pass


def _taker(job, *, files):
    sent = {}

    def take_post(path, headers, body):
        sent["headers"] = headers
        return DoorAnswer(200, {}, json.dumps({"ok": True, "job": job, "server_time": 1_900_000_000}).encode())

    key = SimpleNamespace(public_hex="a" * 64, node="node//x", sign=lambda message: b"s" * 64)
    jobs = direct.JobsDoor(door=FakeDoor(), key=key, take_post=take_post, report_post=None, files=files)
    return jobs, sent


def test_a_helper_that_runs_file_reads_says_so_and_takes_a_job_that_carries_one(tree):
    job = {**JOB, "file_op": _op(tree, ""), "cancel_poll_url": "https://chat.invalid/c", "cancel_token": "b" * 64}
    jobs, sent = _taker(job, files=True)
    assert jobs.take()[0] == "job"
    assert sent["headers"][direct.FILES_OPT_IN_HEADER] == "1"
    plain, sent = _taker(job, files=False)
    assert plain.take()[0] == "refused"          # a helper that did not say it must not be handed one
    assert direct.FILES_OPT_IN_HEADER not in sent["headers"]


def _helper(file_execute):
    helper = direct.DirectHelper(door=FakeDoor(), jobs=SimpleNamespace(), secret=b"s" * 32, limit=1,
                                 execute=lambda request, sink: None, file_execute=file_execute)
    launched = []
    helper._launch = launched.append
    return helper, launched


def test_a_file_job_goes_to_the_file_runner_and_never_to_the_shell_runner(tree):
    runner = lambda request, sink: None  # noqa: E731
    helper, launched = _helper(runner)
    helper._start({**JOB, "file_op": _op(tree, "")}, threading.Event())
    (run,) = launched
    assert run._execute is runner and run._request == _op(tree, "")
    assert run.dispatch_id == JOB["dispatch_id"]


def test_a_file_job_this_helper_cannot_run_is_refused_and_not_started_as_a_shell(tree):
    for runner, job in ((None, {**JOB, "file_op": _op(tree, "")}),
                        (lambda request, sink: None, {**JOB, "file_op": _op(tree, "..")})):
        helper, launched = _helper(runner)
        helper._start(job, threading.Event())
        (run,) = launched
        assert run._execute is direct._refuse and run._request is None


def test_a_folder_whose_listing_is_refused_is_access_denied_but_its_record_still_says_folder(tree, monkeypatch):
    real = os.scandir

    def refused(path):
        if os.path.basename(str(path)) == "하위":
            raise PermissionError(13, "denied")
        return real(path)

    monkeypatch.setattr(ops.os, "scandir", refused)
    with pytest.raises(ops.FileOpRefused) as answer:
        ops.run_file_op(_op(tree, "하위"))
    assert answer.value.code == "access_denied"
    assert _run(_op(tree, "하위", "read_chunk")) == {"ok": False, "error": "not_a_file"}
    assert "하위" in [item["Name"] for item in _run(_op(tree, ""))["items"]]


def test_a_file_this_user_may_not_open_is_access_denied_not_missing(tree, monkeypatch):
    real = open

    def guarded(path, *args, **kwargs):
        if str(path).endswith("가나다.txt"):
            raise PermissionError(13, "denied")
        return real(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", guarded)
    with pytest.raises(ops.FileOpRefused) as answer:
        ops.run_file_op(_op(tree, "하위/가나다.txt", "read_chunk"))
    assert answer.value.code == "access_denied"
