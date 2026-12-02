"""#9124 item 11 part 2: the executor answers one page request with one short exchange.

A page request is a read-only command the poll projection names. The executor never
runs the command text of such a request, keeps the exchange to one console line, and
hands the reply body to the server unchanged.
"""

from __future__ import annotations

from contextlib import nullcontext

import pytest

from kagent.local_agent_meshcentral_command_port import MeshCentralCommandOutcome
from kagent.local_agent_meshcentral_detached import detached_output_page_script
from kagent.local_agent_output_page import (
    OutputPageRefused,
    polled_output_page,
    run_output_page,
)

JOB = "dsp_" + "e" * 32
PAGE = {"job_id": JOB, "offset": 6, "length": 4}


class _Port:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    def run_command(self, **options):
        self.calls.append(options)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class _Executor:
    def __init__(self, port):
        self._command_port = port

    def _console_lock(self, node_ref):
        return nullcontext()


def _flags(**overrides):
    values = dict(kind="command", background=False, read_only=True)
    values.update(overrides)
    return values


def test_the_page_projection_is_checked_by_shape():
    assert polled_output_page(dict(PAGE), **_flags()) == PAGE
    assert polled_output_page(None, **_flags(read_only=False)) is None
    refused = [
        (dict(PAGE), _flags(kind="read")),
        (dict(PAGE), _flags(background=True)),
        (dict(PAGE), _flags(read_only=False)),
        ({**PAGE, "extra": 1}, _flags()),
        ({**PAGE, "offset": -1}, _flags()),
        ({**PAGE, "offset": True}, _flags()),
        ({**PAGE, "length": 65537}, _flags()),
        ({**PAGE, "job_id": "dsp_../x"}, _flags()),
        ("not a page", _flags()),
    ]
    for supplied, flags in refused:
        with pytest.raises(OutputPageRefused):
            polled_output_page(supplied, **flags)


def test_a_page_is_one_read_only_exchange_and_never_runs_the_command_text():
    port = _Port(MeshCentralCommandOutcome("exited", 0, b"PADIEM_DETACHED_PART:6:10:YWJjZA=="))
    result = run_output_page(_Executor(port), node_ref="node//pc", page=PAGE)
    assert result == ("exited", 0, b"PADIEM_DETACHED_PART:6:10:YWJjZA==")
    assert len(port.calls) == 1
    script = port.calls[0]["command"]
    assert script == detached_output_page_script(JOB, 6, 4)
    assert "Remove-Item" not in script
    assert port.calls[0]["node_ref"] == "node//pc"


@pytest.mark.parametrize("termination", ["timed_out", "no_reply", "not_executed"])
def test_an_exchange_without_an_answer_returns_that_answer_and_no_body(termination):
    port = _Port(MeshCentralCommandOutcome(termination, None, b"partial"))
    assert run_output_page(_Executor(port), node_ref="n", page=PAGE) == (termination, None, b"")


def test_a_port_error_is_an_answer_not_an_exception():
    port = _Port(RuntimeError("transport down"))
    assert run_output_page(_Executor(port), node_ref="n", page=PAGE) == ("no_reply", None, b"")


def test_a_missing_command_port_is_refused_before_any_exchange():
    class _NoPort:
        _command_port = None

    with pytest.raises(OutputPageRefused):
        run_output_page(_NoPort(), node_ref="n", page=PAGE)


def test_the_page_script_is_built_for_the_named_job_only():
    text = detached_output_page_script(JOB, 6, 4)
    assert JOB[4:] in text and "$pos=6" in text and "$cap=4" in text
