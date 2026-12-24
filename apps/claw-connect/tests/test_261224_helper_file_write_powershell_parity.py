"""#9124 files level 3: the helper's changes are the server's PowerShell command's changes.

Windows only. Every case runs twice on two equal real folders - once the command this server builds,
run by Windows PowerShell, once the helper's own code with the operation and bytes the header names -
and then the two account lines and every byte of the two folders must be the same. The backup folder
is a temporary one on both sides, so this PC's own backups are never looked at.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parents[1]
for _path in (str(APP), str(ROOT / "apps" / "padiem-chat"), str(ROOT / "packages" / "padiem-ai-core")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from app import pc_file_write_direct as direct  # noqa: E402
from app.oracle_mesh_pc_write import _pc_backup_dir, _pc_write_command  # noqa: E402
from claw_connect import helper_backup_store as backups  # noqa: E402
from claw_connect import helper_file_write as changes  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402
from padiem_ai_core.pc_action_verification import verify_pc_action  # noqa: E402

POWERSHELL = shutil.which("powershell.exe")
pytestmark = pytest.mark.skipif(sys.platform != "win32" or POWERSHELL is None,
                                reason="the server's own command needs Windows PowerShell")
DAY = datetime.now().strftime("%Y-%m-%d")
BOM = b"\xef\xbb\xbf"
KOREAN = "가나다 한글 문장\r\n둘째 줄 😀\r\n셋째\r\n"
LONG = "가나다라 마바사 0123456789\n" * 24_000                 # too long for one answer of the jobs door
FILES = {
    "큰 글.txt": ("앞\n" + LONG + "뒤\n").encode("utf-8"),
    "글.txt": KOREAN.encode("utf-8"), "bom.txt": BOM + KOREAN.encode("utf-8"), "빈 파일.txt": b"",
    "lf.txt": b"one\ntwo\nthree\ntwo\n", "mixed.txt": b"a\r\nb\nc\r\nX\nd\nX\r\nX",
    "cp949.txt": "한글".encode("cp949"), "cr.txt": b"a\rb\rX\rc", "aaaa.txt": b"aaaa",
    "it's a [name].txt": b"plain", "하위/안쪽.txt": "안쪽".encode("utf-8"),
    "긴 줄.txt": ("가😀" * 900 + "\nMARK\n" + "나" * 2000 + "\n").encode("utf-8"),
    "emoji.txt": ("ab" + "😀" * 700 + "\nMARK\n").encode("utf-8"),
    "읽기전용.txt": b"locked",
}


def _b64(value) -> str:
    raw = value.encode("utf-8") if isinstance(value, str) else value
    return base64.b64encode(raw).decode("ascii")


def _tree(base: Path) -> Path:
    root = base / "승인 폴더"
    for name, data in FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    os.chmod(root / "읽기전용.txt", 0o444)
    return root


def _spell(path) -> str:
    return str(path).replace("\\", "/")


def _stored(root: Path) -> str:
    # The spelling the command itself accepts for a folder below a drive (see the last test).
    return str(root)


def _content(root: Path) -> dict[str, bytes | None]:
    return {path.relative_to(root).as_posix(): None if path.is_dir() else path.read_bytes()
            for path in sorted(root.rglob("*"))}


def _parts(root: Path, op: str, relative: str, given: dict) -> dict:
    parts = {"op": op, "root": _stored(root), "target": _stored(root) + "/" + relative, "relative": relative}
    if op == "write":
        parts.update(content_b64=_b64(given["content"]), append=given.get("append", False),
                     allow_create_parents=given.get("parents", False))
    if op == "edit":
        parts.update(old_text_b64=_b64(given["old"]), new_text_b64=_b64(given["new"]),
                     replace_all=given.get("all", False))
    if op == "move":
        parts.update(destination=_stored(root) + "/" + given["destination"])
    return parts


def _account(output: bytes) -> dict:
    line = [row for row in output.decode("ascii", "replace").splitlines() if row.startswith("PADIEM_PC_ACCOUNT=")]
    assert len(line) == 1, output
    return json.loads(base64.b64decode(line[0].split("=", 1)[1]).decode("utf-8"))


def _powershell(command: str, base: Path) -> dict:
    script = base / "legacy-run.ps1"
    script.write_bytes(BOM + command.encode("utf-8"))
    # Started below a PowerShell 7 (as the CI runner's steps are), this process hands on that shell's
    # module folders. Windows PowerShell then finds the newer Utility module first, cannot use it and has
    # no Get-FileHash. A PC's own shell starts without them, so it is started without them here.
    env = {name: value for name, value in os.environ.items() if name.upper() != "PSMODULEPATH"}
    run = subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                         capture_output=True, timeout=120, env=env)
    return _account(run.stdout)


def _plain(account: dict, base: Path) -> dict:
    """The account with only the two folders' own places and the random stamp taken out."""
    told = json.loads(json.dumps(account).replace(json.dumps(str(base))[1:-1], "<base>")
                      .replace(json.dumps(_spell(base))[1:-1], "<base>"))
    if told["backup"] is not None:
        told["backup"] = re.sub(r"[0-9]{14}-[0-9a-f]{8}-", "<stamp>-", told["backup"])
        # The helper keeps originals in this user's own folder (its access list has its own test).
        told["backup"] = re.sub(r"\\u-[0-9a-f]+", "", told["backup"])
    return told


