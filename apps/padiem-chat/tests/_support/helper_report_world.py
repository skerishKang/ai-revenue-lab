"""The stores a helper report lives in, and an executor that answers asks for one (#261202)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app import pc_helper_evidence as evidence
from app.d1_sqlite import SqliteD1
from app.mesh_device_drive_store import D1MeshDeviceDriveStore
from app.pc_device_pairing_store import D1PcPairingStore
from _support.ops_audit_helpers import database

SHA = "a" * 64
PARSER = "b" * 64
OLD_SHA = "c" * 64
PC = "node//synthetic-pc-one"
STAMP = "2026-11-22T00:00:00Z"
OFFER = {
    "version": "0.3.0-rc1", "sha256": SHA, "parser_sha256": PARSER,
    "parser_download_url": "https://downloads.padiem.net/pc-helper/0.3.0-rc1/padiem-document-parser.exe",
    "release_manifest_sha256": "d" * 64,
    "release_manifest_url": "https://downloads.padiem.net/pc-helper/0.3.0-rc1/pc-helper-manifest.json",
}
MANIFEST = {**OFFER, "download_url": "https://downloads.padiem.net/pc-helper/0.3.0-rc1/padiem-user-helper.exe",
            "min_supported_version": "0.3.0-rc1"}


def ready(**extra):
    return {"task_present": True, "install_dir_present": True, "pipe_open": True,
            "interactive_session": True, "helper_build": SHA[:12], "helper_sha256": SHA,
            "helper_version": "0.3.0-rc1", "helper_status_present": True, "parser_sha256": PARSER,
            "release_manifest_sha256": OFFER["release_manifest_sha256"], **extra}


class World:
    """The stores, and an executor that answers asks. No round of any kind writes a report."""

    def __init__(self, observed=None):
        self.db, _feedback = database(full=True)
        self.drive = D1MeshDeviceDriveStore(SqliteD1(self.db))
        self.pairing = D1PcPairingStore(SqliteD1(self.db))
        self.state = SimpleNamespace(mesh_device_drive_store=self.drive, pc_device_pairing_store=self.pairing)
        self.observed = observed if observed is not None else ready()
        self.reads = []
        self._stop = False

    async def executor(self):
        while not self._stop:
            for device in await self.drive.requested_helper_devices():
                self.reads.append(device)
                await self.drive.upsert_helper_ready(
                    device_id=device, state=self.observed, received_at=datetime.now(timezone.utc))
            await asyncio.sleep(0.02)

    def stop(self):
        self._stop = True


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(evidence, "HELPER_WAIT_SECONDS", 1.0)
    monkeypatch.setattr(evidence, "_LOOK_SECONDS", 0.02)


def run_with_executor(world, body):
    async def go():
        task = asyncio.ensure_future(world.executor())
        try:
            return await body()
        finally:
            world.stop()
            await task
    return asyncio.run(go())
