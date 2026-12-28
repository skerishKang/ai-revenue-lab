"""첫 모델이 읽는 도구를 골랐지만 회원은 파일을 바꿔 달라고 한 차례를 끝까지 돌리는 시험 도구.

채팅 길, 엔진 프로세스, 저장소, PC로 보내는 명령이 실제 것이다. 목록과 파일 읽기는 시험 폴더의 지금 모습으로 답한다.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from pathlib import Path
import re

from _support import external_ai_rig as external, queue_backed_command_store as stores
from _support.engine_over_loopback import DRIVES
from _support.pc_change_rig import Changing, DESK, DONE
from _support.pc_tool_lanes import event
from _support.turn_save import ANSWER
from app import chat_pc_drive, oracle_mesh_result_routes as result_routes, pc_delegation_routes

FOLDER, RUN = external.FOLDER, "chat_pcq_" + "a" * 32
QUOTE, SUB = FOLDER + "/견적서.txt", FOLDER + "/1월자료"
MOVED = SUB + "/견적서.txt"
MOVE_IT = f"`{QUOTE}`을 `{MOVED}`로 옮겨 줘"
START = {"견적서.txt": "견적 내용", "1월자료": None}
AFTER = {"1월자료": None, "1월자료/견적서.txt": "견적 내용"}
READS = ("files_list", "files", "query_drives")


def tool(name, plan=None, **arguments):
    return {**({"plan": plan} if plan else {}), "action": "tool", "tool_id": "claw.pc." + name, "arguments": arguments}


def say_done(answer="했습니다."):
    return {"action": "complete", "answer": answer}


LOOK = tool("list_files", path=".")
MOVE = tool("move_file", path=QUOTE, destination=MOVED)


class Switching(Changing):
    """``picks``는 첫 모델이 고르는 도구와 그때 적는 칸, ``allow``는 회원이 이 폴더의 일을 미리 맡겼는지."""

    def __init__(self, monkeypatch, tmp_path, picks, steps, *, given=None, allow=True, files=START):
        super().__init__(monkeypatch, tmp_path, "move", steps)
        (self.disk / "메모.txt").unlink()
        for name, text in files.items():
            (self.disk / name).mkdir() if text is None else (self.disk / name).write_text(text, encoding="utf-8")
        for link in self.chat.state.pc_device_pairing_store.links:
            link["roots"] = [root for root in link["roots"] if root["label"] == FOLDER]  # 이 폴더 하나만 열려 있다
        self.picks, self.given, self.firsts = picks, given or {}, 0
        self.gate = asyncio.Event()  # 닫으면 바꾸는 명령에 PC가 답하지 않는다
        self.gate.set()
        self.on_line = asyncio.Event()  # 닫으면 PC가 아무 명령에도 답하지 않는다
        self.on_line.set()
        if allow:
            async def delegated(*_args):
                return {"version": 1, "rules": [{
                    "id": "rule-1", "device_id": DESK, "folder": FOLDER, "mode": "allow", "enabled": True,
                    "actions": ["write", "move", "delete"]}]}

            monkeypatch.setattr(pc_delegation_routes, "load_pc_delegation", delegated)

        async def stream_text_auto(_messages, *, tools=(), tool_choice=None, **_options):
            from types import SimpleNamespace

            self.firsts += 1
            self.offered.append([one.name for one in tools])
            if self.picks in self.offered[-1]:
                yield event(tool_call=SimpleNamespace(name=self.picks, arguments=self.given))
                return
            yield event(delta_content=ANSWER)
            yield event(done=True)

        self.model.stream_text_auto = stream_text_auto

    def folder(self):
        return {path.relative_to(self.disk).as_posix(): path.read_text(encoding="utf-8-sig") if path.is_file() else None
                for path in self.disk.rglob("*")}

    def calls(self):
        """(첫 모델, 엔진의 모델)을 부른 횟수."""
        return self.firsts, len(self.prompts)

    def admitted(self):
        return [claim["admitted"] for claim in self.scopes()]

    def rows(self):
        return [dict(row) for row in self.db.execute(
            "SELECT run_id, status, result_summary, conversation_id FROM claw_run_history ORDER BY rowid")]

    async def result(self, run_id=RUN):
        reply = await self.member("GET", f"/api/claw/runs/{run_id}/pending-result")
        assert reply.status_code == 200, reply.text
        return reply.json()["result"]

    def _listing(self, command):
        inner = self.disk / "1월자료" if "1월자료" in _decoded(command) else self.disk
        items = [{"Name": path.name, "Length": path.stat().st_size if path.is_file() else None,
                  "Modified": "2026-12-01T00:00:00.0000000Z", "PSIsContainer": path.is_dir()}
                 for path in sorted(inner.iterdir())]
        return json.dumps({"offset": 0, "total": len(items), "has_more": False, "target_is_file": False, "items": items})

    async def _pc(self):
        while True:
            row = self.db.execute(
                "SELECT * FROM oracle_mesh_dispatch WHERE state='pending' AND nonce_sha256 IS NULL").fetchone()
            command = (row["command_text"] or "") if row is not None else ""
            changing = "$backupDir = " in command
            if row is not None and self.on_line.is_set() and (not changing or self.gate.is_set()):
                nonce = "nonce-" + row["dispatch_id"]
                assert await self.store.claim_oracle_mesh_dispatch(
                    dispatch_id=row["dispatch_id"], nonce_sha256=hashlib.sha256(nonce.encode()).hexdigest())
                code = 0
                if changing:
                    self.saved.append(command)
                    run = external._run if external.SHELL else _stand_in
                    output, code = await asyncio.to_thread(run, command, self.disk)
                elif command == chat_pc_drive.CHAT_PC_DRIVE_COMMAND:
                    output = DRIVES
                elif row["kind"] == "read":
                    output = (self.disk / "견적서.txt").read_text(encoding="utf-8")
                else:
                    output = self._listing(command)
                raw = output.encode()
                sent = await result_routes.oracle_mesh_read_result(stores.Request({
                    "dispatch_id": row["dispatch_id"], "nonce": nonce, "node_ref": row["node_ref"],
                    "termination": "exited", "exit_code": code, "content_utf8": output,
                    "content_sha256": hashlib.sha256(raw).hexdigest(), "content_bytes": len(raw)},
                    self.chat.state, secret=stores.SECRET))
                assert sent.status_code == 200, sent.body
            await asyncio.sleep(0.01)


def _decoded(command):
    said = [command]
    for found in re.findall(r"FromBase64String\('([^']*)'\)", command):
        said.append(base64.b64decode(found).decode("utf-8", "replace"))
    return "\n".join(said)


def _stand_in(command, disk):
    """PC의 셸이 없는 곳에서 옮기기 하나를 같은 답으로 대신한다."""
    def given(name):
        found = re.search(r"\$%s = [^;]*?FromBase64String\('([^']*)'\)" % name, command)
        return base64.b64decode(found[1]).decode().replace("\\", "/")

    assert re.search(r"\$op = '(\w+)'", command)[1] == "move"
    source, target = (disk / Path(given(name)).relative_to("C:/disk") for name in ("target", "destination"))
    source.rename(target)
    account = {"ok": True, "op": "move", "reason": None, "target": given("destination"), "backup": None,
               "bytes": target.stat().st_size, "verification": {
                   "version": 1, "status": "observed", "source_exists": source.exists(), "target_exists": target.exists(),
                   "target_is_file": target.is_file(), "target_bytes": target.stat().st_size, "target_sha256": None,
                   "backup_exists": None, "backup_is_file": None}}
    return "PADIEM_PC_ACCOUNT=" + base64.b64encode(json.dumps(account).encode()).decode(), 0


def play(pc, scene):
    async def go():
        async with pc.running():
            return await scene(pc)

    try:
        return asyncio.run(asyncio.wait_for(go(), 40))
    finally:
        print(getattr(pc, "engine_log", ""))


__all__ = ["AFTER", "DESK", "DONE", "FOLDER", "LOOK", "MOVE", "MOVED", "MOVE_IT", "QUOTE", "READS", "RUN", "START", "SUB",
           "Switching", "play", "say_done", "tool"]
