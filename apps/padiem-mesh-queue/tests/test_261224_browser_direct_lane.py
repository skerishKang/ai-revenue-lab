"""Browser steps go the PC helper's own way, from the server's route to the queue's job table.

The route is the one the Engine calls for a step asked on the Chat screen, in Claw or by an
external app, with its real proof, scope and command builder; the queue behind it is the real
service over its RPC (the ``Loop`` of test_9124_helper_commands.py). Only identity is a fixture.
Nothing here reaches a server, a PC or a browser.
"""
from __future__ import annotations

from datetime import timedelta
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import sys
import time

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route

QUEUE = Path(__file__).resolve().parents[1]
for _path in (QUEUE, QUEUE.with_name("padiem-chat"), QUEUE.with_name("padiem-chat") / "tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from _support import pc_read_dispatch as fixtures  # noqa: E402
from _support.pc_recovery_pairing import active_owner_pairing  # noqa: E402
from app import claw_pc_browser_routes as routes  # noqa: E402
from app.claw_pc_browser_command import PC_BROWSER_OPS  # noqa: E402
from app.history_constants import ORACLE_MESH_CLAIM_LEASE_SECONDS  # noqa: E402
from app.queue_store_proxy import QueueForwardingHistoryStore  # noqa: E402
from test_9124_helper_commands import BROWSER, NODE, _run, make_loop  # noqa: E402,F401  (fixture)

PAGE = "https://example.com/"
CLICK = {"action": "click", "role": "button", "name": "확인"}
TYPE = {"action": "type", "text": "검색", "value": "한글 ' 입력"}
#: Every step the server makes: (op, arguments, page, the click or type a person confirmed).
STEPS = {
    "open": ("browser_open", {"url": "https://예제.한국/찾기?q=가 나"}, None, None),
    "read": ("browser_read", {}, PAGE, None),
    "capture": ("browser_screenshot", {}, "https://example.com:443/a%20b?q=%ea%b0%80#t", None),
    "click": ("browser_act", CLICK, PAGE, None),
    "type": ("browser_act", TYPE, PAGE, None),
    "confirmed-click": ("browser_act", CLICK, PAGE, {"action": "click", "target": "확인", "url": PAGE}),
    "confirmed-type": ("browser_act", TYPE, PAGE,
                       {"action": "type", "target": "검색", "url": PAGE, "value": TYPE["value"]}),
}
#: Who asked: the Chat screen, Claw, or an external app (whose clicks also carry a job record).
ASKERS = {"screen": ("chat", False), "claw": ("claw", False), "external-app": ("chat", True)}


class Server:
    """The Engine-facing browser route over the queue of one ``Loop``."""

    def __init__(self, loop, monkeypatch):
        mapping = fixtures._mapping()
        mapping[0].update(device_id=NODE, node_ref=NODE)
        state = fixtures._state(monkeypatch, mapping=mapping)
        state.pc_device_pairing_store = active_owner_pairing(fixtures.OWNER, NODE)
        state.history_store = QueueForwardingHistoryStore(state.history_store, loop.client)
        self.loop = loop
        self.app = Starlette(routes=[
            Route("/internal/chat/engine-pc-browser", routes.oracle_mesh_engine_chat_browser_call,
                  methods=["POST"]),
            Route("/internal/claw/engine-pc-browser", routes.oracle_mesh_engine_claw_browser_call,
                  methods=["POST"])])
        for name, value in vars(state).items():
            setattr(self.app.state, name, value)

    async def step(self, name, asker="screen"):
        op, arguments, page, confirmation = STEPS[name]
        product, external = ASKERS[asker]
        payload = {"subject_id": fixtures.SUBJECT, "run_id": fixtures.RUN, "device_id": NODE,
                   "mode": "dispatch", "op": op, "arguments": arguments, "page_url": page,
                   "tool_call_ref": "pc_browser_" + secrets.token_hex(32)}
        if confirmation is not None:
            payload["confirmation"] = confirmation
        if external and op == "browser_act":
            payload["mcp_job_result"] = True
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        stamp = str(int(time.time()))
        scope = json.dumps({
            "version": 1, "requested": "browser", "admitted": "browser", "source": "declared",
            "ops": list(PC_BROWSER_OPS),
            "app_id": "padiem-chat" if product == "chat" else "b54-padiem-claw"},
            sort_keys=True, separators=(",", ":"))

        def proof(data):
            return hmac.new(fixtures.SECRET.encode(), stamp.encode() + b"." + data,
                            hashlib.sha256).hexdigest()

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url="https://chat.invalid") as http:
            answer = await http.post(f"/internal/{product}/engine-pc-browser", content=raw, headers={
                "Content-Type": "application/json", "X-Claw-Engine-Time": stamp,
                "X-Claw-Engine-Proof": proof(raw), "X-Claw-PC-Scope": scope,
                "X-Claw-PC-Scope-Proof": proof(raw + b"." + scope.encode())})
        assert answer.status_code == 200, answer.text
        return answer.json()["dispatch"]["dispatch_id"]


