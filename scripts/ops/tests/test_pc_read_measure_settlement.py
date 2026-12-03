"""Offline settlement contract for the scheduled pc_read metrics probe."""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import pathlib


REPO = pathlib.Path(__file__).resolve().parents[3]
JOB_ID = "dsp_" + "a" * 32


def _load_measure():
    spec = importlib.util.spec_from_file_location(
        "pc_read_measure_settlement", REPO / "scripts" / "ops" / "pc_read_measure.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _reply(status, *, started, ended, job_id=None, code=None, error=None, http=200):
    return {
        "started_at": "2026-12-04T00:00:00.000Z",
        "started_epoch": started,
        "ended_epoch": ended,
        "http_status": http,
        "request_id": "submission-request",
        "error": error,
        "elapsed_ms": round((ended - started) * 1000, 1),
        "call_status": status,
        "call_code": code,
        "content_head20": "probe-content" if status == "completed" else None,
        "job_id": job_id,
    }


def _run(monkeypatch, tmp_path, replies):
    measure = _load_measure()
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "comp1.token").write_text("offline-test-token", encoding="utf-8")
    (config_dir / "paths.json").write_text(
        json.dumps({"comp1": "C:/probe.txt"}), encoding="utf-8",
    )
    store = tmp_path / "metrics.jsonl"
    args = argparse.Namespace(
        config_dir=str(config_dir), device="comp1", label="timer", path=None,
        store=str(store),
    )
    sent = []
    submitted_end_epoch = replies[0]["ended_epoch"]
    virtual = [0.0]

    def fake_tools_call(_token, arguments, **_kwargs):
        sent.append(dict(arguments))
        if replies:
            return replies.pop(0)
        return _reply("running", started=submitted_end_epoch,
                      ended=submitted_end_epoch, job_id=JOB_ID)

    monkeypatch.setattr(measure, "_tools_call", fake_tools_call)
    original_continue = measure.continue_probe

    def fake_continue(token, job_id, **kwargs):
        monkeypatch.setattr(
            measure, "_tools_call",
            lambda _token, _arguments, **_kwargs: fake_tools_call(token, {"job_id": job_id}),
        )
        try:
            return original_continue(
                token, job_id, **kwargs,
                clock=lambda: virtual[0],
                sleep=lambda seconds: virtual.__setitem__(0, virtual[0] + seconds),
            )
        finally:
            monkeypatch.setattr(measure, "_tools_call", fake_tools_call)

    monkeypatch.setattr(measure, "continue_probe", fake_continue)
    monkeypatch.setattr(measure.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(measure, "read_journal", lambda _since: [])
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        rc = measure.cmd_run(args)
    return rc, json.loads(stdout.getvalue()), sent, store


def test_queued_then_completed_is_success_with_submission_to_completion_elapsed(
    monkeypatch, tmp_path,
):
    rc, row, sent, _store = _run(monkeypatch, tmp_path, [
        _reply("queued", started=10.0, ended=12.0, job_id=JOB_ID),
        _reply("completed", started=13.0, ended=15.0, job_id=JOB_ID),
    ])

    assert rc == 0
    assert row["outcome"] == "success"
    assert row["call_status"] == "completed"
    assert row["elapsed_ms"] == 5000.0
    assert sent == [{"path": "C:/probe.txt"}, {"job_id": JOB_ID}]


def test_running_then_failed_preserves_the_failure_code(monkeypatch, tmp_path):
    rc, row, sent, _store = _run(monkeypatch, tmp_path, [
        _reply("running", started=20.0, ended=21.0, job_id=JOB_ID),
        _reply("failed", started=22.0, ended=23.0, job_id=JOB_ID,
               code="pc_read_denied"),
    ])

    assert rc == 1
    assert row["outcome"] == "failed"
    assert row["reason_code"] == "pc_read_denied"
    assert row["call_status"] == "failed"
    assert sent == [{"path": "C:/probe.txt"}, {"job_id": JOB_ID}]


def test_unsettled_job_is_recorded_as_timeout(monkeypatch, tmp_path):
    rc, row, sent, _store = _run(monkeypatch, tmp_path, [
        _reply("queued", started=30.0, ended=31.0, job_id=JOB_ID),
        _reply("running", started=32.0, ended=33.0, job_id=JOB_ID),
    ])

    assert rc == 1
    assert row["outcome"] == "timeout"
    assert row["reason_code"] == "timeout"
    assert row["call_status"] == "running"
    assert sent[0] == {"path": "C:/probe.txt"}
    assert len(sent) > 1
    assert all(arguments == {"job_id": JOB_ID} for arguments in sent[1:])


def test_first_completed_reply_is_success_without_continuation(monkeypatch, tmp_path):
    rc, row, sent, _store = _run(monkeypatch, tmp_path, [
        _reply("completed", started=40.0, ended=41.0),
    ])

    assert rc == 0
    assert row["outcome"] == "success"
    assert row["call_status"] == "completed"
    assert row["elapsed_ms"] == 1000.0
    assert sent == [{"path": "C:/probe.txt"}]
