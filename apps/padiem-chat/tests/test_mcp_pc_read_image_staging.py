"""Tagged image/text decisions for resumable whole-file reads."""
import base64
import io
import random

import pytest
from PIL import Image

from _support import stored_read_fixture as fixture
from app import mcp_gateway_execution as execution


def _valid_png_envelope():
    pixels = random.Random(1075).randbytes(256 * 256 * 3)
    image = Image.frombytes("RGB", (256, 256), pixels)
    encoded = io.BytesIO()
    image.save(encoded, format="PNG")
    return "PADIEM_IMAGE_CONTENT:image/png:" + base64.b64encode(encoded.getvalue()).decode("ascii")


def test_explicit_text_envelope_is_staged_resumed_and_paged(monkeypatch):
    text = _valid_png_envelope()
    world = fixture._World(monkeypatch, text=text)
    world.queue.public["content_is_image"] = False
    # The authoritative public row wins over unrelated private metadata.
    private = {**world.queue.private, "content_is_image": True}
    monkeypatch.setattr(fixture.shell, "_authorize_job", fixture._returns(private))
    # Slow the fake queue so the real forwarding writer must yield and resume.
    monkeypatch.setattr(fixture, "PART_SECONDS", 30)

    async def unexpected_preview(*args, **kwargs):
        raise AssertionError("text must be staged, not sent to the Engine preview")

    monkeypatch.setattr(execution, "_resume_pc_files", unexpected_preview)
    first = world.shell_read(0, length=12000)
    assert first["status"] == "running"
    assert first["code"] == "pc_output_staging"
    assert 0 < first["staged_bytes"] < len(world.raw)

    parts, offset, page = [], 0, {}
    for _ in range(100):
        page = world.shell_read(offset, length=12000)
        if page["status"] == "running":
            assert page["code"] == "pc_output_staging"
            continue
        assert page["status"] == "completed", page
        assert page["offset"] == offset
        assert page["next_offset"] > offset
        parts.append(page["output"])
        offset = page["next_offset"]
        if page["eof"]:
            break
    assert page["eof"] is True
    assert "".join(parts) == text
    assert offset == len(world.raw)
    assert world.queue.appended == len(world.raw)


@pytest.mark.parametrize("prefixed", [False, True])
def test_explicit_image_never_enters_text_staging(monkeypatch, prefixed):
    text = _valid_png_envelope() if prefixed else "malformed image payload " * 12000
    world = fixture._World(monkeypatch, text=text)
    world.queue.public["content_is_image"] = True
    seen = []

    async def engine(**kwargs):
        from types import SimpleNamespace
        seen.append(world.queue.appends)
        return SimpleNamespace(answer='{"status":"running"}')

    world.engine.start = engine
    result = world.lookup()
    assert seen == [0]
    assert result["status"] == "running"
    assert result.get("code") != "pc_output_staging"
    assert world.queue.appended == 0


def test_lookup_reports_pending_then_finishes_explicit_text(monkeypatch):
    world = fixture._World(monkeypatch, text=_valid_png_envelope())
    world.queue.public["content_is_image"] = False
    monkeypatch.setattr(fixture, "PART_SECONDS", 30)
    seen = []

    async def engine(**kwargs):
        from types import SimpleNamespace
        seen.append(world.queue.appended)
        return SimpleNamespace(answer='{"status":"completed"}')

    world.engine.start = engine
    first = world.lookup()
    assert first["status"] == "running"
    assert first["code"] == "pc_output_staging"
    assert first["resume"] == {"tool": "pc_read", "argument": "job_id", "job_id": fixture.JOB}
    assert 0 < first["staged_bytes"] < len(world.raw)
    assert seen == []
    last = first
    for _ in range(10):
        last = world.lookup()
        if last["status"] == "completed":
            break
        assert last["code"] == "pc_output_staging"
    assert last["status"] == "completed"
    assert seen == [len(world.raw)]
    assert world.queue.appended == len(world.raw)


def test_explicit_text_does_not_bypass_original_digest_verification(monkeypatch):
    world = fixture._World(monkeypatch, text=_valid_png_envelope())
    world.queue.public.update(content_is_image=False, result_sha256="0" * 64)
    seen = []

    async def engine(**kwargs):
        from types import SimpleNamespace
        seen.append(world.queue.appended)
        return SimpleNamespace(answer='{"status":"running"}')

    world.engine.start = engine
    result = world.lookup()
    assert result["status"] == "running"
    assert seen == [0]
    assert world.queue.appended == 0
