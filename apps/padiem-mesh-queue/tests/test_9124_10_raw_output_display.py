"""#9124-10: 큐 저장소는 원본 바이트를 그대로 두고 읽을 때만 풀어 보여준다."""
from __future__ import annotations

import asyncio
import base64
import hashlib

from pc_output_store import PcOutputStore

OWNER = dict(user_id="usr_test", subject_id="subject-test", run_id="run-test",
             device_id="device-test")

CLIXML_DOC = (
    "#< CLIXML\r\n"
    '<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
    '<S S="Error">실패한 명령입니다</S></Objs>'
).encode("utf-8")


async def _upload(store, raw: bytes, source: str) -> str:
    begin = await store.begin_pc_output(
        **OWNER, source=source, size=len(raw),
        sha256=hashlib.sha256(raw).hexdigest())
    halfway = len(raw) // 2
    await store.append_pc_output(
        **OWNER, upload_id=begin["upload_id"], offset=0,
        data=base64.b64encode(raw[:halfway]).decode("ascii"))
    await store.append_pc_output(
        **OWNER, upload_id=begin["upload_id"], offset=halfway,
        data=base64.b64encode(raw[halfway:]).decode("ascii"))
    ref = await store.finish_pc_output(**OWNER, upload_id=begin["upload_id"])
    return ref["handle"]


async def _read_all(store, handle: str, length: int = 65_536) -> str:
    parts = []
    offset = 0
    while True:
        page = await store.read_pc_output(
            **OWNER, handle=handle, offset=offset, length=length)
        parts.append(page["content"])
        offset = page["next_offset"]
        if page["eof"]:
            return "".join(parts)


def test_stdout_and_stderr_uploads_stay_separate_and_readable(tmp_path):
    async def run():
        store = PcOutputStore(tmp_path)
        stdout_raw = "봄 공연 직캠\r\n".encode("cp949")
        stderr_raw = "안내\r\n".encode("cp949") + CLIXML_DOC + b"\r\n"
        stdout_handle = await _upload(store, stdout_raw, "stdout")
        stderr_handle = await _upload(store, stderr_raw, "stderr")
        assert stdout_handle != stderr_handle
        assert await _read_all(store, stdout_handle) == "봄 공연 직캠\r\n"
        shown_stderr = await _read_all(store, stderr_handle)
        assert "실패한 명령입니다" in shown_stderr
        assert "#< CLIXML" not in shown_stderr
        # 저장 파일 바이트는 업로드 원본과 같다.
        stored = sorted(
            path.read_bytes() for path in (tmp_path / "outputs").rglob("*.bin"))
        assert sorted([stdout_raw, stderr_raw]) == stored

    asyncio.run(run())


def test_search_hit_line_decodes_stored_cp949(tmp_path):
    async def run():
        store = PcOutputStore(tmp_path)
        raw = "봄 ABC 직캠\n".encode("cp949")
        handle = await _upload(store, raw, "stdout")
        found = await store.search_pc_output(**OWNER, handle=handle, query="ABC")
        assert found["hits"] == [{"offset": 3, "line": "봄 ABC 직캠"}]

    asyncio.run(run())
