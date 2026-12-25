"""PC 연결의 원래 이름(label)과 별명(alias)을 나눈다.

label 은 컴퓨터가 알려 준 원래 이름이고, 주인이 "이름 바꾸기"로 붙이는 것은
alias 다. 빈 값으로 저장하면 별명이 지워진다. 이미 바꿔 둔 label 은 옮기지
않는다. 보이는 모양은 별명이 있으면 "별명 (원래 이름)", 없으면 "원래 이름"
이고, 그 모양을 만드는 함수는 한 곳(pc_display_label)에만 둔다.

이 파일은 다른 시험 파일을 import 하지 않는다(#8054 래칫).
"""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from _support import pc_device_pairing as pairing
from app.pc_device_pairing_store import D1PcPairingStore
from app.pc_display_name import pc_display_label
from app.mcp_device_selection import McpDeviceRefusal, device_id6, resolve_target_device

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
OWNER = pairing.OWNER
OTHER = pairing.OTHER
NODE_A = "node/meshdomain/pc-a"
NODE_B = "node/meshdomain/pc-b"
RUN = pairing.run


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _linked(store, *, owner: str, node: str, agent: str) -> dict:
    issued = RUN(store.issue_code(user_id=owner, issued_at=_now()))
    return RUN(store.complete_claim_from_observation(
        agent_name=f"{issued['install_tag']} [C D] {agent}",
        mesh_node_id=node, now=_now(),
    ))


def test_an_alias_is_stored_apart_from_the_machine_name() -> None:
    store = pairing.store()
    link = _linked(store, owner=OWNER, node=NODE_A, agent="MACHINE-A")
    assert link["label"] == "MACHINE-A"
    assert link["alias"] is None

    named = RUN(store.set_link_label(
        user_id=OWNER, link_id=link["link_id"], label="작업실", now=_now(),
    ))
    assert named["label"] == "MACHINE-A"
    assert named["alias"] == "작업실"


def test_renaming_again_and_clearing_the_alias_keeps_the_machine_name() -> None:
    store = pairing.store()
    link = _linked(store, owner=OWNER, node=NODE_A, agent="MACHINE-A")
    RUN(store.set_link_label(
        user_id=OWNER, link_id=link["link_id"], label="작업실", now=_now(),
    ))
    again = RUN(store.set_link_label(
        user_id=OWNER, link_id=link["link_id"], label="서재", now=_now(),
    ))
    assert again["label"] == "MACHINE-A"
    assert again["alias"] == "서재"

    cleared = RUN(store.set_link_label(
        user_id=OWNER, link_id=link["link_id"], label="   ", now=_now(),
    ))
    assert cleared["label"] == "MACHINE-A"
    assert cleared["alias"] is None


def test_an_alias_keeps_the_label_length_and_character_rule() -> None:
    store = pairing.store()
    link = _linked(store, owner=OWNER, node=NODE_A, agent="MACHINE-A")
    too_long = "가" * 200
    with pytest.raises(Exception):
        RUN(store.set_link_label(
            user_id=OWNER, link_id=link["link_id"], label=too_long, now=_now(),
        ))
    # Control characters are dropped, the same as the label rule always did.
    cleaned = RUN(store.set_link_label(
        user_id=OWNER, link_id=link["link_id"], label="작\x00업", now=_now(),
    ))
    assert cleaned["alias"] == "작업"


def test_reconnecting_keeps_the_alias() -> None:
    store = pairing.store()
    link = _linked(store, owner=OWNER, node=NODE_A, agent="MACHINE-A")
    RUN(store.set_link_label(
        user_id=OWNER, link_id=link["link_id"], label="작업실", now=_now(),
    ))
    # The same machine claims again with its own name.
    issued = RUN(store.issue_code(user_id=OWNER, issued_at=_now()))
    again = RUN(store.complete_claim_from_observation(
        agent_name=f"{issued['install_tag']} [C D] MACHINE-A",
        mesh_node_id=NODE_A, now=_now(),
    ))
    assert again["label"] == "MACHINE-A"
    assert again["alias"] == "작업실"


def test_the_shown_name_is_built_in_one_place() -> None:
    assert pc_display_label("MACHINE-A", "작업실") == "작업실 (MACHINE-A)"
    assert pc_display_label("MACHINE-A", None) == "MACHINE-A"
    assert pc_display_label("MACHINE-A", "   ") == "MACHINE-A"
    assert pc_display_label(None, "작업실") == "작업실"
    assert pc_display_label(None, None) is None


