"""파일을 바꾸는 다섯 가지 PC 일을 Chat과 엔진을 실제로 이어 돌리는 시험 도구.

PC의 셸이 있으면 저장 명령을 시험 폴더에서 실제로 실행한다. 없는 곳에서는 명령에 적힌 작업과 자리를 그대로
시험 폴더에 하고, 셸이 답하는 것과 같은 모양으로 답한다.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
from pathlib import Path

from _support import external_ai_rig as external
from _support import queue_backed_command_store as stores
from _support.engine_over_loopback import link
from _support.external_ai_rig import FOLDER
from _support.pc_choice_rig import DESK, LAPTOP
from _support.pc_tool_lanes import event
from _support.turn_save import ANSWER
from app import oracle_mesh_read_return_routes as return_routes

FILE, OTHER, MOVED, NEW_FOLDER = (FOLDER + "/" + name for name in ("메모.txt", "다른 글.txt", "새이름.txt", "새폴더"))
BEFORE = "처음 글"
#: 작업마다 (엔진의 도구, 적는 칸, 회원의 말, 질문의 끝말, 끝난 뒤 폴더에 있는 것)
CHANGES = {
    "write": ("claw.pc.write_file", {"path": FILE, "content": "새 글"}, f"`{FILE}`에 새 글이라고 저장해줘",
              "저장할까요?", {"메모.txt": "새 글"}),
    "edit": ("claw.pc.edit_file", {"path": FILE, "old_text": "처음", "new_text": "나중"},
             f"`{FILE}`에서 처음을 나중으로 고쳐줘", "이렇게 바꿀까요?", {"메모.txt": "나중 글"}),
    "move": ("claw.pc.move_file", {"path": FILE, "destination": MOVED}, f"`{FILE}`을 `{MOVED}`로 옮겨줘",
             "옮길까요?", {"새이름.txt": BEFORE}),
    "mkdir": ("claw.pc.mkdir", {"path": NEW_FOLDER}, f"`{NEW_FOLDER}` 폴더를 만들고 저장해줘",
              "만들까요?", {"메모.txt": BEFORE, "새폴더": None}),
    "delete": ("claw.pc.delete_file", {"path": FILE}, f"`{FILE}` 파일을 지워줘", "지울까요?", {}),
}
DONE = {"action": "complete", "answer": "했습니다."}


def step(change, **arguments):
    """엔진의 모델이 고르는 단계 하나."""
    tool, given, *_rest = CHANGES[change]
    return {"plan": tool_of(change), "action": "tool", "tool_id": tool, "arguments": {**given, **arguments}}


def asked_then_yes(change):
    """부탁한 차례와 "네" 차례에 모델이 고르는 단계. 폴더 만들기와 옮기기는 담긴 뒤 모델이 마쳐야 묻는다."""
    closing = [DONE] if change in ("mkdir", "move") else []
    return [step(change), *closing, step(change), *[DONE] * 4]


def tool_of(change):
    return "files_edit" if change == "edit" else "files_write"


class Changing(external.ExternalAi):
    """PC 두 대가 켜진 회원. 첫 모델은 건네받은 도구만 부르고, 없거나 ``talks``이면 글로 답한다."""

    def __init__(self, monkeypatch, tmp_path, change, steps):
        super().__init__(monkeypatch, tmp_path)
        if external.SHELL is None:
            monkeypatch.setattr(external, "_stand_in", _stand_in)
        (self.disk / "메모.txt").write_text(BEFORE, encoding="utf-8")
        self.steps, self.offered, self.text, self.talks = steps, [], ANSWER, False
        home = link(LAPTOP)
        root = {"root_ref": "root-" + FOLDER, "label": FOLDER, "state": "active",
                "path": str(self.disk) if external.SHELL else "C:\\disk"}
        self.chat.state.pc_device_pairing_store.links.append(
            {**home, "label": "LAPTOP-02 · 집", "roots": [*home["roots"], root]})
        self.presence.on.add(LAPTOP)
        chosen = tool_of(change)

        self.pressed = []

        async def stream_text_auto(_messages, *, tools=(), tool_choice=None, **_options):
            self.offered.append([tool.name for tool in tools])
            self.pressed.append(tool_choice == "required")
            self.model.choice = (chosen, {})
            if chosen in self.offered[-1] and not self.talks:
                yield _call(chosen)
                return
            yield event(delta_content=self.text)
            yield event(done=True)

        self.model.stream_text_auto = stream_text_auto

    async def ask(self, text, conversation=None, *, device_id=DESK):
        """(답, 끝 신호의 값). 화면은 고른 PC를 늘 함께 보낸다. 질문 끝의 PC 이름은 test_261227_named_pc가 본다."""
        said, last = await self.say(text, conversation=conversation, device_id=device_id)
        return said and said.split("\n\n작업할 PC: ")[0], last

    def folder(self):
        return {path.name: path.read_text(encoding="utf-8-sig") if path.is_file() else None
                for path in self.disk.iterdir()}

    def went_to(self):
        return [row["node_ref"] for row in self.db.execute("SELECT node_ref FROM oracle_mesh_dispatch ORDER BY rowid")]


def only_linked(pc):
    """The member paired these PCs in Chat: the deployment map has no row for them, as in production."""
    source = return_routes.build_oracle_mesh_return_source([{
        "account_ref": "usr-somebody-else", "device_id": DESK, "node_ref": DESK, "root_ref": "fixture",
        "path_relative": "a.txt", "file_path": "D:/a.txt", "command_exec": True}],
        stores.SECRET, return_routes.EXECUTION_MODE_MESH)
    for state in (pc.app.state, pc.chat.state):
        state.oracle_mesh_return_source = source


def _call(name):
    from types import SimpleNamespace

    return event(tool_call=SimpleNamespace(name=name, arguments={}))


def _on_disk(value, disk: Path) -> Path:
    """Map the rig's Windows drive path to the same relative place in the test folder."""
    text = value.decode() if isinstance(value, bytes) else value
    normalized = text.replace("\\", "/")
    root = "C:/disk"
    if normalized.casefold() == root.casefold():
        return disk
    prefix = root.casefold() + "/"
    if normalized.casefold().startswith(prefix):
        return disk / normalized[len(root) + 1:]
    return disk / Path(normalized).name