class Both:
    def __init__(self, tmp_path, monkeypatch):
        self.monkeypatch = monkeypatch
        self.old, self.new = tmp_path / "old", tmp_path / "new"
        self.roots = {base: _tree(base) for base in (self.old, self.new)}

    def run(self, op: str, relative: str, **given) -> tuple[dict, dict]:
        accounts = []
        for base, root in self.roots.items():
            backup = base / "backup" / DAY
            parts = _parts(root, op, relative, given)
            if base == self.old:
                accounts.append(_powershell(_pc_write_command(backup_dir=str(backup), **parts), base))
                continue
            self.monkeypatch.setenv(wire.WRITE_SWITCH_ENV, "on")
            led = direct.led_write_command(_pc_write_command, backup_dir=_pc_backup_dir(parts["root"], DAY), **parts)
            operation, data = direct.staged_write(led)
            self.monkeypatch.setattr(backups, "backup_place", lambda _root, place=backup.parent: place)
            sent = {} if operation["op"] in wire.LARGE_OPS else data          # its bytes are asked for apart
            request = changes.write_request({"kind": "command", "read_only": False, "command_text": None,
                                             "file_op": operation, "file_data": sent})
            whole = {name: base64.b64decode(text) for name, text in data.items()} if operation[
                "op"] in wire.LARGE_OPS else request["data"]                   # what the helper asks for piece by piece
            accounts.append(_account(changes.run_file_write(request["op"], whole)))
        return _plain(accounts[0], self.old), _plain(accounts[1], self.new)

    def same(self, op: str, relative: str, **given) -> dict:
        legacy, mine = self.run(op, relative, **given)
        assert mine == legacy
        assert _content(self.roots[self.new]) == _content(self.roots[self.old])
        kept = [[data for name, data in _content(base / "backup").items() if data is not None and DAY + "/" in name]
                if (base / "backup").exists() else [] for base in self.roots]
        assert kept[0] == kept[1]
        verdicts = [verify_pc_action(
            operation=op, path=relative, extra={**given, **({"append": True} if given.get("append") else {})},
            account=account, state="done", termination=ending, exit_code=code)
            for account, ending, code in ((legacy, "no_exit_code", None), (mine, "exited", 0))] if not isinstance(
                given.get("content", ""), bytes) else [{}, {}]
        assert verdicts[0] == verdicts[1]
        return mine


@pytest.fixture()
def both(tmp_path, monkeypatch):
    return Both(tmp_path, monkeypatch)


