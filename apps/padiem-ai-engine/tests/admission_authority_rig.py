"""A usage authority that is far away: the real store behind a small HTTP server that answers late.

The Engine's own HTTPS binding talks to it; only the TLS leg is replaced by loopback. It counts requests and
connections, keeps when each one arrived and was answered, and can fail the way a network does.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
import time
from types import SimpleNamespace

import httpx

_CONTROL_PLANE = str(Path(__file__).resolve().parents[3] / "packages" / "padiem-control-plane")
if _CONTROL_PLANE not in sys.path:
    sys.path.append(_CONTROL_PLANE)

from padiem_control_plane.engine_admission_authority import (  # noqa: E402
    CloudflareEngineAdmissionAuthorityStore, ControlPlaneContractError, snapshot_from_wire,
)

ORIGIN = "https://engine-admission.example"
SECRET = "engine-admission-secret-for-tests-0123456789"
DELAY = 0.25


class _Storage:
    """The SQLite surface of the authority's own storage."""

    def __init__(self):
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.sql = SimpleNamespace(exec=lambda text, *params: SimpleNamespace(
            toArray=lambda rows=[dict(row) for row in self.db.execute(text, params).fetchall()]: rows))

    def transactionSync(self, operation):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            result = operation()
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")
        return result


class Authority:
    def __init__(self, *, delay=DELAY, allowed=True):
        self.delay, self.allowed = delay, allowed
        self.storage = _Storage()
        self.store = CloudflareEngineAdmissionAuthorityStore(self.storage, allowed_product_ids=frozenset({"b62"}))
        self.calls: list[tuple[str, float, float]] = []  # (method, arrived, answered)
        self.connections = 0
        #: method -> how its next calls end: "503", "cut" (dropped unread), "lost" (done, never answered), "refused"
        self.ends: dict[str, list[str]] = {}
        self._ids: set[str] = set()
        self._open: set[asyncio.StreamWriter] = set()
        self._server: asyncio.Server | None = None

    async def __aenter__(self):
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_exc):
        self._server.close()
        for writer in self._open:
            writer.close()

    def methods(self):
        return [method for method, _arrived, _answered in self.calls]

    def reservations(self):
        return self.storage.db.execute("SELECT count(*) FROM engine_usage_reservation").fetchone()[0]

    def events(self):
        return [json.loads(row[0])["outcome"] for row in self.storage.db.execute(
            "SELECT payload_json FROM engine_usage_event ORDER BY rowid")]

    async def _serve(self, reader, writer):
        self.connections += 1
        self._open.add(writer)
        try:
            while head := await reader.readuntil(b"\r\n\r\n"):
                lines = head.decode().split("\r\n")
                headers = {name.lower(): value.strip() for name, _, value in (line.partition(":") for line in lines[1:])}
                body = json.loads(await reader.readexactly(int(headers["content-length"])))
                method = lines[0].split()[1].rsplit("/", 1)[1]
                ends = self.ends.get(method) or ["ok"]
                end = ends.pop(0)
                if end == "cut":
                    return
                assert headers["x-padiem-service-id"] not in self._ids, "one request was sent twice"
                self._ids.add(headers["x-padiem-service-id"])
                arrived = time.time()
                await asyncio.sleep(self.delay)
                status, answer = (503, {}) if end == "503" else (200, self._answer(method, body, refused=end == "refused"))
                self.calls.append((method, arrived, time.time()))
                if end == "lost":
                    return
                raw = json.dumps(answer).encode()
                writer.write(b"HTTP/1.1 %d X\r\ncontent-type: application/json\r\ncontent-length: %d\r\n\r\n" % (
                    status, len(raw)) + raw)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self._open.discard(writer)
            writer.close()

    def _answer(self, method, body, *, refused):
        now = datetime.now(timezone.utc)
        try:
            if refused:
                raise ControlPlaneContractError("usage_event_conflict", "refused by the test")
            if method == "record_usage":
                return {"ok": True, "receipt": self.store.record_usage(body["usage_event"], now=now)}
            assert method == "admit_usage", method
            subject = body["subject"]
            snapshot = snapshot_from_wire({
                "snapshot_id": "snap:" + str(time.time_ns()), "product_id": body["product_id"], "subject": subject,
                "revision": "rev:" + str(time.time_ns()), "issued_at": (now - timedelta(seconds=1)).isoformat(),
                "expires_at": (now + timedelta(minutes=5)).isoformat(),
                "grants": [{"key": "orchestration.run", "allowed": self.allowed, "limit": None}]})
            self.store.install_entitlement_snapshot(snapshot, now=now)
            return {"ok": True, "snapshot": snapshot.to_policy_dict(),
                    "reservation": self.store.reserve_usage(body["reservation"], now=now)}
        except ControlPlaneContractError as exc:
            return {"ok": False, "error": {"code": exc.code, "message": "rejected"}}


class _Loopback(httpx.AsyncBaseTransport):
    """The client's real connection pool, pointed at the loopback server instead of TLS."""

    def __init__(self, port):
        self._port, self._pool = port, httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request):
        request.url = request.url.copy_with(scheme="http", host="127.0.0.1", port=self._port)
        return await self._pool.handle_async_request(request)

    async def aclose(self):
        await self._pool.aclose()


def client_to(port):
    return httpx.AsyncClient(transport=_Loopback(port), timeout=10)


def binding_to(port):
    from app.local_admission_binding import HttpsAdmissionBinding
    return HttpsAdmissionBinding(ORIGIN, SECRET, client=client_to(port))


def adapter_to(binding):
    from app.control_plane_trust_client import CloudflareControlPlaneTrustClient
    from app.tenant_auth import build_control_plane_admission_adapter
    return build_control_plane_admission_adapter(CloudflareControlPlaneTrustClient(binding), combined_rpc=True)


def database_at(path):
    from app.local_sqlite_d1 import LocalSqliteD1, apply_engine_migrations, connect_local_database
    connection = connect_local_database(path)
    apply_engine_migrations(connection)
    return LocalSqliteD1(connection)
