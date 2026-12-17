"""#105: the browser send leaves only on a confirmed "not cancelled" answer."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from kagent import local_agent_meshcentral_command_port as port
from kagent import local_agent_meshcentral_staged_command as staged
from kagent.local_agent_oracle_mesh_executor import (
    CANCEL_PATH, CancelQueryUnavailable, OracleMeshDispatch, OracleMeshExecutor,
)

DISPATCH = "dsp_" + "8" * 32
NODE = "node/fixture/pc"
COMMAND = "Write-Output 'fixture'"


class _ProbeTimeout(TimeoutError):
    """A cancel lookup that did not come back in time."""


def _raising(error):
    def probe():
        raise error
    return probe


UNCONFIRMED = [
    _raising(RuntimeError("fixture cancel lookup failed")),
    _raising(_ProbeTimeout("fixture cancel lookup timed out")),
    lambda: None,
    lambda: 0,
    lambda: 1,
    lambda: "false",
    lambda: [],
]
UNCONFIRMED_IDS = ["error", "timeout", "none", "zero", "one", "string-false", "empty-list"]


def _buffered_port(run):
    return port.MeshCentralCliCommandPort(
        meshctrl_js="unused.js", url="wss://example.invalid", login_user="fixture",
        password_provider=lambda: "fixture", command_runner=run, host_tag="test",
    )


@pytest.mark.parametrize("probe", UNCONFIRMED + [None], ids=UNCONFIRMED_IDS + ["no-probe"])
def test_buffered_browser_run_is_refused_without_a_confirmed_answer(probe):
    calls = []

    def run(*args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout=b"")

    with pytest.raises(port.MeshCentralCommandRefused, match="browser cancel check was not confirmed") as refused:
        _buffered_port(run).run_command(
            node_ref=NODE, command=COMMAND, dispatch_id=DISPATCH, browser_job_required=True,
            session_lane=False, cancel_probe=probe,
        )
    assert refused.value.stage_code == "cancel_query_unconfirmed"
    assert calls == [], "the command reached the runner on an unconfirmed cancel answer"


def _recorded_rounds(outcomes):
    calls = []

    def run_round(script):
        calls.append(script)
        return SimpleNamespace(termination="exited", exit_code=0, output=outcomes(len(calls)))
    return calls, run_round


@pytest.mark.parametrize("probe", UNCONFIRMED + [None], ids=UNCONFIRMED_IDS + ["no-probe"])
def test_browser_staging_sends_no_round_without_a_confirmed_answer(probe):
    calls, run_round = _recorded_rounds(lambda _: b"")
    with pytest.raises(staged.StagedDeliveryFailed) as failed:
        staged.stage_command(run_round, COMMAND, cancelled=probe, browser_cleanup=lambda _: None)
    assert failed.value.code == "cancel_query_unconfirmed"
    assert calls == [], "a staging round was sent on an unconfirmed cancel answer"


def test_browser_staging_sends_once_confirmed_not_cancelled():
    asks = []

    def probe():
        asks.append(True)
        return False

    parts, _digest = staged.pieces(COMMAND, piece_chars=None)
    answers = [b"PADIEM_STAGE_OK:scope"] + [
        ("PADIEM_STAGE_OK:%d" % offset).encode("ascii")
        for offset in _offsets(parts)
    ]
    calls, run_round = _recorded_rounds(lambda n: answers[n - 1])
    loader, returned = staged.stage_command(
        run_round, COMMAND, cancelled=probe, browser_cleanup=lambda _: None,
    )
    assert returned and "[scriptblock]::Create" in loader
    assert len(calls) == 1 + len(parts), "one prepare round, then each piece exactly once"
    assert asks, "every send decision asks for the confirmation"


def _offsets(parts):
    total = 0
    for part in parts:
        total += len(part)
        yield total


def _dispatch():
    return OracleMeshDispatch(
        dispatch_id=DISPATCH, nonce="fixture", node_ref=NODE, file_path="command",
        command_id="fixture", run_id="run-fixture", kind="command", command_text=COMMAND,
    )


def _executor(transport):
    return OracleMeshExecutor(
        chat_origin="https://example.invalid", channel_secret="fixture-only" * 2,
        read_port=SimpleNamespace(read_bytes=lambda **_: pytest.fail("unexpected read")),
        command_port=SimpleNamespace(run_command=lambda **_: None), transport=transport,
    )


@pytest.mark.parametrize("status, body", [
    (503, {"ok": False, "error": {"code": "oracle_mesh_cancel_unavailable"}}),
    (500, {"ok": False, "error": {"code": "fixture_error"}}),
    (200, {"ok": True}),
    (200, {"ok": False, "cancelled": False}),
    (200, {"ok": True, "cancelled": "false"}),
    (200, {"ok": True, "cancelled": 0}),
    (200, ["ok"]),
], ids=["unavailable", "server-error", "no-flag", "ok-false", "string-flag", "int-flag", "not-object"])
def test_executor_cancel_probe_raises_when_the_answer_is_not_a_decision(status, body):
    probe = _executor(lambda path, _payload: (status, body))._cancel_probe(_dispatch())
    with pytest.raises(CancelQueryUnavailable):
        probe()


def test_executor_cancel_probe_raises_when_the_channel_fails():
    def transport(path, _payload):
        raise OSError("fixture channel down")

    probe = _executor(transport)._cancel_probe(_dispatch())
    with pytest.raises(CancelQueryUnavailable):
        probe()


def test_executor_cancel_probe_returns_only_the_confirmed_boolean():
    seen = []

    def transport(path, payload):
        seen.append((path, payload))
        return 200, {"ok": True, "cancelled": False}

    probe = _executor(transport)._cancel_probe(_dispatch())
    assert probe() is False
    assert seen == [(CANCEL_PATH, {"dispatch_id": DISPATCH})]

    # A 200 body with an explicit boolean decision is the confirmed answer even
    # when it carries no ok flag beside it.
    bare = _executor(lambda path, payload: (200, {"cancelled": False}))
    assert bare._cancel_probe(_dispatch())() is False

    stopped = _executor(lambda path, payload: (200, {"ok": True, "cancelled": True}))
    assert stopped._cancel_probe(_dispatch())() is True


def test_executor_cancel_probe_without_a_dispatch_id_is_unconfirmed():
    missing = OracleMeshDispatch(
        dispatch_id="", nonce="fixture", node_ref=NODE, file_path="command",
        command_id="fixture", run_id="run-fixture", kind="command", command_text=COMMAND,
    )
    probe = _executor(lambda *_: pytest.fail("no dispatch id may not be queried"))._cancel_probe(missing)
    with pytest.raises(CancelQueryUnavailable):
        probe()
