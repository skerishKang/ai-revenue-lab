"""#9124 step six: what the helper accepts as a read-only command or a large input, and how it keeps the input."""
from __future__ import annotations

import base64
import hashlib
import json
import sys
import threading
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

from claw_connect import helper_command_input as more  # noqa: E402
from claw_connect import helper_direct_jobs as direct  # noqa: E402

DATA = json.dumps({"shell": "cmd", "command": "echo 한글"}).encode("utf-8")
DIGEST = hashlib.sha256(DATA).hexdigest()


def _job(command="hostname.exe", *, read_only=False, shell="powershell", cwd=None, **more_fields):
    return {"dispatch_id": "dsp_" + "1" * 32, "kind": "command", "read_only": read_only,
            "command_text": json.dumps({"shell": shell, "command": command, "cwd": cwd, "timeout_seconds": 0,
                                        "distro": None}), **more_fields}


def _build(job):
    return direct.build_request(job, b"s" * 64)


def test_a_read_only_job_is_one_of_the_two_fixed_texts_or_no_job():
    for command in more.READ_ONLY_COMMANDS:
        assert _build(_job(command, read_only=True)).command == command
        for change in ({"shell": "cmd"}, {"cwd": "C:\\"}):
            assert _build(_job(command, read_only=True, **change)) is None
        assert _build(_job(command + " ", read_only=True)) is None
    assert _build(_job("Remove-Item x", read_only=True)) is None
    assert _build(_job("Remove-Item x")) is not None
    assert _build({**_job(), "read_only": None}) is None and _build({**_job(), "read_only": 1}) is None


def test_an_input_job_names_one_digest_and_one_place_for_the_file():
    text = "$kept='" + more.INPUT_FILE_MARK + "'"
    asked = more.input_request(_job(text, input={"sha256": DIGEST}), _build)
    assert asked["request"]("C:\\it's here\\input.json").command == "$kept='C:\\it''s here\\input.json'"
    for job in (_job(text), _job(text, input={"sha256": "x"}), _job(text, input={"sha256": DIGEST, "size": 1}),
                _job("no place", input={"sha256": DIGEST}), _job(text + text, input={"sha256": DIGEST}),
                _job(text, input={"sha256": DIGEST}, read_only=True),
                {**_job(text, input={"sha256": DIGEST}), "command_text": "not a request"}):
        assert more.input_request(job, _build) is None


class Sink:
    def __init__(self):
        self.stop, self.frames = threading.Event(), []

    def send(self, frame):
        self.frames.append(frame)
        return True


def _serve(sink, *, data=DATA, execute=None):
    seen = []

    def run(path, run_sink):
        seen.append((Path(path), Path(path).read_bytes()))
        if execute is not None:
            execute(path)
        run_sink.send({"status": "started"})
        run_sink.send({"status": "ok", "exit_code": 0})

    more.serve_with_input({"sha256": DIGEST, "gather": lambda: data, "request": lambda path: path, "execute": run}, sink)
    return seen


def test_the_whole_input_is_in_a_file_only_while_the_command_runs():
    sink = Sink()
    (path, data), = _serve(sink)
    assert data == DATA and not path.exists() and not path.parent.exists()
    assert [frame["status"] for frame in sink.frames] == ["started", "ok"]


def test_a_different_input_or_a_stop_starts_nothing():
    sink = Sink()
    assert _serve(sink, data=DATA + b" ") == []
    assert [frame["status"] for frame in sink.frames] == ["started", "stderr", "ok"]
    assert sink.frames[-1]["exit_code"] == 1
    assert base64.b64decode(sink.frames[1]["data_b64"]) == b"pc_shell_input_digest_mismatch\r\n"
    stopped = Sink()
    stopped.stop.set()
    assert _serve(stopped) == [] and stopped.frames[-1]["status"] == "cancelled"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows rights")
def test_nobody_but_this_user_is_named_on_the_inputs_folder():
    from claw_connect.user_helper_provisioning import WindowsSecurity, descriptor_facts

    seen = []

    def look(path):
        owner, cut, entries = descriptor_facts(WindowsSecurity().describe(str(Path(path).parent)))
        seen.append((cut, len(entries)))

    _serve(Sink(), execute=look)
    assert seen == [(True, 1)]
