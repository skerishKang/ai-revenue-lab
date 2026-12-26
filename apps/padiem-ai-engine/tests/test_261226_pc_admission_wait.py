"""One PC question waits for the far usage authority once, before the PC works, and never after the answer.

The authority's own store, the HTTPS binding, the admission adapter, the Engine service, its PC driver and its
database are the real ones. The model and the signed Chat callback are stand-ins.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

from app import usage_receipt_outbox as outbox_module
from app.idempotency_binding import CloudflareD1IdempotencyAdapter
from app.idempotency_identity import wrap_idempotency_adapter
from app.usage_receipt_outbox import UsageReceiptOutbox
from tests.admission_authority_rig import DELAY, Authority, adapter_to, binding_to, database_at
from tests.test_5015_chat_pc_wire_admission import FILES_PAYLOAD
from tests.test_5574_pc_read_boundary_end_to_end import _FakePcEndpoint, _ScriptedModel
from tests.test_6460_pc_action_driver import _service as _production_service

ANSWER = "폴더에 notes.txt가 있습니다."
LISTING = {"action": "tool", "tool_id": "claw.pc.list_files", "arguments": {"path": "."}}
KEY = {"trace_id": FILES_PAYLOAD["trace_id"], "idempotency_key": "one-question"}


class Pc(_FakePcEndpoint):
    def __init__(self):
        super().__init__()
        self.commanded: list[float] = []
        self.hold: asyncio.Event | None = None

    async def fetch(self, request):
        if json.loads(request.body)["mode"] == "dispatch":
            self.commanded.append(time.time())
        response = await super().fetch(request)
        if self.hold is not None and json.loads(request.body)["mode"] == "command_status":
            await self.hold.wait()
        return response


class Engine:
    """The host's Engine: a service, its database file and what it writes down for later."""

    def __init__(self, authority, path, *, outbox=True, turns=1):
        self.pc, self.database, self.binding = Pc(), database_at(path), binding_to(authority.port)
        self.outbox = UsageReceiptOutbox.for_binding(self.database, self.binding) if outbox else None
        steps = [json.dumps(step, ensure_ascii=False) for step in (LISTING, {"action": "complete", "answer": ANSWER})]
        self.service = _production_service(_ScriptedModel(steps * turns), self.pc)
        self.service._admission_adapter = adapter_to(self.binding)
        self.service._usage_receipt_outbox = self.outbox
        self.service._idempotency_adapter = wrap_idempotency_adapter(CloudflareD1IdempotencyAdapter(self.database))

    async def ask(self, **context):
        payload = deepcopy(FILES_PAYLOAD)
        if context:
            payload["execution_context"] = context
        started = time.time()
        response = await self.service.orchestrate_payload(payload)
        self.asked, self.answered = started, time.time()
        return response

    def waiting(self):
        return [row[0] for row in self.database.connection.execute(
            "SELECT state FROM padiem_engine_idempotency WHERE app_id='p01-usage-receipt'")]


async def until(true, seconds=5.0):
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, "it did not happen in time"
        await asyncio.sleep(0.01)


def said(response):
    assert response.status_code == 200, response.body
    return response.body["orchestration"]["execution"]["answer"]


async def test_the_answer_waits_for_one_trip_and_its_receipt_follows(tmp_path):
    async with Authority() as authority:
        engine = Engine(authority, tmp_path / "engine.db", turns=2)
        assert said(await engine.ask()) == ANSWER
        print("WAIT question seconds=%.2f trips=%s" % (engine.answered - engine.asked, authority.methods()))
        assert authority.methods() == ["admit_usage"] and engine.waiting() == ["reserved"]
        assert engine.pc.commanded[0] >= authority.calls[0][2]
        await until(lambda: engine.waiting() == [])
        assert said(await engine.ask()) == ANSWER
        await until(lambda: engine.waiting() == [])
        assert authority.methods() == ["admit_usage", "record_usage"] * 2
        assert authority.connections == 1
        assert authority.reservations() == 2 and authority.events() == ["succeeded"] * 2


