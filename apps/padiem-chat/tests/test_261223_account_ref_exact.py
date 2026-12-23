"""An address finds an account only when it names exactly one.

The store answers, and the same answer has to come out of every way in: the narrow
resolver, the adoption service, a host whose pairing store is the queue, and the
operator tool. A refusal says to use the account id and never repeats the address.
"""
from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "tools"))

import _support.pc_device_pairing as pairing  # noqa: E402
import adopt_pc_link as tool  # noqa: E402
from app.account_ref_resolver import AccountRefResolver  # noqa: E402
from app.pc_device_pairing_store import PcPairingError  # noqa: E402
from app.pc_pairing_adopt_service import AdoptError, adopt_pc_link  # noqa: E402
from app.queue_store_proxy import (  # noqa: E402
    QueueBackedPairingStore, QueueStoreClient, QueueUnavailable,
)

NODE = "node/meshdomain/exact-pc-01"
LABEL = "exact test pc"
FIRST = "usr_" + "a" * 32
SECOND = "usr_" + "b" * 32
ALONE = "usr_" + "c" * 32
SHARED = "Shared.Name@example.test"
SINGLE = "single@example.test"
SPELLINGS = [SHARED, SHARED.lower(), SHARED.upper(), f"  {SHARED}  "]
GUIDE = "계정 id로 지정"
run = asyncio.run


class _Presence:
    async def load(self, *, device_id):
        return {"device_id": device_id}


@pytest.fixture
def store():
    conn = pairing.database()
    moment = datetime.now(timezone.utc).isoformat()
    for index, (user_id, email) in enumerate((
            (FIRST, SHARED), (SECOND, SHARED.lower()), (ALONE, SINGLE))):
        conn.execute(
            "INSERT INTO users (id, auth_provider, provider_subject, email, display_name, "
            "picture_url, created_at, updated_at) VALUES (?, ?, ?, ?, '', '', ?, ?)",
            (user_id, "google", f"subject-{index}", email, moment, moment))
    yield pairing.D1PcPairingStore(pairing.RealSQLiteD1(conn))
    conn.close()


def _links(store):
    return store.db.conn.execute("SELECT COUNT(*) FROM pc_device_links").fetchone()[0]


def _no_address(text):
    lowered = text.lower()
    assert "@" not in lowered
    for value in (SHARED, SINGLE, FIRST, SECOND, ALONE):
        assert value.lower() not in lowered


class _Door:
    """The queue's one endpoint, in process: its real rule is 502 without the reason."""

    def __init__(self, store):
        self.store = store
        self.methods = []

    def __call__(self, **_options):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None

    @contextlib.asynccontextmanager
    async def stream(self, _verb, _url, *, json, headers):  # noqa: A002 - httpx's name
        self.methods.append(json["method"])
        arguments = dict(json["arguments"])
        if isinstance(arguments.get("now"), str):
            arguments["now"] = datetime.fromisoformat(arguments["now"].replace("Z", "+00:00"))
        try:
            result = await getattr(self.store, json["method"])(**arguments)
        except Exception:
            yield _Answer(502, {"ok": False, "error": {"code": "queue_store_failed"}})
        else:
            yield _Answer(200, {"ok": True, "result": result})


class _Answer:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._raw = json.dumps(body).encode()

    async def aiter_bytes(self):
        yield self._raw


def _queue(store):
    door = _Door(store)
    client = QueueStoreClient(origin="https://queue.example.test",
                              service_secret="q" * 32, client_factory=door)
    return QueueBackedPairingStore(client), door


def _adopt(store, target, resolver=None):
    return run(adopt_pc_link(store, _Presence(), target=target, device_id=NODE,
                             drives=["C:"], account_resolver=resolver))


@pytest.mark.parametrize("target", SPELLINGS)
def test_an_address_two_accounts_share_is_refused(store, target):
    with pytest.raises(PcPairingError) as caught:
        run(store.resolve_account_ref(target=target))
    assert GUIDE in str(caught.value)
    _no_address(str(caught.value) + repr(caught.value))


@pytest.mark.parametrize("target,expected", [
    (FIRST, FIRST), (SECOND, SECOND), (ALONE, ALONE), (SINGLE, ALONE),
    (SINGLE.upper(), ALONE), ("nobody@example.test", None), ("usr_" + "f" * 32, None),
])
def test_an_id_a_single_address_and_no_account_answer_as_before(store, target, expected):
    assert run(store.resolve_account_ref(target=target)) == expected


@pytest.mark.parametrize("target", ["", "   ", None, "x" * 321])
def test_an_unusable_target_is_refused_as_before(store, target):
    with pytest.raises(PcPairingError, match="adopt target invalid"):
        run(store.resolve_account_ref(target=target))


