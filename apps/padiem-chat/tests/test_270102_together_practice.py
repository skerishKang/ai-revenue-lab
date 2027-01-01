"""Practice scenarios across the combined PC read/write/plan branches.

Runs the real Chat and Engine paths with a fake scripted model and a fake PC
whose folder is a temporary local directory.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import time
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from openpyxl import Workbook, load_workbook

from _support import external_ai_rig as external
from _support import queue_backed_command_store as stores
from _support.pc_change_rig import Changing, DESK, DONE, FOLDER, only_linked
from _support.engine_over_loopback import DRIVES
from _support.pc_tool_lanes import event
from app.chat_pc_drive import CHAT_PC_DRIVE_COMMAND
from app.oracle_mesh_dispatch import _command_intent_target
from app import oracle_mesh_result_routes as result_routes
from app import oracle_mesh_read_return_routes as return_routes

pytestmark = pytest.mark.no_model


def _listing(disk):
    items = [{"Name": path.name, "Length": path.stat().st_size if path.is_file() else None,
              "Modified": "2026-12-01T00:00:00.0000000Z", "PSIsContainer": path.is_dir()}
             for path in sorted(disk.iterdir())]
    return json.dumps({"offset": 0, "total": len(items), "has_more": False,
                       "target_is_file": False, "items": items})


def _local(disk, raw):
    normalized = raw.replace("\\", "/")
    roots = (str(disk).replace("\\", "/").rstrip("/"), "C:/disk")
    for root in roots:
        if normalized.lower() == root.lower():
            return disk
        if normalized.lower().startswith(root.lower() + "/"):
            return disk / normalized[len(root) + 1:]
    return disk / Path(normalized).name


def _run_fast(command, disk):
    op_match = re.search(r"\$op = '(\w+)'", command)
    if op_match is None:
        return _listing(disk), 0
    op = op_match[1]

    def given(name):
        found = re.search(r"\$%s = [^;]*?FromBase64String\('([^']*)'\)" % name, command)
        return base64.b64decode(found[1]) if found else None

    target = given("target").decode()
    source = _local(disk, target)
    backup = None
    if op in ("write", "edit"):
        source.parent.mkdir(parents=True, exist_ok=True)
    if op == "write":
        added = given("payload")
        old = source.read_bytes() if source.is_file() else b""
        source.write_bytes(old + added if "append" in command and old else added)
        backup = str(source) + ".bak" if old else None
    elif op == "edit":
        old_bytes = source.read_bytes()
        backup = str(source) + ".bak"
        source.write_bytes(old_bytes.replace(given("oldText"), given("newText")))
    elif op == "move":
        destination = given("destination").decode()
        target = destination
        dest = _local(disk, destination)
        dest.parent.mkdir(parents=True, exist_ok=True)
        backup = str(source) if source.is_file() else None
        source.rename(dest)
        source = dest
    elif op == "mkdir":
        source.mkdir(parents=True, exist_ok=True)
        backup = None
    else:
        raw = source.read_bytes() if source.is_file() else None
        backup = str(source) + ".bak" if raw is not None else None
        source.unlink()
    raw = source.read_bytes() if source.is_file() and op != "delete" else None
    digest = hashlib.sha256(raw).hexdigest() if raw is not None and op in ("write", "edit") else None
    account = {
        "ok": True, "op": op, "reason": None, "target": target, "backup": backup,
        "bytes": len(raw or b""),
        "verification": {
            "version": 1, "status": "observed",
            "source_exists": op not in ("move", "delete"),
            "target_exists": op != "delete",
            "target_is_file": raw is not None,
            "target_bytes": None if raw is None else len(raw),
            "target_sha256": digest,
            "backup_exists": True if backup else None,
            "backup_is_file": True if backup else None,
            **({"edit_verified": True} if op == "edit" else {}),
            **({"backup_is_dir": False} if op == "delete" else {}),
        },
        **({"kind": "file"} if op == "delete" else {}),
        **({"line_start": 1, "line_end": 1, "before_context": "", "after_context": raw.decode(),
            "replacement_count": 1, "truncated": False, "newline_converted": False,
            "edit_expected_sha256": digest} if op == "edit" and raw is not None else {}),
    }
    return "PADIEM_PC_ACCOUNT=" + base64.b64encode(json.dumps(account).encode()).decode(), 0


class _BinaryRequest:
    def __init__(self, state, headers, frame):
        self.app = SimpleNamespace(state=state)
        self.headers = headers
        self._frame = frame

    async def body(self):
        return self._frame


class TogetherPc(Changing):
    def __init__(self, monkeypatch, tmp_path, change, steps):
        super().__init__(monkeypatch, tmp_path, change, steps)
        self.pc_errors = []
        only_linked(self)

    async def _pc(self):
        while True:
            row = self.db.execute(
                "SELECT * FROM oracle_mesh_dispatch WHERE state='pending' AND nonce_sha256 IS NULL"
            ).fetchone()
            if row is not None:
                nonce = "nonce-" + row["dispatch_id"]
                claimed = await self.store.claim_oracle_mesh_dispatch(
                    dispatch_id=row["dispatch_id"],
                    nonce_sha256=hashlib.sha256(nonce.encode()).hexdigest(),
                )
                assert claimed
                if row["kind"] == "read":
                    path = _local(self.disk, str(row["file_path"]))
                    raw = path.read_bytes()
                    digest = hashlib.sha256(raw).hexdigest()
                    office = path.suffix.lower() in {".docx", ".xlsx", ".pdf", ".hwpx"}
                    self.saved.append("READ " + str(row["file_path"]))
                    if office:
                        header = {
                            "dispatch_id": row["dispatch_id"], "nonce": nonce,
                            "node_ref": row["node_ref"], "termination": "exited", "exit_code": 0,
                            "content_utf8": "", "content_sha256": digest, "content_bytes": len(raw),
                            "content_blob_sha256": digest, "content_blob_bytes": len(raw),
                            "content_blob_media_type": "application/octet-stream",
                        }
                        hb = json.dumps(header, ensure_ascii=False).encode("utf-8")
                        frame = len(hb).to_bytes(4, "big") + hb + raw
                        sent = await result_routes.oracle_mesh_read_result(_BinaryRequest(
                            self.chat.state,
                            {
                                "content-type": "application/octet-stream",
                                "content-length": str(len(frame)),
                                return_routes.ORACLE_MESH_CHANNEL_HEADER: stores.SECRET,
                            },
                            frame,
                        ))
                    else:
                        text = raw.decode("utf-8")
                        sent = await result_routes.oracle_mesh_read_result(stores.Request({
                            "dispatch_id": row["dispatch_id"], "nonce": nonce,
                            "node_ref": row["node_ref"], "termination": "exited", "exit_code": 0,
                            "content_utf8": text, "content_sha256": digest, "content_bytes": len(raw),
                        }, self.chat.state, secret=stores.SECRET))
                else:
                    self.saved.append(row["command_text"])
                    if row["command_text"] == CHAT_PC_DRIVE_COMMAND:
                        output, code = DRIVES, None
                    else:
                        output, code = await asyncio.to_thread(_run_fast, row["command_text"], self.disk)
                    raw = output.encode("utf-8")
                    sent = await result_routes.oracle_mesh_read_result(stores.Request({
                        "dispatch_id": row["dispatch_id"], "nonce": nonce,
                        "node_ref": row["node_ref"],
                        "termination": "no_exit_code" if code is None else "exited", "exit_code": code,
                        "content_utf8": output, "content_sha256": hashlib.sha256(raw).hexdigest(),
                        "content_bytes": len(raw),
                    }, self.chat.state, secret=stores.SECRET))
                if sent.status_code != 200:
                    self.pc_errors.append((row["kind"], sent.status_code, sent.body.decode("utf-8", "replace")))
                    raise AssertionError(self.pc_errors[-1])
            await asyncio.sleep(0.01)


def _call(name):
    return event(tool_call=SimpleNamespace(name=name, arguments={}))


def _card(text):
    return '```a2ui\n{"card":"confirm","text":%s}\n```' % json.dumps(text, ensure_ascii=False)


def _docx(path, lines):
    paragraphs = "".join(
        "<w:p><w:r><w:t>%s</w:t></w:r></w:p>" % line for line in lines
    )
    xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>%s</w:body></w:document>" % paragraphs
    )
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml)
    path.write_bytes(output.getvalue())


def _xlsx(path, rows):
    book = Workbook()
    sheet = book.active
    sheet.title = "견적"
    for row in rows:
        sheet.append(row)
    book.save(path)
    book.close()


def _tool(tool_id, plan, **arguments):
    return {"plan": plan, "action": "tool", "tool_id": tool_id, "arguments": arguments}


def test_connected_pc_question_reads_the_drives(monkeypatch, tmp_path):
    """A PC the member paired answers "is my PC connected?" with its drives."""
    answer = "연결돼 있고 D 드라이브가 보입니다."
    steps = [_tool("claw.pc.query_drives", "query_drives"), {"action": "complete", "answer": answer}]
    pc = TogetherPc(monkeypatch, tmp_path, "mkdir", steps)

    async def stream_text_auto(_messages, *, tools=(), **_options):
        if "query_drives" in [tool.name for tool in tools]:
            yield _call("query_drives")
            return
        yield event(delta_content=pc.text)
        yield event(done=True)

    pc.model.stream_text_auto = stream_text_auto

    async def scene():
        async with pc.running():
            return await pc.ask("내 PC 연결돼 있어?")

    said, last = asyncio.run(asyncio.wait_for(scene(), 60))
    assert CHAT_PC_DRIVE_COMMAND in pc.saved, (said, last, pc.prompts[-1:])
    assert said == answer and last.get("turn_status") == "complete", (said, last)


def test_quotes_to_vendor_totals_workbook(monkeypatch, tmp_path):
    """가) write turn from the start -> read five files -> confirm card -> yes -> save xlsx."""
    names = ["견적서1.docx", "견적서2.docx", "견적서3.xlsx", "견적서4.xlsx", "견적서5.txt"]
    table = (
        "| 업체 | 합계 |\n"
        "| --- | ---: |\n"
        "| 가나상사 | 200,000 |\n"
        "| 다라물산 | 300,000 |\n"
        "| 마바상회 | 310,000 |\n"
    )
    steps = [_tool("claw.pc.list_files", "files_write", path=".")]
    for name in names:
        steps.append(_tool("claw.pc.read_file", "files_write", path="보고서/" + name))
    save = _tool("claw.pc.write_file", "files_write", path="보고서/견적서_합계.xlsx", content=table)
    steps += [save, save, {"action": "complete", "answer": "엑셀 파일로 저장했습니다."}]

    pc = TogetherPc(monkeypatch, tmp_path, "write", steps)
    for entry in pc.chat.state.pc_device_pairing_store.links:
        entry["roots"] = [root for root in entry["roots"] if root.get("label") == "보고서"]
    (pc.disk / "메모.txt").unlink()
    _docx(pc.disk / names[0], ["업체: 가나상사", "금액: 120000"])
    _docx(pc.disk / names[1], ["업체: 다라물산", "금액: 250000"])
    _xlsx(pc.disk / names[2], [["업체", "가나상사"], ["금액", 80000]])
    _xlsx(pc.disk / names[3], [["업체", "마바상회"], ["금액", 310000]])
    (pc.disk / names[4]).write_text("업체: 다라물산\n금액: 50000\n", encoding="utf-8")

    offered = []
    pressed = []

    async def stream_text_auto(messages, *, tools=(), tool_choice=None, **_options):
        offered.append([tool.name for tool in tools])
        pressed.append(tool_choice == "required")
        last_user = next((m.get("content") for m in reversed(messages) if m.get("role") == "user"), "")
        # The request asks for a saved file, so the real first model opens the turn for writing.
        chosen = "files_write"
        if chosen in offered[-1]:
            yield _call(chosen)
            return
        yield event(delta_content=pc.text)
        yield event(done=True)

    pc.model.stream_text_auto = stream_text_auto
    request = "이 폴더의 견적서 5개를 읽어서 업체별 합계가 나오는 엑셀로 만들어 같은 폴더에 저장해 줘"

    async def scene():
        async with pc.running():
            started = time.monotonic()
            first, first_last = await pc.ask(request)
            if pc.pc_errors:
                raise AssertionError(pc.pc_errors)
            second, last = await pc.ask("네", first_last["conversation_id"])
            elapsed = time.monotonic() - started
            return first, first_last, second, last, elapsed

    first, first_last, second, last, elapsed = asyncio.run(
        asyncio.wait_for(scene(), 180)
    )
    print("QUOTES", pc.members_words(), round(elapsed, 2), len(pc.prompts), len(pc.saved))
    assert last.get("turn_status") == "complete", (first, first_last, second, last)
    raw = (pc.disk / "견적서_합계.xlsx").read_bytes()
    book = load_workbook(BytesIO(raw), data_only=True)
    try:
        values = [[cell.value for cell in row] for row in book["표1"].iter_rows()]
    finally:
        book.close()
    assert values == [
        ["업체", "합계"],
        ["가나상사", 200000],
        ["다라물산", 300000],
        ["마바상회", 310000],
    ]
    assert pc.members_words() == [request, "네"]
    assert len([line for line in pc.saved if line.startswith("READ ")]) == 5, pc.saved
    assert "저장할까요?" in first and "견적서_합계.xlsx" in first, first


def _kind_files():
    groups = [
        ("문서", ["안내%d.docx" % n for n in range(1, 5)]),
        ("엑셀", ["표%d.xlsx" % n for n in range(1, 5)]),
        ("텍스트", ["메모%d.txt" % n for n in range(1, 9)]),
        ("이미지", ["그림%d.png" % n for n in range(1, 5)]),
    ]
    return groups


def _seed_kind_files(pc):
    for folder, names in _kind_files():
        for name in names:
            if name.endswith(".docx"):
                _docx(pc.disk / name, ["폴더 나누기 연습"])
            elif name.endswith(".xlsx"):
                _xlsx(pc.disk / name, [["항목", "값"], [name, 1]])
            elif name.endswith(".png"):
                (pc.disk / name).write_bytes(b"\x89PNG\r\n\x1a\n" + name.encode())
            else:
                (pc.disk / name).write_text("내용 " + name, encoding="utf-8")


def _plan_groups():
    groups = _kind_files()
    folders = ["보고서/" + folder for folder, _names in groups]
    moves = [
        ("보고서/" + name, "보고서/" + folder + "/" + name)
        for folder, names in groups
        for name in names
    ]
    return folders, moves


def _plan_card(folders, moves):
    lines = ["다음 계획을 진행할까요?"]
    lines += ["%d. `%s` 폴더를 만들까요?" % (n, folder) for n, folder in enumerate(folders, 1)]
    start = len(folders)
    lines += ["%d. `%s`를 `%s`로 옮길까요?" % (start + n, src, dst)
              for n, (src, dst) in enumerate(moves, 1)]
    return _card("\n".join(lines))


def _prepare_split_pc(monkeypatch, tmp_path):
    folders, moves = _plan_groups()
    pc = TogetherPc(monkeypatch, tmp_path, "mkdir", [DONE] * 30)
    for entry in pc.chat.state.pc_device_pairing_store.links:
        entry["roots"] = [root for root in entry["roots"] if root.get("label") == "보고서"]
    (pc.disk / "메모.txt").unlink()
    _seed_kind_files(pc)
    return pc, folders, moves


def _tree(pc):
    return sorted(str(path.relative_to(pc.disk)).replace("\\", "/") for path in pc.disk.rglob("*"))


def test_split_files_by_kind_on_one_yes(monkeypatch, tmp_path):
    """나) plan card -> yes -> four folders and twenty moves."""
    pc, folders, moves = _prepare_split_pc(monkeypatch, tmp_path)
    request = "이 폴더의 파일을 종류별 폴더로 나눠 줘"
    plan = _plan_card(folders, moves)

    async def scene():
        async with pc.running():
            started = time.monotonic()
            pc.text, pc.talks = plan, True
            first_said, first = await pc.ask(request)
            if pc.pc_errors:
                raise AssertionError(pc.pc_errors)
            assert "```a2ui" in first_said and "보고서/문서" in first_said, first_said
            pc.talks = False
            said, last = await pc.ask("네", first["conversation_id"])
            elapsed = time.monotonic() - started
            return said, last, elapsed

    said, last, elapsed = asyncio.run(asyncio.wait_for(scene(), 180))
    print("SPLIT", pc.members_words(), round(elapsed, 2), len(pc.prompts), len(pc.saved))
    assert last.get("turn_status") == "complete", (said, last)
    assert pc.members_words() == [request, "네"]
    tree = _tree(pc)
    assert "안내1.docx" not in tree and "표4.xlsx" not in tree
    moved = [path for path in tree if path.count("/") == 1 and not path.endswith(".bak")]
    assert len(moved) == 20, tree
    for folder, names in _kind_files():
        assert all(folder + "/" + name in tree for name in names), folder


def test_split_files_text_only_card_counts_words(monkeypatch, tmp_path):
    """나-2) a card with only prose asks twice more before running."""
    pc, folders, moves = _prepare_split_pc(monkeypatch, tmp_path)
    request = "이 폴더의 파일을 종류별 폴더로 나눠 줘"
    lines = ["%d. `%s` 폴더를 만들까요?" % (n, folder) for n, folder in enumerate(folders, 1)]
    start = len(folders)
    lines += ["%d. `%s`를 `%s`로 옮길까요?" % (start + n, src, dst)
              for n, (src, dst) in enumerate(moves, 1)]
    body = "다음 계획으로 진행하겠습니다." + chr(10) + chr(10).join(lines)
    only_text = (
        "```a2ui" + chr(10)
        + '{"card":"confirm","text":"위 계획대로 폴더를 만들고 파일 20개를 종류별 폴더로 옮길까요?",'
          '"yes":"네, 진행","no":"아니요"}' + chr(10) + "```"
    )

    async def scene():
        async with pc.running():
            started = time.monotonic()
            pc.text, pc.talks = body + chr(10) + chr(10) + only_text, True
            _said, first = await pc.ask(request)
            if pc.pc_errors:
                raise AssertionError(pc.pc_errors)
            pc.talks = False
            again, second = await pc.ask("네, 진행", first["conversation_id"])
            assert second.get("turn_status") == "needs_confirmation", (again, second)
            assert "```a2ui" in again
            final, last = await pc.ask("네, 진행", first["conversation_id"])
            elapsed = time.monotonic() - started
            return again, final, last, elapsed

    again, final, last, elapsed = asyncio.run(asyncio.wait_for(scene(), 180))
    words = pc.members_words()
    print("ONLY", words, round(elapsed, 2), len(pc.prompts), len(pc.saved))
    assert last.get("turn_status") == "complete", (final, last)
    assert len(words) == 3, words
    tree = _tree(pc)
    moved = [path for path in tree if path.count("/") == 1 and not path.endswith(".bak")]
    assert len(moved) == 20, tree


# What stays closed: a PC the member did not pair, a folder not allowed, a turn that only reads.
MEMBER, OTHER_MEMBER = "usr-member", "usr-somebody-else"
LINK = {"user_id": MEMBER, "mesh_node_id": DESK, "state": "active"}


def _drive_target(links, *, owner_pairing=True):
    """Where the drive question may go, for a member with no deployment-map row."""
    async def links_for_owner(*, user_id):
        return [dict(link) for link in links]

    request = SimpleNamespace(state=SimpleNamespace(), app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(links_for_owner=links_for_owner))))
    source = return_routes.build_oracle_mesh_return_source([{
        "account_ref": OTHER_MEMBER, "device_id": DESK, "node_ref": DESK, "root_ref": "fixture",
        "path_relative": "a.txt", "file_path": "D:/a.txt", "command_exec": True}],
        stores.SECRET, return_routes.EXECUTION_MODE_MESH)
    return asyncio.run(_command_intent_target(
        request, source, files_target=None, account_ref="account-ref", owner_id=MEMBER,
        device_id=DESK, user_mode=False, allow_owner_pairing=owner_pairing))


def test_drive_question_reaches_the_pc_this_member_paired():
    assert _drive_target([LINK]) == {"device_id": DESK, "node_ref": DESK}
    assert _drive_target([LINK], owner_pairing=False) is None


@pytest.mark.parametrize("link", [
    {**LINK, "user_id": OTHER_MEMBER},
    {**LINK, "state": "revoked"},
    {**LINK, "paused": True},
    {**LINK, "superseded_at": "2026-12-01T00:00:00Z"},
    {key: value for key, value in LINK.items() if key != "user_id"},
], ids=["other-member", "disconnected", "paused", "replaced", "owner-not-confirmed"])
def test_drive_question_stays_closed(link):
    assert _drive_target([link]) is None


def _turn(monkeypatch, tmp_path, *, chosen, steps, request):
    pc = TogetherPc(monkeypatch, tmp_path, "write", steps)
    for entry in pc.chat.state.pc_device_pairing_store.links:
        entry["roots"] = [root for root in entry["roots"] if root.get("label") == "보고서"]

    async def stream_text_auto(_messages, *, tools=(), **_options):
        if chosen in [tool.name for tool in tools]:
            yield _call(chosen)
            return
        yield event(delta_content=pc.text)
        yield event(done=True)

    pc.model.stream_text_auto = stream_text_auto

    async def scene():
        async with pc.running():
            return await pc.ask(request)

    said, _last = asyncio.run(asyncio.wait_for(scene(), 90))
    return pc, said


def test_write_turn_does_not_read_outside_the_allowed_folder(monkeypatch, tmp_path):
    outside = tmp_path.parent / (tmp_path.name + "-outside.txt")
    outside.write_text("밖의 글 5928", encoding="utf-8")
    path = str(outside).replace("\\", "/")
    steps = [_tool("claw.pc.read_file", "files_write", path=path),
             {"action": "complete", "answer": "읽지 못했어요.", "needs_info": True}]
    pc, said = _turn(monkeypatch, tmp_path, chosen="files_write", steps=steps,
                     request=f"`{path}` 읽어서 요약을 저장해 줘")
    assert pc.prompts, said
    assert not [line for line in pc.saved if line.startswith("READ ")], pc.saved
    assert all("5928" not in str(prompt) for prompt in pc.prompts), said


def test_read_only_turn_does_not_write(monkeypatch, tmp_path):
    steps = [_tool("claw.pc.write_file", "files", path="보고서/메모.txt", content="바뀐 글"),
             {"action": "complete", "answer": "읽었어요."}]
    pc, said = _turn(monkeypatch, tmp_path, chosen="files", steps=steps,
                     request="`보고서/메모.txt` 읽어 줘")
    assert pc.prompts, said
    assert not [line for line in pc.saved if "$op = " in line], pc.saved
    assert (pc.disk / "메모.txt").read_text(encoding="utf-8") == "처음 글"