@pytest.mark.parametrize("managed", [True, False], ids=["marked", "unmarked"])
@pytest.mark.parametrize("asker", ASKERS)
@pytest.mark.parametrize("name", STEPS)
def test_every_step_the_server_makes_goes_to_the_helper(make_loop, monkeypatch, name, asker, managed):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        server = Server(loop, monkeypatch)
        key = await loop.enrolled(owner=fixtures.OWNER, managed=managed)
        assert await loop.take(key, headers=BROWSER) is None
        dispatch_id = await server.step(name, asker)
        assert (loop.helper_row(dispatch_id) or [None])[0] == "assigned"
        job = await loop.take(key, headers=BROWSER)
        assert (job["dispatch_id"], job["browser_op"]) == (dispatch_id, STEPS[name][0])
        await loop.client.aclose()

    _run(run())


#: What keeps a step on the executor's way -> the word the one line about it carries.
KEPT = {
    "browser_switch_off": dict(browser=False),
    "helper_not_asking": dict(asks=False),
    "helper_does_not_run_this": dict(headers={"X-Padiem-Device-Cancel": "1"}),
    "link_paused": dict(sql="UPDATE pc_device_links SET paused_at='2026-01-01T00:00:00Z'"),
    "keys_disabled": dict(sql="UPDATE pc_device_links SET device_keys_disabled=1"),
    "no_device_key": dict(sql="DELETE FROM pc_device_keys"),
    "no_active_link": dict(sql="UPDATE pc_device_links SET state='revoked'"),
}


@pytest.mark.parametrize("reason", KEPT)
def test_a_step_that_stays_on_the_old_way_says_why_in_one_line_and_nothing_else(
        make_loop, monkeypatch, capsys, reason):
    async def run():
        case = KEPT[reason]
        loop = make_loop(cancel_poll=True, browser=case.get("browser", True))
        server = Server(loop, monkeypatch)
        key = await loop.enrolled(owner=fixtures.OWNER)
        if case.get("asks", True):
            await loop.take(key, headers=case.get("headers", BROWSER))
        if "sql" in case:
            loop.queue_db.execute(case["sql"])
        capsys.readouterr()
        dispatch_id = await server.step("confirmed-type")
        assert loop.helper_row(dispatch_id) is None
        said = [line for line in capsys.readouterr().out.splitlines() if "pc_helper_offer" in line]
        assert said == ["pc_helper_offer result=old_path kind=browser_act reason=" + reason]
        # The old way still runs it, once.
        assert (await loop.authority.oldest_pending_oracle_mesh_dispatch())["dispatch_id"] == dispatch_id
        await loop.client.aclose()

    _run(run())


def test_a_helper_that_asked_a_lease_ago_is_not_counted_on(make_loop, monkeypatch, capsys):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        server = Server(loop, monkeypatch)
        key = await loop.enrolled(owner=fixtures.OWNER, managed=False)
        await loop.take(key, headers=BROWSER)
        loop.now += timedelta(seconds=ORACLE_MESH_CLAIM_LEASE_SECONDS)
        assert loop.helper_row(await server.step("read")) is None
        assert "kind=browser_read reason=helper_not_asking" in capsys.readouterr().out
        await loop.client.aclose()

    _run(run())


@pytest.mark.parametrize("name", ["open", "confirmed-click"])
def test_a_step_the_helper_took_is_never_run_again_on_either_way(make_loop, monkeypatch, name):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        server = Server(loop, monkeypatch)
        key = await loop.enrolled(owner=fixtures.OWNER, managed=False)
        await loop.take(key, headers=BROWSER)
        dispatch_id = await server.step(name)
        assert (await loop.take(key, headers=BROWSER))["dispatch_id"] == dispatch_id
        # The helper is gone: its lease runs out and no result ever came.
        loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?",
                              ("2026-01-01T00:00:00.000Z", dispatch_id))
        assert await loop.authority.oldest_pending_oracle_mesh_dispatch() is None
        assert not await loop.authority.claim_oracle_mesh_dispatch(
            dispatch_id=dispatch_id, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
        assert await loop.take(key, headers=BROWSER) is None
        assert loop.dispatch(dispatch_id)[:2] == ("failed", "no_reply")
        await loop.client.aclose()

    _run(run())