async def test_without_a_place_to_write_it_down_the_answer_waits_as_before(tmp_path):
    async with Authority() as authority:
        engine = Engine(authority, tmp_path / "engine.db", outbox=False)
        assert said(await engine.ask()) == ANSWER
        print("WAIT question seconds=%.2f trips=%s" % (engine.answered - engine.asked, authority.methods()))
        assert authority.methods() == ["admit_usage", "record_usage"]
        assert engine.answered >= authority.calls[1][2]


async def test_a_receipt_that_cannot_be_written_down_is_sent_before_the_answer(tmp_path):
    async with Authority() as authority:
        engine = Engine(authority, tmp_path / "engine.db")
        engine.outbox._database = database_at(tmp_path / "other.db")
        engine.outbox._database.connection.execute("DROP TABLE padiem_engine_idempotency")
        assert said(await engine.ask()) == ANSWER
        assert authority.events() == ["succeeded"]


@pytest.mark.parametrize("ending, status", [("over", 403), ("503", 503), ("cut", 503)])
async def test_nothing_reaches_the_pc_without_the_authoritys_word(tmp_path, ending, status):
    async with Authority(allowed=ending != "over") as authority:
        if ending != "over":
            authority.ends["admit_usage"] = [ending]
        engine = Engine(authority, tmp_path / "engine.db")
        response = await engine.ask()
        assert response.status_code == status
        await asyncio.sleep(2 * DELAY)  # nor does anything set off meanwhile arrive late
        assert engine.pc.legs == [] and engine.waiting() == [] and authority.events() == []
        # The next question asks for itself: a word given or refused before is not used again.
        authority.allowed = False
        assert (await engine.ask()).status_code == 403
        assert engine.pc.legs == [] and authority.methods()[-1] == "admit_usage"


async def test_a_slow_authority_keeps_the_pc_waiting(tmp_path):
    async with Authority(delay=1.0) as authority:
        engine = Engine(authority, tmp_path / "engine.db")
        asking = asyncio.ensure_future(engine.ask())
        await asyncio.sleep(0.8)
        assert engine.pc.legs == []
        assert said(await asking) == ANSWER
        assert engine.pc.commanded[0] >= authority.calls[0][2]


async def test_a_cancelled_question_is_counted_once_as_cancelled(tmp_path):
    async with Authority() as authority:
        engine = Engine(authority, tmp_path / "engine.db")
        engine.pc.hold = asyncio.Event()
        asking = asyncio.ensure_future(engine.ask())
        await until(lambda: "command_status" in engine.pc.modes)
        asking.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asking
        await until(lambda: authority.events() == ["cancelled"])
        await until(lambda: engine.waiting() == [])
        assert authority.reservations() == 1


async def test_the_same_question_sent_twice_is_one_usage(tmp_path):
    async with Authority() as authority:
        engine = Engine(authority, tmp_path / "engine.db")
        assert [said(await engine.ask(**KEY)) for _ in range(2)] == [ANSWER] * 2
        await until(lambda: engine.waiting() == [])
        assert engine.pc.ops == ["list"]
        assert authority.reservations() == 1 and authority.events() == ["succeeded"]


async def test_the_same_question_sent_twice_at_once_runs_and_counts_once(tmp_path):
    async with Authority() as authority:
        engine = Engine(authority, tmp_path / "engine.db")
        codes = sorted(answer.status_code for answer in await asyncio.gather(engine.ask(**KEY), engine.ask(**KEY)))
        await until(lambda: engine.waiting() == [])
        assert codes == [200, 409] and engine.pc.ops == ["list"]
        assert authority.reservations() == 1 and authority.events() == ["succeeded"]


@pytest.mark.parametrize("ending", ["503", "cut", "lost"])
async def test_a_receipt_that_got_no_answer_is_sent_again_and_counted_once(tmp_path, monkeypatch, ending):
    monkeypatch.setattr(outbox_module, "RETRY_SECONDS", (0.05,))
    async with Authority() as authority:
        authority.ends["record_usage"] = [ending, ending]
        engine = Engine(authority, tmp_path / "engine.db")
        assert said(await engine.ask()) == ANSWER
        await until(lambda: engine.waiting() == [])
        assert authority.events() == ["succeeded"]
        assert authority.methods().count("record_usage") == (1 if ending == "cut" else 3)