def test_another_accounts_alias_is_not_visible() -> None:
    store = pairing.store()
    mine = _linked(store, owner=OWNER, node=NODE_A, agent="MACHINE-A")
    theirs = _linked(store, owner=OTHER, node=NODE_B, agent="MACHINE-B")
    RUN(store.set_link_label(
        user_id=OTHER, link_id=theirs["link_id"], label="남의 별명", now=_now(),
    ))
    listed = RUN(store.links_for_owner(user_id=OWNER))
    assert [link["link_id"] for link in listed] == [mine["link_id"]]
    assert all(link.get("alias") != "남의 별명" for link in listed)


def _request(store) -> object:
    return type("R", (), {"app": type("A", (), {"state": type("S", (), {
        "pc_device_pairing_store": store,
    })()})()})()


def test_the_device_argument_takes_alias_machine_name_shown_shape_and_id6() -> None:
    store = pairing.store()
    link = _linked(store, owner=OWNER, node=NODE_A, agent="MACHINE-A")
    RUN(store.set_link_label(
        user_id=OWNER, link_id=link["link_id"], label="작업실", now=_now(),
    ))
    request = _request(store)
    principal = {"device_scope": "all"}
    for given in ("작업실", "MACHINE-A", "작업실 (MACHINE-A)", device_id6(NODE_A)):
        resolved = RUN(resolve_target_device(
            request, owner_id=OWNER, principal=principal, device_arg=given,
        ))
        assert resolved["device_id"] == NODE_A, given


def test_two_pcs_with_the_same_name_are_refused_with_the_candidates() -> None:
    store = pairing.store()
    first = _linked(store, owner=OWNER, node=NODE_A, agent="MACHINE-A")
    second = _linked(store, owner=OWNER, node=NODE_B, agent="MACHINE-B")
    for link in (first, second):
        RUN(store.set_link_label(
            user_id=OWNER, link_id=link["link_id"], label="작업실", now=_now(),
        ))
    request = _request(store)
    with pytest.raises(McpDeviceRefusal) as refused:
        RUN(resolve_target_device(
            request, owner_id=OWNER, principal={"device_scope": "all"},
            device_arg="작업실",
        ))
    assert refused.value.code == "device_ambiguous"
    assert "작업실" in refused.value.message


def test_a_database_without_the_alias_column_upgrades() -> None:
    """186 이전 모양(alias 칸 없음)에서 186 을 적용하면 칸이 생긴다."""
    connection = sqlite3.connect(":memory:", isolation_level=None)
    connection.row_factory = sqlite3.Row
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name.startswith("186_"):
            continue
        connection.executescript(path.read_text(encoding="utf-8"))
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(pc_device_links)")}
    assert "alias" not in columns

    migration = next(MIGRATIONS.glob("186_*.sql"))
    connection.executescript(migration.read_text(encoding="utf-8"))
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(pc_device_links)")}
    assert "alias" in columns
    # Existing rows keep their label and simply have no alias.
    row = connection.execute(
        "SELECT label, alias FROM pc_device_links LIMIT 1"
    ).fetchone()
    assert row is None or row["alias"] is None


def test_an_existing_label_is_not_split_or_moved() -> None:
    """이미 바꿔 둔 label 은 그대로 둔다(자동으로 쪼개거나 별명으로 옮기지 않는다)."""
    connection = sqlite3.connect(":memory:", isolation_level=None)
    connection.row_factory = sqlite3.Row
    for path in sorted(MIGRATIONS.glob("*.sql")):
        connection.executescript(path.read_text(encoding="utf-8"))
    connection.execute(
        "INSERT INTO pc_device_links (link_id, user_id, mesh_node_id, label, state, "
        "roots_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        ("pclink_" + "a" * 32, OWNER, NODE_A, "K_lipvoice · 컴2", "active", "[]",
         "2026-01-01T00:00:00.000Z", "2026-01-01T00:00:00.000Z"),
    )
    store = D1PcPairingStore(pairing.RealSQLiteD1(connection))
    listed = RUN(store.links_for_owner(user_id=OWNER))
    assert listed[0]["label"] == "K_lipvoice · 컴2"
    assert listed[0]["alias"] is None