def test_the_narrow_resolver_gives_the_same_answers(store):
    resolver = AccountRefResolver(store)
    with pytest.raises(PcPairingError, match=GUIDE):
        run(resolver.resolve_account_ref(target=SHARED))
    assert run(resolver.resolve_account_ref(target=SECOND)) == SECOND
    assert run(resolver.resolve_account_ref(target=SINGLE)) == ALONE


def test_adoption_stops_and_writes_no_link(store, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(PcPairingError, match=GUIDE) as caught:
        _adopt(store, SHARED)
    assert _links(store) == 0
    _no_address(str(caught.value) + caplog.text)


def test_adoption_by_id_by_single_address_and_unknown_is_as_before(store):
    assert _adopt(store, SECOND)["user_id"] == SECOND
    assert _adopt(store, SINGLE)["user_id"] == ALONE
    with pytest.raises(AdoptError) as caught:
        _adopt(store, "nobody@example.test")
    assert (caught.value.code, caught.value.status) == ("pc_pairing_target_unknown", 404)


def test_a_queue_backed_host_gives_the_same_answer(store, caplog):
    caplog.set_level(logging.DEBUG)
    queue, door = _queue(store)
    resolver = AccountRefResolver(store)
    with pytest.raises(PcPairingError, match=GUIDE):
        _adopt(queue, SHARED, resolver)
    assert door.methods == [] and _links(store) == 0
    assert _adopt(queue, SECOND, resolver)["user_id"] == SECOND
    assert _adopt(queue, SINGLE, resolver)["user_id"] == ALONE
    assert "resolve_account_ref" not in door.methods
    _no_address(caplog.text)


def test_the_queue_door_itself_names_no_account_for_a_shared_address(store, caplog):
    caplog.set_level(logging.DEBUG)
    queue, _door = _queue(store)
    with pytest.raises(QueueUnavailable) as caught:
        run(queue.resolve_account_ref(target=SHARED))
    assert run(queue.resolve_account_ref(target=SECOND)) == SECOND
    assert run(queue.resolve_account_ref(target=SINGLE)) == ALONE
    assert run(queue.resolve_account_ref(target="nobody@example.test")) is None
    _no_address(str(caught.value) + caplog.text)


@pytest.mark.parametrize("queued", [False, True])
@pytest.mark.parametrize("apply", [False, True])
def test_the_tool_stops_and_asks_for_the_id(store, queued, apply):
    run(store.adopt_link(user_id=ALONE, mesh_node_id=NODE, root_paths=[],
                         now=datetime.now(timezone.utc), drives=["C:"], label=LABEL))
    pairing_store = _queue(store)[0] if queued else store

    def go(target):
        return run(tool.run_adopt(
            pairing_store, _Presence(), pc_label=LABEL, target_username=target,
            apply=apply, account_resolver=AccountRefResolver(store)))

    refused = go(SHARED)
    assert refused["error"] == "TARGET_ACCOUNT_NOT_UNIQUE_USE_ACCOUNT_ID"
    assert refused["lines"][-1] == "TARGET_ACCOUNT=not_unique"
    assert _links(store) == 1
    _no_address(json.dumps(refused))

    assert go("nobody@example.test")["error"] == "TARGET_ACCOUNT_UNKNOWN"
    assert "ALREADY_LINKED" in go(SINGLE)["lines"]
    by_id = go(SECOND)
    assert by_id["error"] is None and "TARGET_ACCOUNT=found" in by_id["lines"]
    assert _links(store) == (2 if apply else 1)


def test_the_tool_prints_only_the_code(store, monkeypatch, capsys):
    run(store.adopt_link(user_id=ALONE, mesh_node_id=NODE, root_paths=[],
                         now=datetime.now(timezone.utc), drives=["C:"], label=LABEL))
    for name in ("_assert_root", "_become_service_user"):
        monkeypatch.setattr(tool, name, lambda: None)
    for name in ("_load_env_file", "_assert_env_file"):
        monkeypatch.setattr(tool, name, lambda _path: None)
    monkeypatch.setattr(tool, "_read_qa_username", lambda _path: SHARED)
    monkeypatch.setattr(tool, "_use_deployed_tree", lambda: False)
    monkeypatch.setattr(tool, "_load_state",
                        lambda: (store, _Presence(), AccountRefResolver(store)))
    assert tool.main(["--pc-label", LABEL, "--target-from-qa-env", "--apply"]) == 1
    printed = capsys.readouterr()
    assert "STOP TARGET_ACCOUNT_NOT_UNIQUE_USE_ACCOUNT_ID" in printed.out
    assert _links(store) == 1
    _no_address(printed.out + printed.err)
