"""#9442: prove native Worker chunks keep JS backing buffers without encoding."""
from __future__ import annotations

import sys
import types

import pytest

import fake_workers as fw
import voice_stt_contract as contract


class NativeChunk:
    """Simulates a JS Uint8Array proxy that cannot be copied into Python."""
    def __init__(self, size):
        self.byteLength = size

    def __bytes__(self):
        raise AssertionError("native JS buffer was unexpectedly copied")


class NativeReader:
    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.calls = 0
        self.releases = 0

    async def read(self):
        self.calls += 1
        if not self.chunks:
            return types.SimpleNamespace(done=True, value=None)
        return types.SimpleNamespace(done=False, value=self.chunks.pop(0))

    def releaseLock(self):
        self.releases += 1


class NativeRequest:
    def __init__(self, chunks, declared=None):
        self.reader = NativeReader(chunks)
        self.body = types.SimpleNamespace(getReader=lambda: self.reader)
        self.headers = (
            {"content-length": str(declared)} if declared is not None else {}
        )


@pytest.mark.asyncio
async def test_native_chunks_pass_to_multipart_without_python_bytes(monkeypatch):
    worker = fw.install_workers_module()
    fake_blob = types.SimpleNamespace(new=lambda pieces: pieces)
    monkeypatch.setitem(sys.modules, "js", types.SimpleNamespace(Blob=fake_blob))
    ffi = types.SimpleNamespace(to_js=lambda data: data)
    monkeypatch.setitem(sys.modules, "pyodide", types.ModuleType("pyodide"))
    monkeypatch.setitem(sys.modules, "pyodide.ffi", ffi)
    chunks = (NativeChunk(12_000_000), NativeChunk(13_000_000))
    request = NativeRequest(chunks)
    original, total = await worker._read_binary_audio(request)
    assert total == 25_000_000
    assert original[0] is chunks[0] and original[1] is chunks[1]
    assert request.reader.releases == 1
    lang, audio = contract.validate_binary_transcribe(
        original, "audio/webm", "ko", raw_size=total
    )
    assert lang == "ko" and audio.size == 25_000_000
    _, pieces = contract.groq_multipart_parts(
        "whisper-large-v3-turbo", audio, lang, "BOUNDARY"
    )
    assert any(piece is chunks[0] for piece in pieces)
    assert any(piece is chunks[1] for piece in pieces)
    blob_pieces = worker._provider_body(pieces)
    assert any(piece is chunks[0] for piece in blob_pieces)
    assert any(piece is chunks[1] for piece in blob_pieces)
    assert all(not isinstance(p, str) or "base64" not in p for p in blob_pieces)


@pytest.mark.asyncio
async def test_native_chunk_without_length_is_refused_at_exact_plus_one(monkeypatch):
    worker = fw.install_workers_module()
    monkeypatch.setitem(sys.modules, "js", types.SimpleNamespace(Blob=object()))
    chunks = (NativeChunk(12_000_000), NativeChunk(13_000_001))
    request = NativeRequest(chunks)
    with pytest.raises(contract.VoiceSttError) as err:
        await worker._read_binary_audio(request)
    assert err.value.code == "request_too_large"
    assert request.reader.calls == 2
    assert request.reader.releases == 1


@pytest.mark.asyncio
async def test_native_declared_length_is_rejected_before_reader(monkeypatch):
    worker = fw.install_workers_module()
    monkeypatch.setitem(sys.modules, "js", types.SimpleNamespace(Blob=object()))
    request = NativeRequest((), declared=contract.MAX_AUDIO_BYTES + 1)
    with pytest.raises(contract.VoiceSttError) as err:
        await worker._read_binary_audio(request)
    assert err.value.code == "request_too_large"
    assert request.reader.calls == 0
    assert request.reader.releases == 0
