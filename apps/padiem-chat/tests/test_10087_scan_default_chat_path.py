"""#10087: scan-page reads default to the ordinary multimodal chat route.

The old scan-only route stays available only through the explicit rollback
switch. The default request carries the page image as an image_url content
part, and failures end in the same closed PageReadResult as the old route.
"""
from __future__ import annotations

import base64
import json
from types import SimpleNamespace

import pytest

from app import pdfmd_scan_ocr as ocr
from app.document_convert_scan import (
    B14_SCAN_READ_PATH,
    CHAT_SCAN_READ_ENABLED_ENV,
    scan_page_reader,
)
from app.pdfmd_scan_ocr import (
    B14_CHAT_PATH,
    DEFAULT_B14_ORIGIN,
    ERROR_MODEL_MISMATCH,
    ERROR_RESPONSE_INVALID,
    READ_STATUS_FAILED,
    READ_STATUS_OK,
)

MODEL = "grade-synthetic/scan-text-model"
PROOF_SECRET = "synthetic-proof-secret-" + "z" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"scan-page"


def _reply(model=MODEL, content="판독 본문", finish="stop"):
    return 200, json.dumps({
        "model": model,
        "choices": [{"message": {"content": content}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 18},
    }).encode("utf-8")


def test_default_scan_read_uses_chat_path_and_sends_the_image(monkeypatch):
    seen = []

    def send(request, timeout):
        seen.append((request.full_url, json.loads(request.data), timeout))
        return _reply()

    monkeypatch.setattr(ocr, "_urlopen", send)
    reader = scan_page_reader(model=MODEL, proof_secret=PROOF_SECRET, environ={})
    result = reader.read_page(JPEG)

    assert result.status == READ_STATUS_OK
    assert len(seen) == 1
    url, payload, timeout = seen[0]
    assert url == DEFAULT_B14_ORIGIN + B14_CHAT_PATH
    assert timeout == 150.0
    assert payload["model"] == MODEL
    assert payload["stream"] is False and "tools" not in payload
    content = payload["messages"][0]["content"]
    assert content[0] == {"type": "text", "text": ocr.SCAN_OCR_PROMPT}
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"] == (
        "data:image/jpeg;base64," + base64.b64encode(JPEG).decode("ascii"))
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_explicit_false_keeps_the_old_scan_only_path(monkeypatch):
    urls = []

    def send(request, timeout):
        urls.append(request.full_url)
        return _reply()

    monkeypatch.setattr(ocr, "_urlopen", send)
    reader = scan_page_reader(
        model=MODEL, proof_secret=PROOF_SECRET,
        environ={CHAT_SCAN_READ_ENABLED_ENV: "false"},
    )
    assert reader.read_page(JPEG).status == READ_STATUS_OK
    assert urls == [DEFAULT_B14_ORIGIN + B14_SCAN_READ_PATH]


@pytest.mark.parametrize("case", [
    "http_error", "timeout", "invalid_json", "model_mismatch",
])
def test_default_failure_matches_the_old_path_result(monkeypatch, case):
    def response_for(path):
        if case == "http_error":
            return 503, b'{"error":{"code":"upstream_overloaded"}}'
        if case == "timeout":
            return 504, b'{"error":{"code":"upstream_timeout"}}'
        if case == "invalid_json":
            return 200, b"{not json"
        return _reply(model="other/model")

    seen = []

    def send(request, timeout):
        seen.append(request.full_url)
        return response_for(request.full_url)

    monkeypatch.setattr(ocr, "_urlopen", send)
    monkeypatch.setattr(ocr, "time", SimpleNamespace(monotonic=lambda: 42.0))
    default = scan_page_reader(
        model=MODEL, proof_secret=PROOF_SECRET, environ={},
    ).read_page(JPEG)
    legacy = scan_page_reader(
        model=MODEL, proof_secret=PROOF_SECRET,
        environ={CHAT_SCAN_READ_ENABLED_ENV: "false"},
    ).read_page(JPEG)

    assert default.status == READ_STATUS_FAILED
    assert default == legacy
    attempts = default.attempts
    assert seen == (
        [DEFAULT_B14_ORIGIN + B14_CHAT_PATH] * attempts
        + [DEFAULT_B14_ORIGIN + B14_SCAN_READ_PATH] * attempts
    )
    expected_code = {
        "http_error": "upstream_overloaded",
        "timeout": "upstream_timeout",
        "invalid_json": ERROR_RESPONSE_INVALID,
        "model_mismatch": ERROR_MODEL_MISMATCH,
    }[case]
    assert default.error_code == expected_code