WRITES = {
    "new-file": ("새 파일.txt", dict(content=KOREAN)),
    "empty": ("빈 새 파일.txt", dict(content="")),
    "over-an-old-one": ("글.txt", dict(content="바뀐 글\n")),
    "over-with-nothing": ("글.txt", dict(content="")),
    "bom-kept": ("새 bom.txt", dict(content="\ufeff한글")),
    "script-with-bom": ("실행.ps1", dict(content=BOM + "Write-Output '한글'".encode("utf-8"))),
    "quotes-and-brackets": ("it's a [name].txt", dict(content="x")),
    "read-only-target": ("읽기전용.txt", dict(content="바뀜")),
    "big": ("큰 파일.txt", dict(content="가나다라\r\n" * 40_000)),
    "too-long-for-one-answer": ("아주 큰 파일.txt", dict(content="가나다라 마바사\r\n" * 50_000)),
    "append-too-long-for-one-answer": ("글.txt", dict(content="가나다라 마바사\r\n" * 50_000, append=True)),
    "no-room-for-a-header": ("글.txt", dict(content="x" * 1_490_000)),
    "append-with-no-room-for-a-header": ("글.txt", dict(content="x" * 1_490_000, append=True)),
    "too-long-with-parents": ("큰/깊은/파일.txt", dict(content="가나다라 마바사\r\n" * 50_000, parents=True)),
    "append": ("글.txt", dict(content="덧붙임\n", append=True)),
    "append-nothing": ("글.txt", dict(content="", append=True)),
    "append-to-empty": ("빈 파일.txt", dict(content="첫 줄", append=True)),
    "append-new": ("덧붙인 새 파일.txt", dict(content="첫 줄", append=True)),
    "append-not-utf8": ("cp949.txt", dict(content="x", append=True)),
    "no-parent": ("없는 폴더/파일.txt", dict(content="x")),
    "append-no-parent": ("없는 폴더/파일.txt", dict(content="x", append=True)),
    "parents-made": ("새/깊은/파일.txt", dict(content="x", parents=True)),
    "parents-there": ("하위/파일.txt", dict(content="x", parents=True)),
    "parent-is-a-file": ("글.txt/파일.txt", dict(content="x", parents=True)),
}


@pytest.mark.parametrize("name", sorted(WRITES))
def test_a_write_leaves_the_same_files_and_the_same_account(both, name):
    relative, given = WRITES[name]
    both.same("write", relative, **given)


EDITS = {
    "one-place": ("글.txt", dict(old="둘째 줄", new="두번째\n줄")),
    "bom-stays": ("bom.txt", dict(old="셋째", new="3")),
    "lf-file": ("lf.txt", dict(old="one", new="1\r\n2")),
    "all-places": ("lf.txt", dict(old="two", new="2", all=True)),
    "not-unique": ("lf.txt", dict(old="two", new="2")),
    "not-there": ("lf.txt", dict(old="four", new="4")),
    "overlapping": ("aaaa.txt", dict(old="aa", new="b", all=True)),
    "overlapping-not-unique": ("aaaa.txt", dict(old="aaa", new="b")),
    "mixed-endings": ("mixed.txt", dict(old="X", new="1\n2", all=True)),
    "lone-cr": ("cr.txt", dict(old="X", new="Y")),
    "not-utf8": ("cp949.txt", dict(old="a", new="b")),
    "nothing-left": ("aaaa.txt", dict(old="aaaa", new="")),
    "long-preview": ("긴 줄.txt", dict(old="MARK", new="표시")),
    "emoji-preview": ("emoji.txt", dict(old="MARK", new="표시")),
    "too-long-one-place": ("글.txt", dict(old="둘째 줄", new=LONG)),
    "too-long-every-place": ("lf.txt", dict(old="two", new=LONG, all=True)),
    "too-long-not-there": ("lf.txt", dict(old=LONG, new="4")),
    "too-long-not-unique": ("lf.txt", dict(old="two", new=LONG)),
    "too-long-old-text": ("큰 글.txt", dict(old=LONG, new="짧게\n")),
    "missing-file": ("없음.txt", dict(old="a", new="b")),
    "a-folder": ("하위", dict(old="a", new="b")),
}


