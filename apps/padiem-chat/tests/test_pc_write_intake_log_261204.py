"""#9400: the pc_write intake line carries the body's UTF-8 length, the mode and the ids; never the body,
the path or a hash of them. The file lane and the queue lane both write it through the same operation line."""
import json
import logging

from app.mcp_gateway_dispatch import _LOGGER, _log_operation

MARKER = "ZQX-BODY-MARKER-261204"
PATH = "G:/padiem/intake-check/notes.txt"


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


def _operation_lines(call):
    capture, old_level = _Capture(), _LOGGER.level
    _LOGGER.addHandler(capture)
    _LOGGER.setLevel(logging.INFO)
    try:
        call()
    finally:
        _LOGGER.removeHandler(capture)
        _LOGGER.setLevel(old_level)
    events = [json.loads(m) for m in capture.messages if '"event":"mcp_operation"' in m]
    return events, capture.messages


def _write_audit(content, **extra):
    arguments = {"path": PATH, "content": content}
    arguments.update(extra)
    return {"tool_name": "pc_write", "arguments": arguments,
            "identity": {"device_id": "dev_" + "a" * 32}, "approval_id": None}


def test_intake_line_names_the_byte_count_and_nothing_of_the_body():
    content = "가" * 66_666 + "ab" + MARKER              # Korean is three bytes each
    audit = _write_audit(content)
    events, messages = _operation_lines(lambda: _log_operation(audit, "requested"))
    assert len(events) == 1
    event = events[0]
    assert event["content_bytes"] == len(content.encode("utf-8"))
    assert event["mode"] == "overwrite" and event["status"] == "requested"
    assert "lane" not in event and "dispatch_id" not in event     # not known at intake
    text = "\n".join(messages)
    assert MARKER not in text and "가" not in text and PATH not in text


def test_the_queue_lane_adds_its_dispatch_id_and_lane_when_the_outcome_has_them():
    audit = _write_audit("x" * 1000, mode="append")
    outcome = {"status": "queued", "run_id": "chat_pcq_" + "c" * 32, "job_id": "dsp_" + "d" * 32}
    events, messages = _operation_lines(lambda: _log_operation(audit, "queued", outcome=outcome))
    event = events[0]
    assert event["content_bytes"] == 1000 and event["mode"] == "append"
    assert event["dispatch_id"] == "dsp_" + "d" * 32 and event["lane"] == "queue"
    assert PATH not in "\n".join(messages)


def test_the_file_lane_is_named_as_the_file_lane():
    audit = _write_audit("y" * 316)
    outcome = {"status": "queued", "run_id": "mcp_file_" + "e" * 32, "job_id": "dsp_" + "f" * 32}
    events, _ = _operation_lines(lambda: _log_operation(audit, "queued", outcome=outcome))
    assert events[0]["lane"] == "file_lane" and events[0]["content_bytes"] == 316


def test_a_large_body_is_counted_exactly():
    content = "x" * 2_000_000
    events, _ = _operation_lines(lambda: _log_operation(_write_audit(content), "requested"))
    assert events[0]["content_bytes"] == 2_000_000


def test_other_tools_keep_their_own_fields():
    audit = {"tool_name": "pc_shell", "arguments": {"command": "dir", "device": "dev"},
             "identity": {"device_id": "dev_" + "a" * 32}, "approval_id": None}
    events, _ = _operation_lines(lambda: _log_operation(audit, "requested"))
    assert events[0]["command_bytes"] == 3
    assert "content_bytes" not in events[0] and "lane" not in events[0]
