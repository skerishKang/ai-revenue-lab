"""Real queue/chat -> phone file connector -> result round-trip (network is ASGI-local).

The queue, Chat routes, direct-door proof checks, job assignment and executor result
path are the same code used by the desktop end-to-end harness. Only HTTP transport
is in-process; file operations run through the real phone connector executor.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
import sys

import pytest

TESTS = Path(__file__).resolve().parent
QUEUE = TESTS.parent
for path in (QUEUE, QUEUE.with_name("padiem-chat"), QUEUE.with_name("claw-connect")):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from test_9124_helper_commands import OWNER, RUN, make_loop, _run  # noqa: E402
from claw_connect.phone_files import COPY_OP, MOVE_OP, SEARCH_OP, PhoneFilesExecutor, make_phone_execute  # noqa: E402
from claw_connect.phone_files import build_phone_request  # noqa: E402


@pytest.mark.parametrize("results", [False, True], ids=["executor-result-path", "chat-result-path"])
@pytest.mark.parametrize("action", ["list", "search", "read", "move", "copy"])
def test_phone_operation_roundtrip(make_loop, tmp_path, results, action):
    async def exercise():
        loop = make_loop(results=results)
        key = await loop.enrolled()
        root = tmp_path / "shared"
        download, pictures = root / "Download", root / "Pictures"
        download.mkdir(parents=True)
        pictures.mkdir()
        source = download / "note.txt"
        source.write_text("phone connector round-trip", encoding="utf-8")
        destination = pictures / "note.txt"
        connector = make_phone_execute(PhoneFilesExecutor(
            [download, pictures], record_path=tmp_path / "phone-move-record.jsonl"))
        assert await loop.take(key) is None

        operation = {
            "list": {"op": "claw.pc.list_files", "path": str(download), "depth": 0},
            "search": {"op": SEARCH_OP, "path": str(download), "name_contains": "note"},
            "read": {"op": "claw.pc.read_file", "path": str(source)},
            "move": {"op": MOVE_OP, "path": str(source), "destination": str(destination),
                     "confirmed": True},
            "copy": {"op": COPY_OP, "path": str(source), "destination": str(destination),
                     "confirmed": True},
        }[action]
        dispatch = await loop.stage(run=RUN)
        assert loop.helper_row(dispatch)[:2] == ("assigned", 0)
        job = await loop.take(key)
        assert job["dispatch_id"] == dispatch
        # Model the phone routing adapter's command envelope without changing
        # the queue's stricter stored operation schema.
        job["command_text"] = json.dumps(operation, ensure_ascii=False)
        job["operation"] = {"op": "list", "phone_file": True}
        assert build_phone_request(job) == operation

        frames = []

        class Sink:
            def send(self, frame):
                frames.append(frame)

        connector(operation, Sink())
        assert frames[0] == {"status": "started"}
        assert frames[-1] == {"status": "ok", "exit_code": 0}
        output = base64.b64decode(frames[1]["data_b64"])
        answers, _seq, _final = await loop.run_job(key, dispatch, stdout=output)
        await loop.landed(answers, loop.executor(__import__("asyncio").get_running_loop()))

        if action == "list":
            assert json.loads(output)["entries"][0]["name"] == "note.txt"
        elif action == "search":
            assert [entry["name"] for entry in json.loads(output)["entries"]] == ["note.txt"]
        elif action == "read":
            assert output.decode("utf-8") == "phone connector round-trip"
        elif action == "move":
            moved = json.loads(output)
            assert moved["op"] == MOVE_OP and moved["from"] == str(source.resolve())
        else:
            copied = json.loads(output)
            assert copied["op"] == COPY_OP and copied["from"] == str(source.resolve())

        if action == "move":
            assert destination.read_text(encoding="utf-8") == "phone connector round-trip"
            assert not source.exists()
        if action == "copy":
            assert destination.read_text(encoding="utf-8") == "phone connector round-trip"
            assert source.read_text(encoding="utf-8") == "phone connector round-trip"
        assert len(loop.messages()) == 1
        await loop.client.aclose()

    _run(exercise())