@pytest.mark.parametrize("name", sorted(EDITS))
def test_an_edit_leaves_the_same_files_and_the_same_account(both, name):
    relative, given = EDITS[name]
    both.same("edit", relative, **given)


@pytest.mark.parametrize("relative", ["새 폴더", "새/깊은/폴더", "하위", "글.txt"])
def test_a_new_folder_leaves_the_same_tree_and_the_same_account(both, relative):
    both.same("mkdir", relative)


@pytest.mark.parametrize("op,given", [("write", dict(content="x")), ("edit", dict(old="밖", new="안")),
                                      ("mkdir", {}), ("move", dict(destination="나온 것.txt"))])
@pytest.mark.parametrize("relative", ["지름길/비밀.txt", "지름길/새 것"])
def test_a_junction_on_the_way_is_refused_in_the_same_words_and_nothing_outside_changes(
        both, tmp_path, op, given, relative):
    outside = tmp_path / "밖"
    outside.mkdir()
    (outside / "비밀.txt").write_bytes("밖의 비밀".encode("utf-8"))
    for root in both.roots.values():
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "지름길"), str(outside)], capture_output=True)
        if made.returncode != 0:
            pytest.skip("this account cannot make a junction")
    try:
        legacy, mine = both.run(op, relative, **given)
        assert mine == legacy and mine["ok"] is False and mine["reason"] == changes.LINK_MESSAGE
        assert _content(outside) == {"비밀.txt": "밖의 비밀".encode("utf-8")}
    finally:
        for root in both.roots.values():
            os.rmdir(root / "지름길")


MOVES = {
    "rename": ("글.txt", "새 이름.txt"), "into-a-folder": ("글.txt", "하위/글.txt"), "over-an-old-one": ("lf.txt", "글.txt"),
    "over-a-read-only-one": ("lf.txt", "읽기전용.txt"), "a-read-only-one": ("읽기전용.txt", "하위/읽기전용.txt"),
    "missing": ("없음.txt", "새.txt"), "no-such-folder": ("글.txt", "없는 폴더/글.txt"), "a-folder": ("하위", "새 폴더"),
    "quotes": ("it's a [name].txt", "it's [another].txt"), "only-the-case": ("bom.txt", "BOM.txt"),
}


@pytest.mark.parametrize("name", sorted(MOVES))
def test_a_move_leaves_the_same_files_and_the_same_account(both, name):
    relative, destination = MOVES[name]
    both.same("move", relative, destination=destination)


@pytest.mark.parametrize("name", ["new", "over-an-old-one", "wrong-digest", "twice", "no-parent", "folder", "empty"])
def test_a_chat_attachment_leaves_the_same_files_and_the_same_accounts(both, monkeypatch, name):
    raw = b"" if name == "empty" else os.urandom(100_000)
    relative = {"over-an-old-one": "글.txt", "no-parent": "없는 폴더/a.bin", "folder": "하위"}.get(name, "첨부 파일.bin")
    pieces = [(at, raw[at:at + 65_536]) for at in range(0, len(raw), 65_536)] or [(0, b"")]
    if name == "twice":
        pieces.insert(1, pieces[0])
    expected = hashlib.sha256(raw if name != "wrong-digest" else b"other").hexdigest()
    monkeypatch.setenv(wire.WRITE_SWITCH_ENV, "on")
    told = []
    for base, root in both.roots.items():
        where = dict(root=_stored(root), target=_stored(root) + "/" + relative, token="0123456789abcdef")
        backup = str(base / "backup" / DAY) if base == both.old else _pc_backup_dir(where["root"], DAY)
        steps = [(direct.led_attachment_chunk, dict(offset=at, chunk_b64=_b64(piece))) for at, piece in pieces]
        steps.append((direct.led_attachment_commit, dict(relative=relative, expected_bytes=len(raw),
                                                         expected_sha256=expected)))
        monkeypatch.setattr(backups, "backup_place", lambda _root, place=base / "backup": place)
        answers = []
        for build, step in steps:
            if base == both.old:
                monkeypatch.setenv(wire.WRITE_SWITCH_ENV, "off")
                answers.append(_powershell(build(backup_dir=backup, **where, **step), base))
                monkeypatch.setenv(wire.WRITE_SWITCH_ENV, "on")
                continue
            operation, data = direct.staged_write(build(backup_dir=backup, **where, **step))
            request = changes.write_request({"kind": "command", "read_only": False, "command_text": None,
                                             "file_op": operation, "file_data": data})
            answers.append(_account(changes.run_file_write(request["op"], request["data"])))
        told.append([_plain({"backup": None, **answer}, base) for answer in answers])
    assert told[0] == told[1]
    assert _content(both.roots[both.new]) == _content(both.roots[both.old])


