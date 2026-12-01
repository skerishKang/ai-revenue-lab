"""#261202: the member PC stays online, the path and output reads need no probe, and the log says which PC.

The incident: with the periodic server-to-PC check off, a connected member PC read as offline for
two of every five minutes (its receipt was renewed every 308 s, the readers accept 180 s). These
tests run the real executor providers (sixteen workers, one clock) into the real presence
recorder and judge the stored receipt with the readers' own rule at every tick, with the switch
off. They also pin what the file and output paths do not depend on.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import kagent.local_agent_mesh_failover as failover
import kagent.local_agent_oracle_mesh_executor as executor_module
from kagent.local_agent_oracle_mesh_executor import POLL_PATH, OracleMeshExecutor

from app import mcp_device_selection, oracle_mesh_presence as presence
from app.claw_local_access_source import (
    MESH_PRESENCE_MAX_AGE_SECONDS, mesh_presence_connected, mesh_presence_online,
)
from app.mcp_gateway_execution import _pc_relative_inside_roots, _registered_folder_rows
from app.oracle_mesh_engine_output import _engine_pc_output_call
from app.oracle_mesh_read_return_routes import EXECUTION_MODE_MESH, _engine_pc_files_target

APP_DIR = Path(__file__).resolve().parents[1] / "app"
SECRET = "deployment-channel-secret-value-261202"
OWNER = "usr_member_261202"
MANAGED = ["node//managedone@Dd2cdFixture", "node//managedtwo@Dd2cdFixture", "node//managedthree@Dd2cdFixture"]
MEMBER = "node//memberpc@Dd2cdFixture"
BYSTANDER = "node//bystander@Dd2cdFixture"
START = datetime(2026, 12, 2, 0, 0, 0, tzinfo=timezone.utc)
STEP = 2.0
WORKERS = 16


class Clock:
    """One clock for the executor (monotonic) and the server (wall)."""

    def __init__(self):
        self.seconds = 0.0

    def monotonic(self):
        return 5000.0 + self.seconds

    def wall(self):
        return START + timedelta(seconds=self.seconds)


class FakeDateTime(datetime):
    clock = None

    @classmethod
    def now(cls, tz=None):
        return cls.clock.wall() if tz is None else cls.clock.wall().astimezone(tz)


class Store:
    """The presence receipts as the readers see them."""

    def __init__(self):
        self.rows = {}

    async def upsert(self, *, device_id, connected, received_at, credential_generation,
                     source, account_refs=None):
        self.rows[device_id] = {
            "device_id": device_id, "connected": connected, "received_at": received_at.isoformat(),
            "credential_generation": credential_generation, "source": source,
            "last_connected_at": received_at.isoformat() if connected else None,
            "account_refs": account_refs,
        }
        return True

    async def load(self, device_id):
        return self.rows.get(device_id)


class Directory:
    """The pairing links: the member PC and the managed PCs are paired, the bystander is not."""

    def __init__(self):
        self.linked = {MEMBER, *MANAGED}

    async def device_scope(self, *, device_id):
        if device_id not in self.linked:
            return None
        return {"device_id": device_id, "account_refs": [OWNER]}


def _server(store, directory):
    state = SimpleNamespace(
        mesh_device_presence_store=store, pc_device_pairing_store=directory,
        mesh_presence_generation_resolver=None, control_plane_identity_authority=None,
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


class Body:
    """A request that carries one beat the way the executor sends it."""

    def __init__(self, payload):
        self._raw = json.dumps(payload).encode("utf-8")
        self.headers = {"content-type": "application/json", "content-length": str(len(self._raw))}

    async def body(self):
        return self._raw


class Table:
    def __init__(self):
        self.rows = [
            {"id": node, "name": "PC %d pd-%08d" % (index, index), "conn": 1}
            for index, node in enumerate(MANAGED, start=1)
        ] + [
            {"id": MEMBER, "name": "MEMBER pd-00000009", "conn": 1},
            {"id": BYSTANDER, "name": "Somebody's laptop", "conn": 1},
        ]

    def listing(self):
        return [dict(row) for row in self.rows]

    def set_conn(self, device_id, value):
        for row in self.rows:
            if row["id"] == device_id:
                row["conn"] = value


class Stub:
    def read_bytes(self, *, node_ref, file_path, timeout_seconds):
        return b""


class World:
    """Executor workers -> beat bytes -> real recorder -> stored receipt, on one clock."""

    def __init__(self, monkeypatch):
        self.clock = Clock()
        FakeDateTime.clock = self.clock
        monkeypatch.setattr("time.monotonic", self.clock.monotonic)
        monkeypatch.setattr(presence, "datetime", FakeDateTime)
        self.table = Table()
        self.store = Store()
        self.directory = Directory()
        self.request = _server(self.store, self.directory)
        self.source = SimpleNamespace(device_scope=lambda *, device_id: None)
        self.refused = 0
        captured = {}

        def factory(**kwargs):
            captured.update(kwargs)
            raise StopIteration()

        # The switch is off: nothing here reads or sets MESH_QUEUE_PC_PROBE=on.
        env = {
            "MESH_FAILOVER_DEVICE_ID": ",".join(MANAGED), "MESH_QUEUE_PC_PROBE": "off",
            "ORACLE_MESH_PASSWORD_FILE": "fake", "ORACLE_MESH_CHANNEL_SECRET_FILE": "fake",
            "ORACLE_MESH_MESHCTRL_JS": "fake", "ORACLE_MESH_LOGIN_USER": "synthetic",
            "ORACLE_MESH_CHAT_ORIGIN": "https://chat.example.test",
        }
        table = self.table
        with patch.object(executor_module, "deployment_secret_password_provider",
                          return_value=lambda: "fake"), \
             patch.object(executor_module, "_read_secret_file", return_value=SECRET), \
             patch.object(executor_module, "make_oracle_mesh_executor", side_effect=factory), \
             patch.object(failover, "MeshCentralDevicePresence", lambda **kwargs: table):
            try:
                executor_module.main(env)
            except StopIteration:
                pass
        self.beats = []
        self.workers = [
            OracleMeshExecutor(
                chat_origin="https://chat.example.test", channel_secret=SECRET,
                read_port=Stub(), transport=self._transport,
                presence_provider=captured["presence_provider"],
                pairing_provider=captured["pairing_provider"],
                connected_provider=captured["connected_provider"],
                presence_round_begin=captured["presence_round_begin"],
            )
            for _ in range(WORKERS)
        ]
        self.pending = []

    def _transport(self, path, payload):
        if path == POLL_PATH and isinstance(payload, dict):
            self.pending.append(payload)
        return 200, {"ok": True, "dispatch": None}

    async def tick(self):
        self.clock.seconds += STEP
        for worker in self.workers:
            worker.run_once()
        while self.pending:
            payload = self.pending.pop(0)
            entries = await presence._read_presence(Body(payload))
            if entries is None:
                self.refused += 1
                continue
            await presence._record_mesh_presence(self.request, self.source, entries)

    def judged(self, device_id, rule):
        row = self.store.rows.get(device_id)
        return rule(row, device_id=device_id, now=self.clock.wall())


async def test_a_connected_member_pc_stays_online_every_second_with_the_check_off(monkeypatch):
    world = World(monkeypatch)
    offline_ticks = []
    for _ in range(int(1800 / STEP)):
        await world.tick()
        if not world.judged(MEMBER, mesh_presence_connected):
            offline_ticks.append(world.clock.seconds)
    assert world.refused == 0, "the server accepts the beat shape it receives"
    assert offline_ticks == [], "offline at %s s" % offline_ticks[:5]
    # The execution gate's own rule says the same, not only the display rule.
    assert world.judged(MEMBER, mesh_presence_online)
    for managed in MANAGED:
        assert world.judged(managed, mesh_presence_connected)
    # A PC that nobody paired is not recorded; it is not an error either.
    assert BYSTANDER not in world.store.rows


async def test_the_receipt_is_renewed_inside_a_third_of_what_the_readers_accept(monkeypatch):
    world = World(monkeypatch)
    stamps = []
    for _ in range(int(900 / STEP)):
        await world.tick()
        stamp = world.store.rows[MEMBER]["received_at"]
        if not stamps or stamps[-1] != stamp:
            stamps.append(stamp)
    moments = [datetime.fromisoformat(stamp) for stamp in stamps]
    gaps = [(b - a).total_seconds() for a, b in zip(moments, moments[1:])]
    assert max(gaps) < MESH_PRESENCE_MAX_AGE_SECONDS / 3, "longest renewal gap was %.0f s" % max(gaps)


async def test_a_pc_that_disconnects_turns_offline_at_the_next_beat(monkeypatch):
    world = World(monkeypatch)
    for _ in range(int(120 / STEP)):
        await world.tick()
    assert world.judged(MEMBER, mesh_presence_connected)
    world.table.set_conn(MEMBER, 0)
    await world.tick()
    await world.tick()
    assert world.store.rows[MEMBER]["connected"] is False
    assert not world.judged(MEMBER, mesh_presence_connected)
    assert not world.judged(MEMBER, mesh_presence_online)
    # Back on the next beat after it returns.
    world.table.set_conn(MEMBER, 1)
    await world.tick()
    await world.tick()
    assert world.judged(MEMBER, mesh_presence_connected)


async def test_a_pc_whose_beats_stop_is_offline_after_180_seconds(monkeypatch):
    world = World(monkeypatch)
    for _ in range(int(60 / STEP)):
        await world.tick()
    last = world.clock.wall()
    assert world.judged(MEMBER, mesh_presence_connected)
    later = last + timedelta(seconds=MESH_PRESENCE_MAX_AGE_SECONDS + 1)
    assert not mesh_presence_connected(world.store.rows[MEMBER], device_id=MEMBER, now=later)


# -- the log says which PC, and says it once ----------------------------------------------

async def test_an_unmapped_pc_is_warned_once_per_window_with_its_last_six_characters(caplog):
    store = Store()
    request = _server(store, Directory())
    source = SimpleNamespace(device_scope=lambda *, device_id: None)
    entries = [{"device_id": BYSTANDER, "connected": True}]
    with caplog.at_level(logging.WARNING, logger=presence.__name__):
        for _ in range(60):
            outcomes = await presence._record_mesh_presence(request, source, entries)
            assert outcomes == ["unmapped"]
    lines = [r.getMessage() for r in caplog.records if "device_unmapped" in r.getMessage()]
    assert lines == ["oracle_mesh_presence=device_unmapped node=" + BYSTANDER[-6:]]
    assert store.rows == {}


def test_the_repeats_of_a_window_are_counted_when_the_next_window_opens():
    clock = {"now": 0.0}
    log = presence._UnmappedLog(now_func=lambda: clock["now"])
    seen = []

    class Sink(logging.Logger):
        def warning(self, message, *args, **kwargs):
            seen.append(message % args)

    sink = Sink("sink")
    for _ in range(4):
        log.record(sink, "abcdef")
    clock["now"] = 3601.0
    log.record(sink, "abcdef")
    assert seen == [
        "oracle_mesh_presence=device_unmapped node=abcdef",
        "oracle_mesh_presence=device_unmapped_repeats node=abcdef count=3",
        "oracle_mesh_presence=device_unmapped node=abcdef",
    ]


# -- the display reads the clock after it reads the receipt ----------------------------------

async def test_a_beat_that_lands_while_the_list_is_read_does_not_turn_the_pc_offline():
    class Links:
        async def links_for_owner(self, *, user_id):
            return [{"mesh_node_id": MEMBER, "label": "member pc", "state": "active"}]

    class SlowStore:
        async def load(self, device_id):
            await asyncio.sleep(0.05)
            stamp = datetime.now(timezone.utc)
            await asyncio.sleep(0.05)
            return {"device_id": device_id, "connected": True, "received_at": stamp.isoformat(),
                    "credential_generation": None, "source": "mesh", "account_refs": [OWNER]}

    state = SimpleNamespace(pc_device_pairing_store=Links(), mesh_device_presence_store=SlowStore())
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    devices = await mcp_device_selection.owner_devices(request, owner_id=OWNER)
    assert [d["online"] for d in devices] == [True]


# -- what the file and output paths do not depend on -----------------------------------------

LINK = {
    "link_id": "link-261202", "user_id": OWNER, "mesh_node_id": MEMBER, "label": "member pc",
    "state": "active", "paused_at": None,
    "roots": [{"root_ref": None, "label": letter, "path": letter + ":", "state": "active"}
              for letter in ("C", "D", "H")],
}


class Identity:
    async def resolve_connector_owner_scope(self, *, session_id):
        return {"account_ref": "acct_261202", "workspace_ref": "ws_261202"}


class Links:
    async def links_for_owner(self, *, user_id):
        return [dict(LINK)]


class MapSource:
    configured = True
    execution_mode = EXECUTION_MODE_MESH

    def command_target(self, *, account_ref, device_id=None):
        return None


def test_an_absolute_path_is_judged_from_the_links_roots_with_no_drive_list_anywhere():
    state = SimpleNamespace(
        oracle_mesh_return_source=MapSource(), control_plane_identity_authority=Identity(),
        pc_device_pairing_store=Links(),
    )
    assert not hasattr(state, "mesh_device_drive_store"), "no drive list is available in this app"
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    target, refusal = asyncio.run(_engine_pc_files_target(
        request, session=SimpleNamespace(session_id="sess-261202"),
        selected_device_id=None, user_id=OWNER,
    ))
    assert refusal is None and target["authorized"] is True
    folders = _registered_folder_rows(target["roots"])
    assert _pc_relative_inside_roots("D:/Docs/report.txt", folders) == ("D/Docs/report.txt", "inside")
    assert _pc_relative_inside_roots("H:\\Photos\\a.png", folders) == ("H/Photos/a.png", "inside")
    assert _pc_relative_inside_roots("E:/other.txt", folders) == (None, "outside")
    assert _pc_relative_inside_roots("D:/../secret.txt", folders) == (None, "outside")


def test_the_output_read_answers_from_the_store_alone():
    class History:
        async def read_pc_output(self, **owner):
            return {"text": "page", "offset": owner["offset"], "eof": True}

    payload = {"mode": "read_output", "subject_id": "sub", "run_id": "run", "handle": "a" * 64,
               "offset": 0, "length": 100}
    response = asyncio.run(_engine_pc_output_call(History(), payload=payload, uid=OWNER, device_id=MEMBER))
    body = json.loads(response.body)
    assert response.status_code == 200 and body["ok"] is True and body["result"]["text"] == "page"


@pytest.mark.parametrize("module", [
    "oracle_mesh_engine_output.py", "mcp_gateway_shell.py", "oracle_mesh_pc_paths.py",
    "oracle_mesh_engine_files.py", "oracle_mesh_engine_auth.py", "mcp_gateway_execution.py",
    "oracle_mesh_result_routes.py",
])
def test_the_path_and_output_modules_name_no_presence_probe_or_drive_store(module):
    text = (APP_DIR / module).read_text(encoding="utf-8")
    for needle in ("mesh_device_presence_store", "MESH_QUEUE_PC_PROBE", "pc_probe",
                   "helper_ready", "mesh_device_drive", "load_drives"):
        assert needle not in text, "%s reads %s" % (module, needle)
