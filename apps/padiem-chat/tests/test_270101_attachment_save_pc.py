"""#270101 대화 첨부를 내 PC 폴더에 저장하기.

네 가지 말의 경로, 폴더 질문, 같은 이름 거절, 폴더 밖 거절, "네"/"아니요",
글·DOCX·사진 바이트 보존, 첨부 없는 저장 요청을 실제 기록 저장소와 PC 대역으로 본다.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from app import chat_attachment_pc_save as save
from app import oracle_mesh_read_return_routes as routes
from app.chat_attachment_pc_paths import (
    NEED_FOLDER, NEED_PATH, plan_attachment_paths, plan_question,
    single_attachment_needs_confirmation,
)

from _support.pc_attachment_save import (
    CONVERSATION, OWNER, PcSave, attached,
)

ROOTS = [
    {"label": "자료", "path": "E:/자료"},
    {"label": "문서", "path": "D:/문서"},
]

PHRASE_FOLDER = "이 파일을 내 PC E:\\자료\\받은것 폴더에 저장해 줘"
PHRASE_TRAILING = "첨부한 파일을 내 PC E:\\자료\\받은것\\ 에 넣어 줘"
PHRASE_NAME = "이거 내 PC E:\\자료\\받은것\\새이름.docx 로 저장해 줘"
PHRASE_NO_FOLDER = "이 파일 내 PC에 저장해 줘"


def _pc(monkeypatch, *, confirm_writes=True):
    pc = PcSave(monkeypatch, confirm_writes=confirm_writes)

    async def folders(request, *, selected_device_id, **_kwargs):
        return {"authorized": True, "roots": [dict(root) for root in ROOTS],
                "target": {"node_ref": "node//test", "device_id": selected_device_id}}, None

    monkeypatch.setattr(routes, "_engine_pc_files_target", folders)
    return pc


@pytest.mark.parametrize("text,expected,ask", [
    (PHRASE_FOLDER, "E:\\자료\\받은것\\보고서.txt", True),
    (PHRASE_TRAILING, "E:\\자료\\받은것\\보고서.txt", True),
    (PHRASE_NAME, "E:\\자료\\받은것\\새이름.docx", False),
])
def test_three_paths_resolve_inside_the_allowed_folder(text, expected, ask):
    assert plan_attachment_paths(ROOTS, text, ["보고서.txt"]) == ([expected], None)
    assert single_attachment_needs_confirmation(ROOTS, text, ["보고서.txt"]) is ask


def test_no_folder_asks_with_the_allowed_folder_names():
    assert plan_attachment_paths(ROOTS, PHRASE_NO_FOLDER, ["보고서.txt"]) == ([], NEED_FOLDER)
    question = plan_question(NEED_FOLDER, ROOTS)
    assert "자료" in question and "문서" in question
    assert "어느 폴더" in question


def test_outside_folder_keeps_the_old_refusal():
    assert plan_attachment_paths(
        ROOTS, "이 파일을 내 PC C:\\Windows\\x.txt로 저장해 줘", ["보고서.txt"],
    ) == ([], NEED_PATH)
    assert plan_attachment_paths(
        ROOTS, "첨부한 파일을 내 PC C:\\Windows\\ 에 넣어 줘", ["보고서.txt"],
    ) == ([], NEED_PATH)


def test_phrase_reaches_pc_only_after_yes_and_checks_sha256(monkeypatch):
    pc = _pc(monkeypatch, confirm_writes=True)
    body = b"phone notes\n"
    attachment = attached("보고서.txt", body)

    async def turn():
        asked = await pc.ask(PHRASE_FOLDER, attachment)
        assert asked["turn_status"] == "needs_confirmation"
        assert "E:\\자료\\받은것\\보고서.txt" in asked["answer"].replace("/", "\\")
        assert pc.sent == []
        done = await pc.reply()
        return asked, done

    asked, done = asyncio.run(turn())
    assert done["turn_status"] == "complete"
    assert "E:\\자료\\받은것\\보고서.txt" in done["answer"].replace("/", "\\")
    assert f"{len(body)}바이트" in done["answer"] and "SHA-256 일치" in done["answer"]
    assert pc.saved_paths() == ["받은것/보고서.txt"]
    operation = pc.sent[0]["operation"]
    assert operation["expected_bytes"] == len(body)
    assert operation["expected_sha256"] == hashlib.sha256(body).hexdigest()
    # "네" 뒤에는 더 묻지 않는다.
    assert pc.waiting_cards() == []


def test_named_phrase_keeps_the_written_name(monkeypatch):
    pc = _pc(monkeypatch, confirm_writes=True)
    done_holder = {}

    async def turn():
        asked = await pc.ask(PHRASE_NAME, attached("보고서.docx", b"PK\x03\x04docx"))
        assert asked["turn_status"] == "needs_confirmation"
        assert "새이름.docx" in asked["answer"]
        done_holder["done"] = await pc.reply()

    asyncio.run(turn())
    done = done_holder["done"]
    assert done["turn_status"] == "complete"
    assert "새이름.docx" in done["answer"]
    assert pc.saved_paths() == ["받은것/새이름.docx"]


def test_no_folder_question_names_the_folders_and_sends_nothing(monkeypatch):
    pc = _pc(monkeypatch, confirm_writes=True)
    asked = asyncio.run(pc.ask(PHRASE_NO_FOLDER, attached("보고서.txt")))
    assert asked["turn_status"] == "needs_confirmation"
    assert "자료" in asked["answer"] and "문서" in asked["answer"]
    assert pc.sent == []


def test_same_name_is_not_overwritten_and_asks_for_another_name(monkeypatch):
    pc = _pc(monkeypatch, confirm_writes=True)
    original = pc.report

    async def report(part, *, ok=True, reason=None):
        if part["operation"] is not None:
            return await original(part, ok=False, reason="target_exists")
        return await original(part, ok=ok, reason=reason)

    pc.report = report

    async def turn():
        asked = await pc.ask(PHRASE_FOLDER, attached("보고서.txt"))
        assert asked["turn_status"] == "needs_confirmation"
        return await pc.reply()

    done = asyncio.run(turn())
    assert done["turn_status"] == "needs_confirmation"
    assert "이미" in done["answer"] and "덮어쓰지 않았어요" in done["answer"]
    assert "다른 이름" in done["answer"]


def test_outside_folder_refused_and_pc_not_reached(monkeypatch):
    pc = _pc(monkeypatch, confirm_writes=True)
    asked = asyncio.run(pc.ask(
        "이 파일을 내 PC C:\\Windows\\x.txt로 저장해 줘", attached("보고서.txt")))
    assert asked["turn_status"] == "needs_confirmation"
    assert "등록된 폴더" in asked["answer"]
    assert pc.sent == []


def test_no_does_not_save(monkeypatch):
    pc = _pc(monkeypatch, confirm_writes=True)

    async def turn():
        asked = await pc.ask(PHRASE_FOLDER, attached("보고서.txt"))
        assert asked["turn_status"] == "needs_confirmation"
        return await pc.reply("아니요")

    asyncio.run(turn())
    assert pc.sent == []
    assert pc.saved_paths() == []


def _chunk_bytes(commands):
    chunks = []
    for command in commands:
        found = re.search(r"\$chunk = \[Convert\]::FromBase64String\('([^']*)'\)", command)
        if found is not None:
            chunks.append(base64.b64decode(found.group(1)))
    return b"".join(chunks)


@pytest.mark.parametrize("name,body", [
    ("notes.txt", "안녕 메모\n".encode("utf-8")),
    ("report.docx", b"PK\x03\x04" + bytes(range(200))),
    ("photo.png", b"\x89PNG\r\n\x1a\n" + bytes(range(256))),
], ids=["text", "docx", "photo"])
def test_text_docx_and_photo_bytes_reach_the_pc_unchanged(monkeypatch, name, body):
    from app import mcp_pc_attachment as transfer

    pc = _pc(monkeypatch, confirm_writes=False)
    commands = []
    original_dispatch = pc._dispatch

    async def dispatch(request, *, command, **kwargs):
        commands.append(command)
        return await original_dispatch(request, command=command, **kwargs)

    monkeypatch.setattr(transfer, "_dispatch", dispatch)
    done_holder = {}

    async def turn():
        done_holder["asked"] = await pc.ask(PHRASE_FOLDER, attached(name, body))
        done_holder["done"] = await pc.reply()

    asyncio.run(turn())
    done = done_holder["done"]
    assert done["turn_status"] == "complete"
    assert f"{len(body)}바이트" in done["answer"] and "SHA-256 일치" in done["answer"]
    assert _chunk_bytes(commands) == body
    operation = pc.sent[0]["operation"]
    assert operation["expected_bytes"] == len(body)
    assert operation["expected_sha256"] == hashlib.sha256(body).hexdigest()


HAS_POWERSHELL = os.name == "nt" and bool(shutil.which("powershell"))


@pytest.mark.skipif(not HAS_POWERSHELL, reason="real PowerShell roundtrip needs Windows PowerShell")
def test_commit_with_no_overwrite_leaves_the_existing_file(tmp_path):
    from app.oracle_mesh_pc_attachment import (
        attachment_chunk_command, attachment_chunks_at, attachment_commit_command,
    )

    root = tmp_path / "granted"
    root.mkdir()
    target = root / "a.txt"
    target.write_bytes(b"old bytes")
    data = b"new bytes"
    backup = root / ".padiem-backup"
    backup.mkdir()
    token = "0123456789abcdef"
    commands = []
    for offset, chunk in attachment_chunks_at(data):
        commands.append(attachment_chunk_command(
            root=str(root), target=str(target), backup_dir=str(backup), token=token,
            offset=offset, chunk_b64=base64.b64encode(chunk).decode("ascii")))
    commands.append(attachment_commit_command(
        root=str(root), target=str(target), backup_dir=str(backup), relative=target.name,
        token=token, expected_bytes=len(data),
        expected_sha256=hashlib.sha256(data).hexdigest(), no_overwrite=True))
    last = None
    for command in commands:
        script = Path(tempfile.mkdtemp(prefix="attach-no-overwrite-")) / "step.ps1"
        script.write_text(command, encoding="utf-8-sig")
        done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                               "Bypass", "-File", str(script)], capture_output=True, timeout=90)
        assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
        lines = [line for line in done.stdout.decode("utf-8", "replace").splitlines()
                 if line.startswith("PADIEM_PC_ACCOUNT=")]
        last = json.loads(base64.b64decode(lines[-1].split("=", 1)[1]).decode("utf-8"))
    assert last["ok"] is False and last["reason"] == "target_exists"
    assert target.read_bytes() == b"old bytes"


def test_save_request_without_attachment_says_there_is_no_file(monkeypatch):
    pc = _pc(monkeypatch, confirm_writes=True)

    async def turn():
        response = await save.maybe_pc_save_response(
            pc.request, store=pc.store, uid=OWNER, raw={}, user_text=PHRASE_FOLDER,
            attachments=[], conversation_id=CONVERSATION, history_use=None)
        return response.status_code, json.loads(response.body)

    status, body = asyncio.run(turn())
    assert status == 200
    assert body["answer"] == save.ATTACHMENT_SAVE_ANSWER_NO_FILE
    assert "첨부 파일이 없어요" in body["answer"]
    assert pc.sent == []