async def test_a_receipt_refused_for_good_is_kept_and_holds_up_no_other(tmp_path):
    async with Authority() as authority:
        authority.ends["record_usage"] = ["refused"]
        engine = Engine(authority, tmp_path / "engine.db", turns=2)
        assert said(await engine.ask()) == ANSWER
        await until(lambda: engine.waiting() == ["aborted"])
        assert said(await engine.ask()) == ANSWER
        await until(lambda: engine.waiting() == ["aborted"])
        await until(lambda: authority.events() == ["succeeded"])


#: Another process: it answers one question and is gone at once, as after a power cut.
DIES = """
import asyncio, os, sys
from types import SimpleNamespace
from tests.test_261226_pc_admission_wait import Engine, said
async def main():
    engine = Engine(SimpleNamespace(port=int(sys.argv[1])), sys.argv[2])
    said(await engine.ask())
    if sys.argv[3] == "sending":
        await asyncio.sleep(float(sys.argv[4]) / 2)
    print("ANSWERED", flush=True)
    os._exit(9)
asyncio.run(main())
"""


@pytest.mark.parametrize("moment", ["at-once", "sending"])
async def test_a_host_that_dies_after_the_answer_still_counts_it_once(tmp_path, moment):
    path = tmp_path / "engine.db"
    async with Authority() as authority:
        gone = await asyncio.to_thread(subprocess.Popen, [
            sys.executable, "-c", DIES, str(authority.port), str(path), moment, str(DELAY)],
            cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out, _ = await asyncio.to_thread(gone.communicate)
        assert gone.returncode == 9 and b"ANSWERED" in out, out.decode(errors="replace")
        await asyncio.sleep(2 * DELAY)
        assert authority.events() == (["succeeded"] if moment == "sending" else [])
        back = Engine(authority, path)
        assert back.waiting() == ["reserved"]
        back.outbox.start()
        await until(lambda: back.waiting() == [])
        assert authority.events() == ["succeeded"] and authority.reservations() == 1


async def test_a_host_that_stops_leaves_the_receipt_for_its_next_start(tmp_path):
    from app import local_admission_binding, local_runtime

    async with Authority() as authority:
        authority.ends["record_usage"] = ["503"]
        engine = Engine(authority, tmp_path / "engine.db")
        assert said(await engine.ask()) == ANSWER
        await until(lambda: "record_usage" in authority.methods())
        await engine.outbox.aclose()
        assert engine.waiting() == ["reserved"]

        # The real composition of the host, its start and its stop.
        bindings = local_runtime._local_bindings({
            local_runtime.DB_PATH_ENV: str(tmp_path / "engine.db"),
            local_admission_binding.ADMISSION_ORIGIN_ENV: "https://engine-admission.example",
            local_admission_binding.ADMISSION_SECRET_ENV: "s" * 40,
            local_admission_binding.KEEPWARM_SECONDS_ENV: "0"})
        bindings["CONTROL_PLANE_ENGINE_ADMISSION"]._client = engine.binding._client
        messages: asyncio.Queue = asyncio.Queue()
        sent: list[str] = []

        async def send(message):
            sent.append(message["type"])

        host = asyncio.ensure_future(local_runtime._lifespan(messages.get, send))
        messages.put_nowait({"type": "lifespan.startup"})
        await until(lambda: engine.waiting() == [])
        messages.put_nowait({"type": "lifespan.shutdown"})
        await host
        assert sent == ["lifespan.startup.complete", "lifespan.shutdown.complete"]
        assert authority.events() == ["succeeded"]


def test_only_a_host_with_a_database_and_an_authority_defers_receipts(tmp_path):
    from app import local_admission_binding, local_runtime

    admission = {local_admission_binding.ADMISSION_ORIGIN_ENV: "https://engine-admission.example",
                 local_admission_binding.ADMISSION_SECRET_ENV: "s" * 40}
    database = {local_runtime.DB_PATH_ENV: str(tmp_path / "engine.db")}
    for values, deferred in (({}, False), (admission, False), (database, False), ({**admission, **database}, True)):
        assert (outbox_module.BINDING_NAME in local_runtime._local_bindings(values)) is deferred
    local_runtime._RECEIPT_OUTBOXES.clear()