def test_a_target_that_is_a_folder_is_not_written_and_nothing_is_dropped_into_it(both):
    # The one place the helper is stricter: the command moves its temporary file into the folder.
    legacy, mine = both.run("write", "하위", content="x")
    assert (mine["ok"], mine["reason"], mine["verification"]["target_is_file"]) == (False, "path_invalid", False)
    assert _content(both.roots[both.new]) == _content(_tree(both.new.parent / "fresh"))
    verdicts = [verify_pc_action(operation="write", path="하위", extra={"content": "x"}, account=account,
                                 state="done", termination="exited", exit_code=0) for account in (legacy, mine)]
    assert verdicts[0] == verdicts[1] and verdicts[1]["reason"] == "target_not_file"


def test_a_new_folder_below_a_file_is_not_called_done(both):
    # The command says ok here although nothing was made; the server's check catches both the same way.
    legacy, mine = both.run("mkdir", "글.txt/안")
    assert (mine["ok"], mine["reason"]) == (False, "path_invalid")
    verdicts = [verify_pc_action(operation="mkdir", path="글.txt/안", extra={}, account=account, state="done",
                                 termination="exited", exit_code=0) for account in (legacy, mine)]
    assert verdicts[0] == verdicts[1] and verdicts[1]["reason"] == "target_missing"


@pytest.mark.parametrize("op,given", [("write", dict(content="x")), ("mkdir", {})])
def test_a_folder_grant_as_the_store_spells_it_works_on_the_helper(both, monkeypatch, op, given):
    # A grant below a drive is stored with forward slashes. The command compares that spelling with a
    # backslash path and refuses every such change as a shortcut; the helper judges the real folder.
    monkeypatch.setattr(sys.modules[__name__], "_stored", _spell)
    legacy, mine = both.run(op, "새 것", **given)
    assert (legacy["ok"], legacy["reason"]) == (False, changes.LINK_MESSAGE)
    assert (mine["ok"], mine["reason"]) == (True, None)


def test_a_file_another_program_holds_open_fails_with_the_same_word(both):
    handles = [open(root / "글.txt", "rb") for root in both.roots.values()]
    try:
        legacy, mine = both.run("write", "글.txt", content="x")
    finally:
        for handle in handles:
            handle.close()
    assert (mine["ok"], mine["reason"]) == (legacy["ok"], legacy["reason"]) == (False, "path_invalid")
    assert (both.roots[both.new] / "글.txt").read_bytes() == FILES["글.txt"]


def test_the_header_in_front_changes_nothing_for_powershell(both, monkeypatch):
    root = both.roots[both.old]
    parts = _parts(root, "write", "머리말.txt", dict(content="머리말 뒤"))
    monkeypatch.setenv(wire.WRITE_SWITCH_ENV, "on")
    led = direct.led_write_command(_pc_write_command, backup_dir=_pc_backup_dir(parts["root"], DAY), **parts)
    assert led.startswith(wire.HEADER_OPEN) and "\n" not in led
    assert _powershell(led, both.old)["ok"] is True      # a new file: no backup folder is touched
    assert (root / "머리말.txt").read_bytes() == "머리말 뒤".encode("utf-8")
