"""#7978 — the share candidates a user session writes ride the existing helper report.

The helper writes one small user-owned list when its mappings change; the
existing helper report command reads it as SYSTEM and the existing reporter
carries it. The same list is not sent again until it changes. This file pins
each boundary: the command's read, the parser, the observation, the wire
spelling, and the reporter's one-send-per-list rule.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys

import pytest

from kagent.local_agent_mesh_helper_command import (
    HELPER_COMMAND_SCRIPT, HELPER_FILES_MARKER, HELPER_MARKER,
    SHARE_CANDIDATES_MARKER, helper_observation, parse_share_candidates,
)
from kagent.local_agent_mesh_helper_ready import HELPER_READY_PATH, MeshHelperReadyReporter

NODE = "node//synthetic-share-pc"
FLAGS = {"task_present": True, "install_dir_present": True, "pipe_open": True,
         "interactive_session": True}
SHARE = "Z:=//fileserver/한글공유"
OTHER = "Y:=//fileserver/other"


def _line(marker, value):
    return marker + base64.b64encode(json.dumps(value).encode()).decode() + "\r\n"


def answer(*, shares=None, status=None, files=True):
    text = "banner\r\n" + _line(HELPER_MARKER, FLAGS)
    if files is True:
        text += _line(HELPER_FILES_MARKER, {
            "status": None if status is None else base64.b64encode(status).decode(),
            "updater_source_sha256": None, "updater_task_present": None,
        })
    if shares is not None:
        text += _line(SHARE_CANDIDATES_MARKER, {"share_candidates": shares})
    return text.encode()


def test_the_parser_keeps_share_units_and_refuses_a_malformed_list():
    assert parse_share_candidates(answer(shares=[SHARE, OTHER])) == [SHARE, OTHER]
    assert parse_share_candidates(answer(shares=[])) == []
    assert parse_share_candidates(answer()) is None
    # A value the wire refuses costs the share list only, never the readiness facts.
    assert parse_share_candidates(answer(shares=["C:/work"])) is None
    assert parse_share_candidates(answer(shares="not a list")) is None
    assert parse_share_candidates(b"banner only") is None
    assert parse_share_candidates("text") is None
    assert parse_share_candidates(
        _line(SHARE_CANDIDATES_MARKER, ["not a share"]).encode()) is None


def test_the_observation_carries_the_share_list_without_free_text():
    state = helper_observation(answer(shares=[SHARE]))
    assert state["share_candidates"] == [SHARE]
    assert all(state[key] is True for key in FLAGS)
    assert "fileserver" in state["share_candidates"][0]
    # A malformed list does not hide the four readiness facts.
    broken = helper_observation(answer(shares=["//fileserver"]))
    assert "share_candidates" not in broken
    assert all(broken[key] is True for key in FLAGS)


def test_the_command_reads_the_user_owned_file_beside_the_status_record():
    assert SHARE_CANDIDATES_MARKER in HELPER_COMMAND_SCRIPT
    assert "share-candidates.json" in HELPER_COMMAND_SCRIPT
    assert "Get-ChildItem Registry::HKEY_USERS" in HELPER_COMMAND_SCRIPT
    assert "Volatile Environment" in HELPER_COMMAND_SCRIPT
    assert "LOCALAPPDATA" in HELPER_COMMAND_SCRIPT
    # The file is opened, not fetched through the agent's transfer, and the
    # read-allowing share mode is the same one the other two files use.
    open_calls = HELPER_COMMAND_SCRIPT.split("[IO.File]::Open(")[1:]
    share_call = next(call for call in open_calls if "share-candidates.json" in call
                      or "$sharePath" in call)
    assert share_call.split(");", 1)[0].endswith("'Open', 'Read', 'ReadWrite,Delete'")


class _Reporter:
    def __init__(self):
        self.sent = []

    def __call__(self, path, payload):
        assert path == HELPER_READY_PATH
        self.sent.append(payload)
        return 200, {"ok": True}


def node_state(shares):
    return {"device_id": NODE, "helper": {**FLAGS, "helper_build": None,
                                          "share_candidates": shares}}


def test_the_reporter_sends_a_list_once_and_sends_a_changed_list_again():
    post = _Reporter()
    reporter = MeshHelperReadyReporter(post=post)
    assert reporter.observe([node_state([SHARE])], [NODE]) == 1
    assert post.sent[0]["helper"]["share_candidates"] == [SHARE]
    # The same list is not carried again; the readiness facts still are.
    assert reporter.observe([node_state([SHARE])], [NODE]) == 1
    assert "share_candidates" not in post.sent[1]["helper"]
    assert post.sent[1]["helper"]["task_present"] is True
    # A changed list is carried again.
    assert reporter.observe([node_state([SHARE, OTHER])], [NODE]) == 1
    assert post.sent[2]["helper"]["share_candidates"] == [SHARE, OTHER]
    # The file fallback hands the reporter canonical entries; the wire still
    # receives the original string, not the canonical object.
    canonical = {"path": "//fileserver/한글공유", "mapped_drive": "Z:", "label": "한글공유"}
    assert reporter.report(NODE, {**FLAGS, "helper_build": None,
                                  "share_candidates": [canonical]},
                           source="file", read="ok", reason="observed") is True
    assert post.sent[-1]["helper"]["share_candidates"] == ["Z:=//fileserver/한글공유"]


def test_a_refused_report_forgets_the_list_so_the_next_round_retries_it():
    post = _Reporter()
    answer = {"status": 503, "ack": {}}

    def channel(path, payload):
        post(path, payload)
        return answer["status"], answer["ack"]

    reporter = MeshHelperReadyReporter(post=channel)
    assert reporter.observe([node_state([SHARE])], [NODE]) == 0
    answer.update(status=200, ack={"ok": True})
    assert reporter.observe([node_state([SHARE])], [NODE]) == 1
    assert post.sent[-1]["helper"]["share_candidates"] == [SHARE]


_SHELL = shutil.which("powershell")
windows_only = pytest.mark.skipif(sys.platform != "win32" or _SHELL is None,
                                  reason="reads a file with Windows PowerShell")


@windows_only
def test_the_real_command_reads_a_utf8_korean_share_list_from_the_user_file(tmp_path):
    share_file = tmp_path / "share-candidates.json"
    share_file.write_text(json.dumps({"share_candidates": [SHARE]}, ensure_ascii=False),
                          encoding="utf-8")
    script = tmp_path / "helper.ps1"
    script.write_text(HELPER_COMMAND_SCRIPT, encoding="utf-8")
    data = tmp_path / "ProgramData"
    (data / "Padiem").mkdir(parents=True)
    env = {key: value for key, value in os.environ.items()
           if key.casefold() != "programdata"}
    env.update(ProgramData=str(data), PADIEM_SHARE_CANDIDATES_FILE=str(share_file))
    done = subprocess.run([_SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass",
                           "-File", str(script)],
                          capture_output=True, timeout=120, check=False, env=env)
    assert done.returncode == 0, done.stderr[:300]
    assert parse_share_candidates(done.stdout) == [SHARE]
    state = helper_observation(done.stdout)
    assert state["share_candidates"] == [SHARE]
