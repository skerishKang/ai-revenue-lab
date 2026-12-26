"""작은 PC 결과는 디스크 확정을 적게 기다리고, 저장했다고 답한 것은 전원이 꺼져도 남는다.

``Disk``는 전원이 꺼진 뒤 남는 파일을 만든다. 파일 내용은 그 파일이 확정됐을 때만, 이름은 그 폴더가 확정됐을 때만
남는다. ``torn``이면 확정하지 않은 이름도 남고 그 내용은 비어 있다. 폴더 자체는 남는다고 본다.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))
from queue_result_attempt_support import CONV, NODE, OWNER as USER, RUN, _claim, _post, _wire, result_stack  # noqa: F401
from app.oracle_mesh_engine_output import _engine_pc_result_body
import padiem_ai_core.output_store as core
from pc_output_store import PcOutputStore

OWNER = dict(user_id="fixture-user", subject_id="fixture-subject", run_id="fixture-run", device_id="fixture-device")
SMALL = ("한글 결과 한 쪽\n" * 400).encode("utf-8")
LARGE = bytes(range(65, 91)) * 6000


class PowerCut(Exception):
    pass


class Disk:
    def __init__(self, monkeypatch, root, *, cut=None, fail=None):
        self.root, self.cut, self.fail = Path(root), cut, fail
        self.data, self.names, self.log = {}, {}, []
        monkeypatch.setattr(os, "fsync", self.fsync)
        monkeypatch.setattr(core, "_sync_directory", self.sync_folder)

    def files(self):
        return [path for path in self.root.rglob("*") if path.is_file() and ".account-locks" not in path.parts]

    def step(self, kind):
        if self.cut is not None and len(self.log) >= self.cut:
            raise PowerCut()
        if self.fail == kind:
            raise OSError("fixture disk error")
        self.log.append(kind)

    def fsync(self, descriptor):
        self.step("file")
        inode = os.fstat(descriptor).st_ino
        self.data[inode] = next(path for path in self.files() if path.stat().st_ino == inode).read_bytes()

    def sync_folder(self, folder):
        self.step("folder")
        folder = Path(folder)
        self.names = {path: inode for path, inode in self.names.items() if path.parent != folder}
        self.names.update({path: path.stat().st_ino for path in folder.iterdir() if path.is_file()})

    def after_power(self, target, *, torn):
        names = {**({path: path.stat().st_ino for path in self.files()} if torn else {}), **self.names}
        for folder in [path for path in self.root.rglob("*") if path.is_dir()]:
            (target / folder.relative_to(self.root)).mkdir(parents=True, exist_ok=True)
        for path, inode in names.items():
            (target / path.relative_to(self.root)).write_bytes(self.data.get(inode, b""))


def meta(raw):
    return dict(source="pc_tool", size=len(raw), sha256=hashlib.sha256(raw).hexdigest())


def encoded(raw):
    return [base64.b64encode(raw[at:at + core.PC_OUTPUT_PART_BYTES]).decode("ascii")
            for at in range(0, len(raw), core.PC_OUTPUT_PART_BYTES)]


async def upload(store, raw, *, per_call, answered):
    """Chat이 하는 순서 그대로: 시작, 이어 올리기, 마감. 답을 받은 것만 적는다."""
    begun = await store.begin_pc_output(**OWNER, **meta(raw))
    if "output_ref" not in begun:
        name, offset = begun["upload_id"], begun["offset"]
        while offset < len(raw):
            piece = raw[offset:offset + per_call]
            offset = (await store.append_pc_output_parts(
                **OWNER, upload_id=name, offset=offset, data=encoded(piece)))["offset"]
            answered["offset"] = offset
        begun = {"output_ref": await store.finish_pc_output(**OWNER, upload_id=name)}
        answered["ref"] = begun["output_ref"]
        await asyncio.gather(*list(store._receipt_tasks))
    return begun["output_ref"]


async def read_all(store, handle, size):
    text, offset = "", 0
    while offset < size:
        page = await store.read_pc_output(**OWNER, handle=handle, offset=offset, length=size)
        text, offset = text + page["content"], page["next_offset"]
    return text.encode("utf-8")


@pytest.mark.parametrize("torn", [False, True], ids=["unsynced-is-gone", "unsynced-is-empty"])
@pytest.mark.parametrize("raw, per_call", [
    (SMALL, len(SMALL)), (LARGE, 2 * core.PC_OUTPUT_PART_BYTES)], ids=["one-call", "several-calls"])
def test_whatever_was_answered_as_stored_survives_a_power_cut_at_any_moment(
        monkeypatch, tmp_path, raw, per_call, torn):
    cut, finished = 0, False
    while not finished:
        before, after = tmp_path / f"before-{cut}", tmp_path / f"after-{cut}"
        before.mkdir()
        answered = {"offset": 0}
        with monkeypatch.context() as patch:
            disk = Disk(patch, before, cut=cut)
            try:
                asyncio.run(upload(PcOutputStore(before), raw, per_call=per_call, answered=answered))
                finished = True
            except PowerCut:
                assert "ref" not in answered
        disk.after_power(after, torn=torn)

        async def restarted():
            store = PcOutputStore(after)
            if "ref" in answered:
                assert await read_all(store, answered["ref"]["handle"], len(raw)) == raw
            begun = await store.begin_pc_output(**OWNER, **meta(raw))
            assert "output_ref" in begun or begun["offset"] >= answered["offset"], (cut, begun, answered)
            again = {"offset": 0}
            ref = await upload(store, raw, per_call=per_call, answered=again)
            assert ref["size"] == len(raw) and await read_all(store, ref["handle"], len(raw)) == raw
            assert answered.get("ref", ref) == ref

        asyncio.run(restarted())
        cut += 1
    assert cut > 3


@pytest.mark.parametrize("torn", [False, True], ids=["unsynced-is-gone", "unsynced-is-empty"])
@pytest.mark.parametrize("raw, first", [
    (SMALL, len(SMALL)), (LARGE, 2 * core.PC_OUTPUT_PART_BYTES)], ids=["one-call", "several-calls"])
def test_an_answered_append_survives_a_power_cut_before_finish(monkeypatch, tmp_path, raw, first, torn):
    before, after = tmp_path / "before", tmp_path / "after"
    before.mkdir()

    async def appended():
        store = PcOutputStore(before)
        name = (await store.begin_pc_output(**OWNER, **meta(raw)))["upload_id"]
        return name, await store.append_pc_output_parts(
            **OWNER, upload_id=name, offset=0, data=encoded(raw[:first]))

    async def restarted(name):
        store = PcOutputStore(after)
        assert await store.begin_pc_output(**OWNER, **meta(raw)) == {"upload_id": name, "offset": first}
        ref = await upload(store, raw, per_call=first, answered={})
        assert await read_all(store, ref["handle"], len(raw)) == raw

    with monkeypatch.context() as patch:
        disk = Disk(patch, before)
        name, answer = asyncio.run(appended())
    assert answer == {"offset": first}
    disk.after_power(after, torn=torn)
    asyncio.run(restarted(name))


@pytest.mark.parametrize("raw", [SMALL, b""], ids=["text", "empty"])
def test_a_start_note_left_without_its_part_file_does_not_block_the_upload(tmp_path, raw):
    async def run():
        store = PcOutputStore(tmp_path)
        begun = await store.begin_pc_output(**OWNER, **meta(raw))
        next(tmp_path.glob("uploads/*/*.part")).unlink()
        assert await store.begin_pc_output(**OWNER, **meta(raw)) == begun
        ref = await upload(store, raw, per_call=len(raw), answered={})
        assert ref["size"] == len(raw) and await read_all(store, ref["handle"], len(raw)) == raw

    asyncio.run(run())


def test_a_one_call_result_waits_for_three_syncs_and_a_longer_one_for_what_it_always_did(monkeypatch, tmp_path):
    disk = Disk(monkeypatch, tmp_path)

    async def counted(call):
        before = len(disk.log)
        value = await call
        return value, disk.log[before:]

    async def run():
        store = PcOutputStore(tmp_path)
        begun, begin = await counted(store.begin_pc_output(**OWNER, **meta(SMALL)))
        name = begun["upload_id"]
        _, append = await counted(store.append_pc_output_parts(
            **OWNER, upload_id=name, offset=0, data=encoded(SMALL)))
        ref, finish = await counted(store.finish_pc_output(**OWNER, upload_id=name))
        page, read = await counted(store.read_pc_output(
            **OWNER, handle=ref["handle"], offset=0, length=len(SMALL)))
        _, receipts = await counted(asyncio.gather(*list(store._receipt_tasks)))
        assert page["content"].encode("utf-8") == SMALL
        assert (begin, append, finish, read, receipts) == ([], ["file", "folder", "folder"], [], [], [])
        assert await store.begin_pc_output(**OWNER, **meta(SMALL)) == {"output_ref": ref}

        name = (await store.begin_pc_output(**OWNER, **meta(LARGE)))["upload_id"]
        half = 2 * core.PC_OUTPUT_PART_BYTES
        for offset in (0, half):
            _, append = await counted(store.append_pc_output_parts(
                **OWNER, upload_id=name, offset=offset, data=encoded(LARGE[offset:offset + half])))
            assert append == ["file", "file", "folder"], "the part, then its checkpoint"
        _, finish = await counted(store.finish_pc_output(**OWNER, upload_id=name))
        assert finish == ["folder", "folder"]

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["file", "folder"])
def test_a_store_that_failed_is_not_answered_as_stored(monkeypatch, tmp_path, kind):
    async def run():
        store = PcOutputStore(tmp_path)
        name = (await store.begin_pc_output(**OWNER, **meta(SMALL)))["upload_id"]
        with monkeypatch.context() as patch:
            Disk(patch, tmp_path, fail=kind)
            for _ in range(2):
                with pytest.raises(OSError, match="disk error"):
                    await upload(store, SMALL, per_call=len(SMALL), answered={})
            with pytest.raises((OSError, ValueError)):
                await store.finish_pc_output(**OWNER, upload_id=name)
        assert not list(tmp_path.glob("uploads/*/*.done"))
        disk = Disk(monkeypatch, tmp_path)
        ref = await upload(store, SMALL, per_call=len(SMALL), answered={})
        assert "folder" in disk.log and await read_all(store, ref["handle"], len(SMALL)) == SMALL

    asyncio.run(run())


def test_wrong_bytes_in_one_call_are_never_published(tmp_path):
    async def run():
        store = PcOutputStore(tmp_path)
        name = (await store.begin_pc_output(**OWNER, **meta(SMALL)))["upload_id"]
        await store.append_pc_output_parts(**OWNER, upload_id=name, offset=0, data=encoded(SMALL[:-1] + b"?"))
        assert not list(tmp_path.glob("outputs/*/*.bin"))
        with pytest.raises(ValueError, match="integrity"):
            await store.finish_pc_output(**OWNER, upload_id=name)

    asyncio.run(run())


@pytest.mark.parametrize("remove", ["account", "run"])
@pytest.mark.parametrize("moment", ["published", "answered"])
def test_deleted_output_does_not_come_back(tmp_path, monkeypatch, remove, moment):
    async def run():
        store = PcOutputStore(tmp_path)
        late = []
        monkeypatch.setattr(store, "_schedule_finish_receipts", lambda *args: late.append(args))
        name = (await store.begin_pc_output(**OWNER, **meta(SMALL)))["upload_id"]
        await store.append_pc_output_parts(**OWNER, upload_id=name, offset=0, data=encoded(SMALL))
        if moment == "answered":
            await store.finish_pc_output(**OWNER, upload_id=name)
        if remove == "account":
            store.delete_account(OWNER["user_id"])
        else:
            store.forget_runs(OWNER["user_id"], [OWNER["run_id"]])
        for args in late:
            PcOutputStore._schedule_finish_receipts(store, *args)
        await asyncio.gather(*list(store._receipt_tasks), return_exceptions=True)
        with pytest.raises((ValueError, FileNotFoundError)):
            await store.read_pc_output(**OWNER, handle=name, offset=0, length=10)
        for call in (store.begin_pc_output(**OWNER, **meta(SMALL)),
                     store.finish_pc_output(**OWNER, upload_id=name)):
            with pytest.raises(ValueError, match="deleted"):
                await call
        for folder in ("outputs", "uploads"):
            assert not [path for path in (tmp_path / folder).rglob("*") if path.is_file()]

    asyncio.run(run())


@pytest.mark.parametrize("result_stack", ["queue"], indirect=True)
def test_one_list_page_through_chat_and_the_queue(result_stack, monkeypatch, tmp_path):
    text = json.dumps([{"Name": f"자료 {n}.xlsx", "Length": n} for n in range(300)], ensure_ascii=False)

    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system)
            assert (await _post(system, _wire(dispatch_id, text))).status_code == 200
            proxy = system.chat.state.history_store
            row = await proxy.get_oracle_mesh_dispatch_for_owner(user_id=USER, dispatch_id=dispatch_id)
            disk = Disk(monkeypatch, tmp_path / "outputs")

            async def result():
                body, error = await _engine_pc_result_body(
                    proxy, uid=USER, payload={"run_id": RUN, "subject_id": USER}, dispatch=row,
                    run={"conversation_id": CONV}, device_id=NODE, mode="result", limits=None)
                assert error is None, error.body
                return body["output_ref"]

            ref = await result()
            page = await proxy.read_pc_output(
                user_id=USER, subject_id=USER, run_id=RUN, device_id=NODE,
                handle=ref["handle"], offset=0, length=ref["size"])
            assert page["content"] == text and page["eof"] is True
            await asyncio.gather(*list(system.queue_state.pc_output_store._receipt_tasks))
            assert disk.log == ["file", "folder", "folder"]
            assert await result() == ref and len(disk.log) == 3, "asked again, nothing is stored twice"
            assert len(list((tmp_path / "outputs").glob("outputs/*/*.bin"))) == 1

    asyncio.run(asyncio.wait_for(scenario(), timeout=60))
