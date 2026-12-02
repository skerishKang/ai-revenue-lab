"""#261203: a byte range of a CRLF text file is answered, not refused.

The answer the PC prints for a byte range carries the file's own bytes in the JSON text, so a Windows text
file's line ending arrives as the escape \r\n. The bounded-answer check refused every carriage return as a control
character, so any range that contains a line end ended as pc_chunk_output_invalid with no bytes. Line ranges were
never affected: their text is read line by line and carries no carriage return.

These tests pin the answer the PC printed for a 40-byte range of a CRLF file, the real command run in Windows
PowerShell on a CRLF and an LF file, and that the other control characters are still refused.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys

import pytest
from padiem_ai_core.pc_chunk_result import pc_chunk_projection
from padiem_ai_core.tool_runtime import ToolHandlerError

from app.claw_pc_read_command import pc_read_chunk_command

_SHELL = shutil.which("powershell")
windows_only = pytest.mark.skipif(sys.platform != "win32" or _SHELL is None,
                                  reason="runs the real command in Windows PowerShell")

#: The answer the PC printed for offset 0, length 40 of a CRLF file (its JSON text carries the escape \r\n).
PC_ANSWER_CRLF = (
    '{"ok":true,"unit":"bytes","size_bytes":54,"offset":0,"length_bytes":40,"next_offset":40,'
    '"eof":false,"text":"def add(a, b):\\r\\n    return a + b\\r\\n\\r\\nprin"}\r\r\n\r\n'
)
CRLF_TEXT = "def add(a, b):\r\n    return a + b\r\n\r\nprint(add(2, 3))\r\n"


def test_the_answer_the_pc_printed_for_a_crlf_range_is_accepted_with_its_line_endings():
    answer = pc_chunk_projection(PC_ANSWER_CRLF, offset=0, length=40)
    assert answer["ok"] is True and answer["unit"] == "bytes"
    assert answer["text"] == "def add(a, b):\r\n    return a + b\r\n\r\nprin"
    assert answer["next_offset"] == 40 and answer["eof"] is False
    assert answer["has_more"] is True and answer["next_cursor"] == 40


@windows_only
@pytest.mark.parametrize("newline", ["\r\n", "\n"])
def test_the_real_command_answers_a_range_of_a_crlf_and_an_lf_file(tmp_path, newline):
    text = CRLF_TEXT.replace("\r\n", newline)
    (tmp_path / "calc.py").write_bytes(text.encode("utf-8"))
    script = tmp_path / "read.ps1"
    script.write_text(pc_read_chunk_command(root=str(tmp_path), relative="calc.py", offset=0, length=40),
                      encoding="utf-8")
    done = subprocess.run([_SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                          capture_output=True, timeout=120, check=False)
    answer = pc_chunk_projection(done.stdout.decode("utf-8", "replace"), offset=0, length=40)
    assert answer["text"].startswith("def add(a, b):" + newline + "    return a + b")
    assert answer["next_offset"] == 40 and answer["eof"] is False


@pytest.mark.parametrize("bad", ["\x01", "\x07", "\x1b", "\x0c"])
def test_other_control_characters_are_still_refused_as_not_text(bad):
    body = json.dumps({"ok": True, "unit": "bytes", "size_bytes": 10, "offset": 0, "length_bytes": 4,
                       "next_offset": 4, "eof": False, "text": "ab" + bad + "cd"})
    with pytest.raises(ToolHandlerError) as caught:
        pc_chunk_projection(body, offset=0, length=40)
    assert caught.value.code == "pc_chunk_output_invalid"
