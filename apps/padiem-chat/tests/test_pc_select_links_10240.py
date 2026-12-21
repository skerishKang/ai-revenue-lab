"""#10240: the work-PC selection route reads the owner's connection records.

The saved choice reuses the existing claw_pc_device_selection store. It is a
preference only: each selection and each execution reads active, unpaused PC
links from the pairing store; another account's PC, a paused link and a
revoked (disconnected) link are refused.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _support.pc_device_pairing as pairing  # noqa: E402
from app.app_factory import create_app  # noqa: E402
from app.claw_device_directory_routes import CLAW_PC_SELECT_PATH  # noqa: E402
from app.claw_pc_device_selection_store import (  # noqa: E402
    D1PcDeviceSelectionStore,
)
from app.config import Settings  # noqa: E402
from app.pc_work_context import (  # noqa: E402
    _EXEC_READY,
    _link_execution_target,
)

OWNER = pairing.OWNER
OTHER = pairing.OTHER
NODE_A = "node/meshdomain/work-pc-a"
NODE_B = "O$SnVp94Lb7ltPM78IZukErNte93bqygxqDvjI1eVDck$work-b@meshdomain1"
NODE_C = "node/meshdomain/work-pc-c"


def _linked(store, *, owner: str, node: str, label: str):
    issued = pairing.run(store.issue_code(user_id=owner, issued_at=pairing._now()))
    link = pairing.run(store.complete_claim_from_observation(
        agent_name=issued["install_tag"], mesh_node_id=node, now=pairing._now(),
    ))
    return pairing.run(store.set_link_label(
        user_id=owner, link_id=link["link_id"], label=label, now=pairing._now(),
    ))


def _selection_store() -> D1PcDeviceSelectionStore:
    return D1PcDeviceSelectionStore(pairing.RealSQLiteD1(pairing.database()))


def _app(store, selection=None):
    settings = Settings(
        runtime_mode="mock", auth_mode="password",
        public_base_url=pairing.ORIGIN, session_secret=pairing.SESSION_SECRET,
    )
    app = create_app(settings, history_store=MagicMock())
    app.state.pc_device_pairing_store = store
    app.state.claw_pc_device_selection_store = selection or _selection_store()
    return app


def _select(client, device_id: str):
    return client.post(CLAW_PC_SELECT_PATH, json={"device_id": device_id})


def test_two_pcs_select_only_the_chosen_target_and_restore_it() -> None:
    store = pairing.store()
    _linked(store, owner=OWNER, node=NODE_A, label="시험PC-A")
    _linked(store, owner=OWNER, node=NODE_B, label="시험PC-B")
    app = _app(store)

    async def journey():
        async with pairing.client(app) as owner:
            saved = await _select(owner, NODE_B)
            listed = await owner.get("/api/pc/pairings")
        return saved, listed

    saved, listed = pairing.run(journey())
    assert saved.status_code == 200, saved.text
    assert saved.json()["selectedDeviceId"] == NODE_B
    body = listed.json()
    assert body["selectedDeviceId"] == NODE_B
    assert {row["mesh_node_id"] for row in body["links"]} == {NODE_A, NODE_B}

    links = pairing.run(store.links_for_owner(user_id=OWNER))
    chosen = _link_execution_target(links, body["selectedDeviceId"])
    assert chosen is not None and chosen.device_id == NODE_B
    assert chosen.status == _EXEC_READY
    # Two links with no saved choice stay a question, never a silent default.
    assert _link_execution_target(links, None) is None


def test_other_account_pc_is_refused_and_its_own_selection_stays_scoped() -> None:
    store = pairing.store()
    _linked(store, owner=OWNER, node=NODE_A, label="내 PC")
    _linked(store, owner=OTHER, node=NODE_B, label="남의 PC")
    app = _app(store)

    async def journey():
        async with pairing.client(app, user_id=OWNER) as mine:
            refused = await _select(mine, NODE_B)
            mine_list = await mine.get("/api/pc/pairings")
        async with pairing.client(app, user_id=OTHER) as theirs:
            accepted = await _select(theirs, NODE_B)
            their_list = await theirs.get("/api/pc/pairings")
        return refused, mine_list.json(), accepted, their_list.json()

    refused, mine_list, accepted, their_list = pairing.run(journey())
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["code"] == "pc_selection_not_owned"
    assert mine_list["selectedDeviceId"] is None
    assert accepted.status_code == 200, accepted.text
    assert their_list["selectedDeviceId"] == NODE_B


def test_paused_and_disconnected_links_are_refused_on_select_and_execution() -> None:
    store = pairing.store()
    paused = _linked(store, owner=OWNER, node=NODE_A, label="일시중지 PC")
    revoked = _linked(store, owner=OWNER, node=NODE_B, label="해제 PC")
    _linked(store, owner=OWNER, node=NODE_C, label="살아있는 PC")
    selection = _selection_store()
    app = _app(store, selection)

    pairing.run(store.pause_link(
        user_id=OWNER, link_id=paused["link_id"], now=pairing._now(),
    ))
    pairing.run(store.revoke_link(
        user_id=OWNER, link_id=revoked["link_id"], now=pairing._now(),
    ))

    async def journey():
        async with pairing.client(app) as owner:
            paused_select = await _select(owner, NODE_A)
            revoked_select = await _select(owner, NODE_B)
            listed = await owner.get("/api/pc/pairings")
        return paused_select, revoked_select, listed.json()

    paused_select, revoked_select, listed = pairing.run(journey())
    assert paused_select.status_code == 409, paused_select.text
    assert paused_select.json()["error"]["code"] == "pc_selection_not_online"
    assert revoked_select.status_code in (403, 409), revoked_select.text
    assert revoked_select.json()["ok"] is False
    assert listed["selectedDeviceId"] is None
    workspace = f"owner:{OWNER}"
    assert pairing.run(selection.load(owner_id=OWNER, workspace_id=workspace)) is None

    live_links = pairing.run(store.links_for_owner(user_id=OWNER))
    assert [row["mesh_node_id"] for row in live_links] == [NODE_C]
    assert _link_execution_target(live_links, NODE_A) is None
    assert _link_execution_target(live_links, NODE_B) is None
    remaining = _link_execution_target(live_links, NODE_C)
    assert remaining is not None and remaining.device_id == NODE_C


def test_one_pc_works_as_before_without_an_explicit_choice() -> None:
    store = pairing.store()
    _linked(store, owner=OWNER, node=NODE_A, label="하나뿐인 PC")
    app = _app(store)

    async def journey():
        async with pairing.client(app) as owner:
            before = await owner.get("/api/pc/pairings")
            links = await store.links_for_owner(user_id=OWNER)
            saved = await _select(owner, NODE_A)
            after = await owner.get("/api/pc/pairings")
        return before.json(), links, saved, after.json()

    before, links, saved, after = pairing.run(journey())
    assert before["selectedDeviceId"] is None
    assert [row["mesh_node_id"] for row in links] == [NODE_A]
    unique = _link_execution_target(links, None)
    assert unique is not None and unique.device_id == NODE_A
    assert saved.status_code == 200, saved.text
    assert after["selectedDeviceId"] == NODE_A
