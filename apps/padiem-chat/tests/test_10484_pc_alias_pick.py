"""#10484: a linked PC answers to its alias and to its own name, and the alias clears.

`pc_device_links.label` holds two names of one machine joined by " · ": the name
the PC claimed itself with and the owner's alias (#5573). The `device` argument
of the connector pc_* tools accepts either one, the whole label, and the id6 as
before. Every test uses invented PC names.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import _support.pc_device_pairing as pairing
from app.mcp_device_selection import McpDeviceRefusal, resolve_target_device
from app.pc_device_pairing_store import alias_cleared_label

OWNER = pairing.OWNER
OTHER = pairing.OTHER
NODE_A = "node/meshdomain/garage-pc-a1b2c3"
NODE_B = "node/meshdomain/studio-pc-d4e5f6"
LABEL_A = "garage-pc · 작업실"
LABEL_B = "studio-pc · 작업실"  # the same alias on a second machine


class Pairing:
    def __init__(self, owner, devices):
        self.owner, self.devices = owner, list(devices)

    async def links_for_owner(self, *, user_id):
        if user_id != self.owner:
            return []
        return [{"mesh_node_id": node, "label": label} for node, label in self.devices]


def _resolve(devices, arg, *, principal, owner=OWNER):
    """The devices belong to OWNER; `owner` is the account making the request."""
    app = SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=Pairing(OWNER, devices)))
    request = SimpleNamespace(app=app)
    return pairing.run(resolve_target_device(
        request, owner_id=owner, principal=principal, device_arg=arg))


def _selected(*device_ids):
    import json
    return {"device_scope": "selected", "device_scope_json": json.dumps(list(device_ids))}


def _refused(devices, arg, *, principal, owner=OWNER) -> McpDeviceRefusal:
    with pytest.raises(McpDeviceRefusal) as raised:
        _resolve(devices, arg, principal=principal, owner=owner)
    return raised.value


def test_alias_own_name_whole_label_id6_and_spelling_all_pick_the_pc():
    devices = [(NODE_A, LABEL_A), (NODE_B, "studio-pc")]
    for arg in ("작업실", "garage-pc", "  GARAGE-PC  ", "garage-pc · 작업실",
                "GARAGE-PC  ·  작업실", "a1b2c3"):
        picked = _resolve(devices, arg, principal={"device_scope": "all"})
        assert picked["device_id"] == NODE_A and picked["id6"] == "a1b2c3", arg
    plain = _resolve(devices, "STUDIO-pc", principal={"device_scope": "all"})
    assert plain["device_id"] == NODE_B


def test_two_pcs_answering_the_same_name_are_refused_with_both_candidates():
    devices = [(NODE_A, LABEL_A), (NODE_B, LABEL_B)]
    refused = _refused(devices, "작업실", principal={"device_scope": "all"})
    assert refused.code == "device_ambiguous"
    for expected in ("garage-pc", "studio-pc", "a1b2c3", "d4e5f6"):
        assert expected in refused.message
    # A name only one of them carries still picks that one.
    assert _resolve(devices, "studio-pc", principal={"device_scope": "all"})["device_id"] == NODE_B


def test_another_accounts_pc_is_not_found_and_out_of_scope_is_refused():
    devices = [(NODE_A, LABEL_A)]
    refused = _refused(devices, "garage-pc", principal={"device_scope": "all"}, owner=OTHER)
    assert refused.code == "device_not_linked"
    scoped = _refused(devices, "작업실", principal=_selected("node/meshdomain/other-999999"))
    assert scoped.code == "device_not_in_token_scope"


def test_an_empty_name_clears_only_the_alias_and_a_single_name_stays():
    store = pairing.store()
    issued = pairing.run(store.issue_code(user_id=OWNER, issued_at=pairing._now()))
    link = pairing.run(store.complete_claim_from_observation(
        agent_name=issued["install_tag"] + " [C] garage-pc",
        mesh_node_id=NODE_A, now=pairing._now(),
    ))
    assert link["label"] == "garage-pc"
    renamed = pairing.run(store.set_link_label(
        user_id=OWNER, link_id=link["link_id"], label="작업실", now=pairing._now(),
    ))
    assert renamed["label"] == "garage-pc · 작업실"
    cleared = pairing.run(store.set_link_label(
        user_id=OWNER, link_id=link["link_id"], label="  ", now=pairing._now(),
    ))
    assert cleared["label"] == "garage-pc"
    # One part cannot say whether it is the machine's name or the alias: kept.
    kept = pairing.run(store.set_link_label(
        user_id=OWNER, link_id=link["link_id"], label="", now=pairing._now(),
    ))
    assert kept["label"] == "garage-pc"


def test_the_alias_rule_reads_only_a_second_part():
    assert alias_cleared_label("garage-pc · 작업실") == "garage-pc"
    assert alias_cleared_label("garage-pc") == "garage-pc"
    assert alias_cleared_label(None) is None
