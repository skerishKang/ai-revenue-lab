"""The held copy of a finished result: how often it syncs the disk, and what the switch moves.

The executor and its files are real. The result route is a function of the test, and "the disk is
slow" is a write that waits for the test's own event, never a measured delay.
"""
from __future__ import annotations

import json
import os
import threading
from unittest import mock

import pytest

from kagent import local_agent_oracle_mesh_pending as pending
from kagent.local_agent_oracle_mesh_executor import (
    OracleMeshChannelRefused, OracleMeshDispatch, OracleMeshExecutionOutcome, OracleMeshExecutor)

WAIT = 10.0  # an upper bound for a wait that ends on its own event
BODY = "결과 본문\r\n".encode("utf-8")
MANIFEST = "pending-result.json"


class _Reads:
    def read_bytes(self, *, node_ref, file_path, timeout_seconds, max_bytes=None):
        raise AssertionError("no read in this test")


def _executor(folder, transport):
    return OracleMeshExecutor(
        chat_origin="https://chat.example.invalid", channel_secret="deployment-channel-secret-value-261225",
        read_port=_Reads(), transport=transport, pending_dir=str(folder))


def _dispatch(kind="command"):
    return OracleMeshDispatch(
        dispatch_id="dsp-1", nonce="n" * 32, node_ref="node-a", file_path="n/a", command_id="cmd-1",
        run_id="run-1", kind=kind, command_text="Get-Date")


def _outcome(kind="command"):
    if kind == "desktop":
        return OracleMeshExecutionOutcome(termination="captured", exit_code=None, body=b"", note="화면")
    return OracleMeshExecutionOutcome(termination="exited", exit_code=0, body=BODY)


@pytest.fixture
def beside(monkeypatch):
    monkeypatch.setenv(pending.PERSIST_BESIDE_SUBMIT_ENV, "on")


@pytest.fixture
def slow_disk():
    """Every held copy waits for the returned event before it writes."""
    release, real = threading.Event(), OracleMeshExecutor._persist_pending

    def held(self):
        assert release.wait(WAIT), "the test never let the disk go on"
        return real(self)

    with mock.patch.object(OracleMeshExecutor, "_persist_pending", held):
        yield release


def _accepted(path, payload):
    return 200, {"ok": True}


def test_the_switch_is_off_unless_an_on_word_is_named():
    for value in ("", "off", "0", "false", "no", "anything"):
        assert pending.persist_beside_submit({pending.PERSIST_BESIDE_SUBMIT_ENV: value}) is False, value
    for value in ("on", "ON", "1", "true", " yes "):
        assert pending.persist_beside_submit({pending.PERSIST_BESIDE_SUBMIT_ENV: value}) is True, value
    assert pending.persist_beside_submit({}) is False


def test_one_held_result_syncs_two_files_and_its_folder_once_the_body_first(tmp_path):
    steps, real_sync, real_replace = [], os.fsync, os.replace

    def fsync(handle):
        steps.append("file")
        real_sync(handle)

    def replace(source, target):
        steps.append("manifest" if str(target).endswith(MANIFEST) else "body")
        real_replace(source, target)

    executor = _executor(tmp_path, lambda path, payload: (503, {"ok": False}))
    with mock.patch.object(pending.os, "fsync", fsync), mock.patch.object(pending.os, "replace", replace), \
            mock.patch.object(OracleMeshExecutor, "_sync_directory", staticmethod(lambda folder: steps.append("folder"))):
        assert executor.submit(_dispatch(), _outcome())["resend_pending"] is True
    assert steps == ["file", "body", "file", "manifest", "folder"]


@pytest.mark.parametrize("kind", ["command", "desktop"])
def test_by_default_the_copy_is_on_disk_before_the_post(tmp_path, monkeypatch, kind):
    monkeypatch.delenv(pending.PERSIST_BESIDE_SUBMIT_ENV, raising=False)
    seen = []

    def transport(path, payload):
        seen.append((tmp_path / MANIFEST).exists())
        return 200, {"ok": True}

    assert _executor(tmp_path, transport).submit(_dispatch(kind), _outcome(kind))["ok"] is True
    assert seen == [True]


@pytest.mark.parametrize("kind", ["command", "desktop"])
def test_beside_the_server_has_the_result_while_the_disk_still_writes(tmp_path, beside, slow_disk, kind):
    posted, reports = threading.Event(), []

    def transport(path, payload):
        posted.set()
        return 200, {"ok": True}

    executor = _executor(tmp_path, transport)
    worker = threading.Thread(
        target=lambda: reports.append(executor.submit(_dispatch(kind), _outcome(kind))), daemon=True)
    worker.start()
    assert posted.wait(WAIT), "the post waited for the disk"
    assert not (tmp_path / MANIFEST).exists() and executor._pending is not None and reports == []
    slow_disk.set()
    worker.join(WAIT)
    assert reports[0]["ok"] is True
    # The copy that landed after the server took the result does not stay behind.
    assert executor._pending is None and list(tmp_path.iterdir()) == []


def _down(path, payload):
    raise OracleMeshChannelRefused("down")


@pytest.mark.parametrize("answer", [lambda path, payload: (503, {"ok": False}), _down], ids=["refused", "down"])
def test_beside_a_result_the_server_did_not_take_is_held_and_survives_a_restart(tmp_path, beside, answer):
    executor = _executor(tmp_path, answer)
    report = executor.submit(_dispatch(), _outcome())
    assert report["resend_pending"] is True and "persist_error" not in report
    manifest = json.loads((tmp_path / MANIFEST).read_text(encoding="utf-8"))
    assert (tmp_path / manifest["body_name"]).read_bytes() == BODY
    sent = []

    def accepts(path, payload):
        sent.append(payload["content_utf8"])
        return 200, {"ok": True}

    again = _executor(tmp_path, accepts)
    assert again.load_pending() is True
    assert again.resend_pending_result()["ok"] is True
    assert sent == [BODY.decode("utf-8")] and list(tmp_path.iterdir()) == []


def test_beside_the_copy_does_not_need_the_server_to_answer(tmp_path, beside):
    """A stop in the middle of a slow post: the copy is already there for the next start."""
    held = []

    def transport(path, payload):
        for _ in range(int(WAIT * 100)):
            if (tmp_path / MANIFEST).exists():
                break
            threading.Event().wait(0.01)
        held.append((tmp_path / MANIFEST).exists())
        raise KeyboardInterrupt

    executor = _executor(tmp_path, transport)
    with pytest.raises(KeyboardInterrupt):
        executor.submit(_dispatch(), _outcome())
    assert held == [True]
    assert _executor(tmp_path, _accepted).load_pending() is True


def test_beside_a_failed_write_is_still_named(tmp_path, beside):
    def full(directory, name, payload):
        raise OSError(28, "No space left on device")

    executor = _executor(tmp_path, lambda path, payload: (503, {"ok": False}))
    executor._atomic_write = full
    report = executor.submit(_dispatch(), _outcome())
    assert report["persist_error"] == "OSError" and report["resend_pending"] is True


def test_beside_a_host_without_a_spare_thread_writes_first(tmp_path, beside):
    seen = []

    def transport(path, payload):
        seen.append((tmp_path / MANIFEST).exists())
        return 200, {"ok": True}

    with mock.patch.object(pending.threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
        assert _executor(tmp_path, transport).submit(_dispatch(), _outcome())["ok"] is True
    assert seen == [True]
