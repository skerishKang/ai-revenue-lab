"""The result payload this executor sends, built by the rules it shares with the server.

How captured bytes become text, and the payload around it, is ``padiem_ai_core.pc_result_text``.
"""
from __future__ import annotations

from padiem_ai_core import pc_result_text

from .local_agent_meshcentral_private_reader import MAX_READ_ENVELOPE_BYTES


def result_payload(dispatch, outcome) -> dict | None:
    """Return the result payload, or None for a read whose bytes are not UTF-8."""
    return pc_result_text.result_payload(dispatch, outcome, stream_bytes=MAX_READ_ENVELOPE_BYTES)
