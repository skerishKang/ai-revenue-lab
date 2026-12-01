"""#261201: Default.fetch built the common-login deletion record with env= only.

workers-py gives WorkerEntrypoint.__init__(self, ctx, env) no defaults. The eager
CommonLoginDeletionRecord(env=...) in fetch therefore raised TypeError on every
HTTP identity request (the 14-minute owner_unverified outage).

These tests load the Worker against bases with the runtime constructor and drive
the real fetch, so the construction path runs the way it does in production.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import sys
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from internal_rpc_ingress import SERVICE_ID_HEADER, proof_for_v2  # noqa: E402

SECRET = "fetch-ctor-secret-" + "x" * 32
DELETION_SECRET = "fetch-ctor-deletion-secret-" + "y" * 32
SERVICE_ID = "req-0000000000000261"
IDENTITY_PATH = "/internal/rpc/resolve_current_auth_session"
DELETION_PATH = (
    "/internal/auth-state/deletion-record/resolve_subject_removed_by_account_deletion"
)


class _Response:
    def __init__(self, body="", *, status=200, headers=None):
        self.body = body
        self.status = status
        self.headers = headers or {}


class _RuntimeWorkerEntrypoint:
    """Same constructor as workers-py WorkerEntrypoint: (ctx, env), both required."""

    def __init__(self, ctx, env):
        self.ctx = ctx
        self.env = env


class _RuntimeDurableObject:
    """Same constructor as workers-py DurableObject: (ctx, env), both required."""

    def __init__(self, ctx, env):
        self.ctx = ctx
        self.env = env


class _URL:
    def __init__(self, url):
        self._url = url

    def __str__(self):
        return self._url


class _Headers(dict):
    def get(self, name, default=None):
        return super().get(str(name).lower(), default)


class _Request:
    def __init__(self, path, *, headers=None, body=b"{}", method="POST"):
        self.url = _URL("https://identity.invalid" + path)
        self.method = method
        self.headers = _Headers({k.lower(): v for k, v in (headers or {}).items()})
        self._body = body

    async def text(self):
        return self._body.decode("utf-8")


class _Stub:
    """Stands in for the identity Durable Object: claims ids and answers any method."""

    def __init__(self, answer):
        self.answer = answer
        self.claimed = set()
        self.calls = []

    async def claim_service_id(self, payload):
        sid = payload["service_id"]
        fresh = sid not in self.claimed
        self.claimed.add(sid)
        return {"ok": True, "claimed": fresh}

    def __getattr__(self, name):
        async def call(payload):
            self.calls.append((name, payload))
            return self.answer

        return call


class _Namespace:
    def __init__(self, stub):
        self._stub = stub

    def idFromName(self, name):
        return name

    def get(self, object_id):
        return self._stub


class _Ctx:
    """Stands in for the runtime ExecutionContext passed as the first argument."""


def _env(**bindings):
    values = {"PADIEM_RPC_SERVICE_ID_POLICY": "required"}
    values.update(bindings)
    return types.SimpleNamespace(**values)


def _signed(path, *, secret, body=b'{"session_id":"s"}', at=None):
    at = int(time.time()) if at is None else at
    proof = proof_for_v2(
        secret, method="POST", path=path, at=at, service_id=SERVICE_ID, body=body
    )
    headers = {
        "content-length": str(len(body)),
        "x-padiem-service-at": str(at),
        SERVICE_ID_HEADER: SERVICE_ID,
        "x-padiem-service-proof": proof,
    }
    return _Request(path, headers=headers, body=body)


def _load_identity_worker():
    fake = types.ModuleType("workers")
    fake.Response = _Response
    fake.WorkerEntrypoint = _RuntimeWorkerEntrypoint
    fake.DurableObject = _RuntimeDurableObject
    previous = sys.modules.get("workers")
    sys.modules["workers"] = fake
    try:
        spec = importlib.util.spec_from_file_location(
            "identity_worker_fetch_ctor_261201", ROOT / "identity_authority_worker.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        if previous is None:
            del sys.modules["workers"]
        else:
            sys.modules["workers"] = previous


def _run(coro):
    return asyncio.run(coro)


def _worker(module, env):
    ctx = _Ctx()
    worker = module.Default(ctx, env)
    assert worker.ctx is ctx and worker.env is env
    return worker


def test_unsigned_identity_rpc_is_a_4xx_through_the_runtime_constructor() -> None:
    module = _load_identity_worker()
    stub = _Stub({"ok": True})
    worker = _worker(
        module,
        _env(CONTROL_PLANE_IDENTITY=_Namespace(stub), PADIEM_IDENTITY_RPC_INGRESS_SECRET=SECRET),
    )
    response = _run(worker.fetch(_Request(IDENTITY_PATH, body=b'{"session_id":"s"}')))
    assert 400 <= response.status < 500
    assert json.loads(response.body)["error"]["code"] == "rpc_proof_required"
    assert stub.calls == []


def test_signed_resolve_current_auth_session_is_served_and_replay_refused() -> None:
    module = _load_identity_worker()
    stub = _Stub({"ok": True, "session": None})
    worker = _worker(
        module,
        _env(CONTROL_PLANE_IDENTITY=_Namespace(stub), PADIEM_IDENTITY_RPC_INGRESS_SECRET=SECRET),
    )
    at = int(time.time())
    first = _run(worker.fetch(_signed(IDENTITY_PATH, secret=SECRET, at=at)))
    replay = _run(worker.fetch(_signed(IDENTITY_PATH, secret=SECRET, at=at)))
    assert first.status == 200
    assert json.loads(first.body)["ok"] is True
    assert stub.calls == [("resolve_current_auth_session", {"session_id": "s"})]
    assert replay.status == 409
    assert json.loads(replay.body)["error"]["code"] == "rpc_replay_detected"


def test_default_with_no_ingress_secret_is_a_plain_404_and_dispatches_nothing() -> None:
    module = _load_identity_worker()
    stub = _Stub({"ok": True})
    worker = _worker(module, _env(CONTROL_PLANE_IDENTITY=_Namespace(stub)))
    for path in (IDENTITY_PATH, DELETION_PATH):
        response = _run(worker.fetch(_Request(path, body=b'{"canonical_subject_id":"sub_synthetic"}')))
        assert response.status == 404 and response.body == "Not Found", path
    assert stub.calls == []


def test_deletion_record_door_is_reachable_through_the_runtime_constructor() -> None:
    module = _load_identity_worker()
    stub = _Stub({"ok": True, "removed_by_account_deletion": True})
    worker = _worker(
        module,
        _env(
            CONTROL_PLANE_IDENTITY=_Namespace(stub),
            PADIEM_AUTH_STATE_DELETION_RECORD_RPC_SECRET=DELETION_SECRET,
        ),
    )
    body = b'{"canonical_subject_id":"sub_synthetic"}'
    at = int(time.time())
    response = _run(worker.fetch(_signed(DELETION_PATH, secret=DELETION_SECRET, body=body, at=at)))
    assert response.status == 200
    assert [name for name, _ in stub.calls] == ["resolve_subject_removed_by_account_deletion"]


# A fake runtime base whose __init__ takes less than (ctx, env) hides exactly the
# constructor bug above, so every fake WorkerEntrypoint/DurableObject in the suite
# must keep the runtime signature.
_FAKE_RUNTIME_BASE = re.compile(
    r"class\s+_(?:Fake)?(?:WorkerEntrypoint|DurableObject)\b[^\n]*:\n"
    r"(?:[ \t]*\n)*[ \t]+def __init__\(self, (?!ctx, env\))"
)


def test_fake_runtime_bases_in_the_suite_keep_the_runtime_constructor() -> None:
    offenders = [
        path.name
        for path in sorted(Path(__file__).parent.glob("test_*.py"))
        if _FAKE_RUNTIME_BASE.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