def _stand_in(command, disk):
    op = re.search(r"\$op = '(\w+)'", command)[1]

    def given(name):
        found = re.search(r"\$%s = [^;]*?FromBase64String\('([^']*)'\)" % name, command)
        return base64.b64decode(found[1]) if found else None

    target = given("target").decode()
    source = _on_disk(target, disk)
    destination = None
    checked = source
    backup = "C:\\backup\\" + source.name if source.is_file() and op != "move" else None
    ok, reason = True, None
    if op == "write":
        source.write_bytes(given("payload"))
    elif op == "edit":
        source.write_bytes(source.read_bytes().replace(given("oldText"), given("newText")))
    elif op == "move":
        destination = given("destination").decode()
        checked = _on_disk(destination, disk)
        if not source.is_file() or not checked.parent.is_dir():
            ok, reason = False, "path_invalid"
        else:
            try:
                if checked.is_dir():
                    shutil.rmtree(checked)
                elif checked.exists():
                    checked.unlink()
                source.replace(checked)
            except OSError:
                ok, reason = False, "path_invalid"
    elif op == "mkdir":
        try:
            if source.is_file():
                ok, reason = False, "target_exists"
            else:
                source.mkdir(parents=True, exist_ok=True)
        except OSError:
            ok, reason = False, "path_invalid"
    else:
        try:
            if source.is_dir():
                shutil.rmtree(source)
            else:
                source.unlink()
        except OSError:
            ok, reason = False, "path_invalid"
    raw = checked.read_bytes() if op != "delete" and checked.is_file() else None
    digest = hashlib.sha256(raw).hexdigest() if raw is not None and op in ("write", "edit") else None
    account = {"ok": ok, "op": op, "reason": reason,
               "target": destination if op == "move" and ok and destination else target,
               "backup": backup, "bytes": len(raw or b""),
               "verification": {
                   "version": 1, "status": "observed",
                   "source_exists": source.exists() if op == "move" else op not in ("move", "delete"),
                   "target_exists": checked.exists() if op != "delete" else False,
                   "target_is_file": checked.is_file() if op != "delete" else raw is not None,
                   "target_bytes": None if raw is None else len(raw), "target_sha256": digest,
                   "backup_exists": True if backup else None, "backup_is_file": True if backup else None,
                   **({"edit_verified": True} if op == "edit" else {}),
                   **({"backup_is_dir": False} if op == "delete" else {})},
               **({"kind": "file"} if op == "delete" else {}),
               **({"line_start": 1, "line_end": 1, "before_context": BEFORE, "after_context": raw.decode(),
                   "replacement_count": 1, "truncated": False, "newline_converted": False,
                   "edit_expected_sha256": digest} if op == "edit" else {})}
    return "PADIEM_PC_ACCOUNT=" + base64.b64encode(json.dumps(account).encode()).decode(), 0


__all__ = ["BEFORE", "CHANGES", "Changing", "DESK", "DONE", "FILE", "LAPTOP", "OTHER", "step"]
