"""#270102 CSV UTF-8 BOM and same-name confirmation through real Chat/Engine paths."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import shutil
import subprocess

import pytest

from _support.pc_change_rig import Changing, DONE, FILE, FOLDER, step
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401
from app import oracle_mesh_engine_files as engine_files
from app import oracle_mesh_engine_output as engine_output
from app import oracle_mesh_pc_write as pc_write
from padiem_ai_core.pc_action_verification import UTF8_BOM, verify_pc_action

pytestmark = pytest.mark.no_model

SAME_NAME = ("같은 이름의 파일이 이미 있어요. 새 내용으로 바꿀까요? 예전 내용은 백업해 둡니다. "
             "그대로 두려면 다른 이름을 알려 주세요.")
POWERSHELL = shutil.which("powershell.exe")
CSV_PATH = FOLDER + "/매출표.csv"
NEW_CSV = "이름,값\n가나,10\n"
NEWER_CSV = "이름,값\n가나,20\n"
CSV_BYTES = NEW_CSV.encode("utf-8")


def _talk(pc, texts, observe=None):
    async def scene():
        async with pc.running():
            said, conv = [], None
            for text in texts:
                answer, last = await pc.ask(text, conversation=conv)
                conv = last.get("conversation_id")
                said.append((answer, dict(last)))
                if observe is not None:
                    observe(len(said), answer, last)
            return said

    return asyncio.run(asyncio.wait_for(scene(), 120))


def _write_steps(path, content, count):
    return [step("write", path=path, content=content)] * count + [DONE] * 4


def test_new_korean_csv_gets_bom_and_reads_without_invisible_char(monkeypatch, tmp_path):
    pc = Changing(monkeypatch, tmp_path, "write", _write_steps(CSV_PATH, NEW_CSV, 2))
    turns = _talk(pc, [f"`{CSV_PATH}`에 매출 표를 CSV로 저장해줘", "네"])
    assert turns[0][1]["turn_status"] == "needs_confirmation"
    assert turns[1][1]["turn_status"] == "complete", turns
    raw = (pc.disk / "매출표.csv").read_bytes()
    assert raw[:3] == b"\xef\xbb\xbf" and raw == UTF8_BOM + CSV_BYTES
    assert len(pc.saved) == 1
    read_text = engine_output._pc_text_decode(raw, ".csv")
    assert read_text.startswith("이름,값") and "\ufeff" not in read_text
    assert verify_pc_action(
        operation="write", path=CSV_PATH, extra={"content": NEW_CSV},
        account={"op": "write", "ok": True, "verification": {
            "version": 1, "status": "observed", "source_exists": False,
            "target_exists": True, "target_is_file": True, "target_bytes": len(raw),
            "target_sha256": hashlib.sha256(raw).hexdigest(), "backup_exists": None,
            "backup_is_file": None}},
        state="done", termination="exited", exit_code=0,
    )["status"] == "verified"


def test_new_csv_without_collision_asks_once(monkeypatch, tmp_path):
    pc = Changing(monkeypatch, tmp_path, "write", _write_steps(CSV_PATH, NEW_CSV, 2))
    turns = _talk(pc, [f"`{CSV_PATH}`에 매출 표를 CSV로 저장해줘", "네"])
    assert turns[0][1]["turn_status"] == "needs_confirmation"
    assert "저장할까요?" in turns[0][0] and SAME_NAME not in turns[0][0]
    assert turns[1][1]["turn_status"] == "complete" and SAME_NAME not in turns[1][0]
    assert len(pc.saved) == 1
    assert (pc.disk / "매출표.csv").read_bytes() == UTF8_BOM + CSV_BYTES


def test_existing_csv_same_name_yes_warns_then_replaces_with_backup(monkeypatch, tmp_path):
    pc = Changing(monkeypatch, tmp_path, "write", _write_steps(CSV_PATH, NEWER_CSV, 4))
    old = UTF8_BOM + b"old\r\n"
    target = pc.disk / "매출표.csv"
    target.write_bytes(old)
    snapshots = {}

    def observe(turn, _answer, _last):
        snapshots[turn] = (target.read_bytes(), len(pc.saved))

    turns = _talk(pc, [f"`{CSV_PATH}`에 매출 표를 CSV로 저장해줘", "네", "네"], observe)
    assert turns[0][1]["turn_status"] == "needs_confirmation"
    assert turns[1][1]["turn_status"] == "needs_confirmation"
    assert turns[1][0] == SAME_NAME + f"\n\n`{CSV_PATH}`"
    assert snapshots[2] == (old, 1)
    assert turns[2][1]["turn_status"] == "complete", turns[2]
    assert target.read_bytes() == UTF8_BOM + NEWER_CSV.encode("utf-8")
    assert len(pc.saved) == 2 and "padiem-backup" in pc.saved[-1]


def test_existing_csv_same_name_other_name_saves_new_file_and_keeps_old(monkeypatch, tmp_path):
    other = FOLDER + "/새이름.csv"
    steps = [step("write", path=CSV_PATH, content=NEW_CSV)] * 3
    steps += [step("write", path=other, content=NEWER_CSV)] + [DONE] * 4
    pc = Changing(monkeypatch, tmp_path, "write", steps)
    old = b"old bytes"
    (pc.disk / "매출표.csv").write_bytes(old)
    turns = _talk(pc, [f"`{CSV_PATH}`에 매출 표를 CSV로 저장해줘", "네", "새이름.csv로 저장해줘"])
    assert turns[1][1]["turn_status"] == "needs_confirmation"
    assert turns[2][1]["turn_status"] == "complete", turns[2]
    assert (pc.disk / "매출표.csv").read_bytes() == old
    assert (pc.disk / "새이름.csv").read_bytes() == UTF8_BOM + NEWER_CSV.encode("utf-8")


def test_existing_csv_same_name_no_keeps_original_sha256(monkeypatch, tmp_path):
    pc = Changing(monkeypatch, tmp_path, "write", _write_steps(CSV_PATH, NEW_CSV, 4))
    old = b"keep these exact bytes\r\n"
    target = pc.disk / "매출표.csv"
    target.write_bytes(old)
    before = hashlib.sha256(target.read_bytes()).hexdigest()
    turns = _talk(pc, [f"`{CSV_PATH}`에 매출 표를 CSV로 저장해줘", "네", "아니요"])
    assert turns[1][1]["turn_status"] == "needs_confirmation"
    assert turns[2][1].get("turn_status") == "complete", turns[2]
    assert turns[2][0] == "알겠습니다. 파일을 그대로 두었어요."
    assert hashlib.sha256(target.read_bytes()).hexdigest() == before
    assert len(pc.saved) == 1


def test_existing_file_edit_still_asks_only_once(monkeypatch, tmp_path):
    steps = [step("edit", old_text="처음", new_text="나중")] * 2 + [DONE] * 4
    pc = Changing(monkeypatch, tmp_path, "edit", steps)
    turns = _talk(pc, [f"`{FILE}`에서 처음을 나중으로 고쳐줘", "네"])
    assert turns[0][1]["turn_status"] == "needs_confirmation"
    assert "이렇게 바꿀까요?" in turns[0][0] and SAME_NAME not in turns[0][0]
    assert turns[1][1]["turn_status"] == "complete" and SAME_NAME not in turns[1][0]
    assert len(pc.saved) == 1
    assert (pc.disk / "메모.txt").read_text(encoding="utf-8") == "나중 글"


def test_csv_append_payload_has_no_bom():
    expected = {}
    encoded, append, error = engine_files._file_write_content(
        {"op": "write", "path": "표.csv", "content": "나,2\n", "append": True}, expected,
    )
    assert error is None and append is True
    raw = base64.b64decode(encoded)
    assert raw == "나,2\n".encode("utf-8") and not raw.startswith(UTF8_BOM)


def test_read_decode_removes_bom_and_falls_back_to_cp949():
    assert engine_output._pc_text_decode(UTF8_BOM + CSV_BYTES, ".csv") == NEW_CSV
    cp949 = "이름,값\n가나,10\n".encode("cp949")
    assert engine_output._pc_text_decode(cp949, ".csv") == "이름,값\n가나,10\n"


def _run_powershell(command, tmp_path):
    source = tmp_path / "write-request.ps1"
    source.write_text(command, encoding="utf-8-sig")
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(source)],
        capture_output=True, check=True, timeout=20,
    )
    headers = [line[len(pc_write.PC_WRITE_ACCOUNT_PREFIX):]
               for line in result.stdout.decode("utf-8-sig").splitlines()
               if line.startswith(pc_write.PC_WRITE_ACCOUNT_PREFIX)]
    assert len(headers) == 1
    return json.loads(base64.b64decode(headers[0]))


def _write_csv(tmp_path, content, *, existing=None, append=False):
    target = tmp_path / "표.csv"
    if existing is not None:
        target.write_bytes(existing)
    expected = {}
    content_b64, append, error = engine_files._file_write_content(
        {"op": "write", "path": "표.csv", "content": content, "append": append}, expected,
    )
    assert error is None
    command = pc_write._pc_write_command(
        op="write", root=str(tmp_path), target=str(target),
        backup_dir=str(tmp_path / "backup"), relative="표.csv",
        content_b64=content_b64, append=append,
    )
    return target, _run_powershell(command, tmp_path), expected


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
def test_csv_append_has_no_middle_bom_and_keeps_single_bom(tmp_path):
    existing = UTF8_BOM + b"name,value\r\n"
    target, account, _expected = _write_csv(tmp_path, "가,1\r\n", existing=existing, append=True)
    intended = existing + "가,1\r\n".encode("utf-8")
    assert account["ok"] is True, account["reason"]
    assert target.read_bytes() == intended
    raw = target.read_bytes()
    assert raw[:3] == UTF8_BOM and raw[3:].find(UTF8_BOM) == -1
    assert raw.count(UTF8_BOM) == 1


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
def test_explicit_bom_csv_is_not_doubled_on_disk(tmp_path):
    target, account, _expected = _write_csv(tmp_path, "\ufeff이름,값\n가,1\n")
    raw = target.read_bytes()
    assert account["ok"] is True, account["reason"]
    assert raw == UTF8_BOM + "이름,값\n가,1\n".encode("utf-8")
    assert raw.count(UTF8_BOM) == 1 and not raw.startswith(UTF8_BOM * 2)


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
def test_cp949_csv_edit_is_refused_and_bytes_stay_unchanged(tmp_path):
    target = tmp_path / "표.csv"
    original = "이름,값\n가,1\n".encode("cp949")
    target.write_bytes(original)
    command = pc_write._pc_write_command(
        op="edit", root=str(tmp_path), target=str(target),
        backup_dir=str(tmp_path / "backup"), relative="표.csv",
        old_text_b64=base64.b64encode("가".encode("utf-8")).decode("ascii"),
        new_text_b64=base64.b64encode("나".encode("utf-8")).decode("ascii"),
    )
    account = _run_powershell(command, tmp_path)
    assert account["ok"] is False and account["reason"] == "edit_encoding_unsupported"
    assert target.read_bytes() == original
    verdict = verify_pc_action(
        operation="edit", path="표.csv", extra={}, account=account,
        state="done", termination="exited", exit_code=0,
    )
    assert verdict["status"] == "failed" and verdict["reason"] == "edit_encoding_unsupported"
