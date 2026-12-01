"""#28 — a transport failure must say whether the command may have run.

A pipe that was never opened is a safe retry; a request handed to the PC helper
whose reply was lost is not. The error code and the retry flag carry that.
"""
from __future__ import annotations

from kagent.local_agent_session_request import session_transport_failure


def test_unsent_failure_is_a_safe_retry():
    code = session_transport_failure({"shell": "pwsh"}, handed_over=False)
    assert code == "user_session_unavailable"


def test_handed_over_failure_is_not_safe_to_resend():
    code = session_transport_failure({"shell": "pwsh"}, handed_over=True)
    assert code == "user_session_outcome_uncertain"


def test_the_default_is_the_safe_side():
    # An unknown caller keeps the old code: never claim "already ran" without
    # evidence, and never claim "safe" once handed over.
    assert session_transport_failure({"shell": "bash"}) == "user_session_unavailable"
