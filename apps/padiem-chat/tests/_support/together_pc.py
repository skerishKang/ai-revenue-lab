"""연습 시험들이 함께 쓰는 가짜 PC: 임시 폴더의 파일을 실제로 만지고, 결과는 Chat의 실제 길로 돌려보낸다."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook

from _support import queue_backed_command_store as stores
from _support.pc_change_rig import Changing, only_linked
from _support.engine_over_loopback import DRIVES
from _support.pc_tool_lanes import event
from app.chat_pc_drive import CHAT_PC_DRIVE_COMMAND
from app import oracle_mesh_result_routes as result_routes
from app import oracle_mesh_read_return_routes as return_routes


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


def _tree(pc):
    return sorted(str(path.relative_to(pc.disk)).replace("\\", "/") for path in pc.disk.rglob("*"))
