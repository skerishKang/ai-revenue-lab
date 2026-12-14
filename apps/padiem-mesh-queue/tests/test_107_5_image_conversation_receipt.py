"""Image classification affects conversation projection, never the verified receipt."""
import asyncio
import base64
import hashlib
from pathlib import Path
import random
import struct
import sys
import zlib

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))
from queue_result_attempt_support import (
    CONV, OWNER, _attempts, _claim, _messages, _post, _wire, result_stack,
)


def _png_chunk(kind, payload):
    checksum = zlib.crc32(kind + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", checksum)


def _envelope(side):
    pixels = random.Random(side).randbytes(side * side * 3)
    stride = side * 3
    scanlines = b"".join(b"\0" + pixels[row:row + stride] for row in range(0, len(pixels), stride))
    header = struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0)
    png = (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", header)
           + _png_chunk(b"IDAT", zlib.compress(scanlines)) + _png_chunk(b"IEND", b""))
    return "PADIEM_IMAGE_CONTENT:image/png:" + base64.b64encode(png).decode("ascii")


@pytest.mark.parametrize("side", [2, 1000], ids=["small", "large"])
@pytest.mark.parametrize("valid", [True, False], ids=["valid", "invalid"])
def test_tagged_read_keeps_verified_original_out_of_every_message(result_stack, side, valid):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            text = _envelope(side) if valid else "PADIEM_IMAGE_CONTENT:image/png:" + "INVALID-SECRET-" * (1 if side == 2 else 300000)
            wire = {**_wire(dispatch_id, text), "content_is_image": True}
            accepted = await _post(system, wire)
            assert accepted.status_code == 200, accepted.text
            assert accepted.json()["appended"] is True
            [attempt] = _attempts(system)
            stored = await system.history.read_oracle_mesh_original(
                user_id=OWNER, dispatch_id=dispatch_id, conversation_id=CONV,
                message_id=attempt["original_message_id"], attempt_ref=accepted.json()["receiptId"],
            )
            assert stored == (text.encode(), hashlib.sha256(text.encode()).hexdigest())
            assert attempt["result_sha256"] == wire["content_sha256"]
            messages = _messages(system)
            assert len(messages) == 1
            assert messages[0] == "PC 파일 읽기 결과: 이미지 원문이 보관되었습니다."
            assert len(messages[0]) < 500
            assert "이미지" in messages[0]
            assert "PADIEM_IMAGE_CONTENT" not in messages[0]
            assert text[31:95] not in messages[0]
    asyncio.run(scenario())


@pytest.mark.parametrize("flag", [False, None], ids=["false", "absent"])
def test_large_untagged_read_matches_main(result_stack, flag):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            text = "PADIEM_IMAGE_CONTENT:image/png:" + "LEGACY-CONTENT-" * 300000
            wire = _wire(dispatch_id, text)
            if flag is not None:
                wire["content_is_image"] = flag
            accepted = await _post(system, wire)
            assert accepted.status_code == 200, accepted.text
            [message] = _messages(system)
            # Recorded from HEAD's unmodified result projection through this
            # same receipt/storage stack; only the random dispatch id differs.
            normalized = message.replace(dispatch_id, "DISPATCH_ID")
            assert hashlib.sha256(normalized.encode()).hexdigest() == (
                "a9827dbb093cc4270cfe613cc17f1533eff7350cceb9fb9c1a8bf0c7ab00e09a"
            )
    asyncio.run(scenario())


@pytest.mark.parametrize("flag", [False, None], ids=["false", "absent"])
def test_untagged_read_remains_literal(result_stack, flag):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            text = _envelope(2)
            wire = _wire(dispatch_id, text)
            if flag is not None:
                wire["content_is_image"] = flag
            accepted = await _post(system, wire)
            assert accepted.status_code == 200, accepted.text
            [message] = _messages(system)
            assert message == "PC 파일 읽기 결과\n--- 출력 1/1 시작 ---\n" + text + "\n--- 출력 끝 ---"
    asyncio.run(scenario())
