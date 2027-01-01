"""Spoken phone target: word rule, device choice, guidance and phone-only tools."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.chat_pc_choice import _pcs
from app.phone_file_lane import (
    PHONE_NOT_CONNECTED_TEXTS, device_kind_choice, says_phone,
)

PC_NODE = "k0pVCZx5VqYn8P9FW23CaqTNZWHGSlLASVKF1tqJTPRjRGBOhcTfgZbmfi$D62t1"
PHONE_NODE = "phone-device"


def _pc_link():
    return {
        "link_id": "link-pc", "user_id": "owner", "mesh_node_id": PC_NODE,
        "label": "사무실", "state": "active", "paused_at": None,
        "device_kind": "pc", "roots": [],
    }


def _phone_link():
    return {
        "link_id": "link-phone", "user_id": "owner", "mesh_node_id": PHONE_NODE,
        "label": "내 휴대폰", "state": "active", "paused_at": None,
        "device_kind": "phone", "roots": [],
    }


# -- (1) one syllable '폰' is not the phone word -------------------------------

@pytest.mark.parametrize("text", ["쿠폰 보여줘", "폰트 파일 찾아줘", "아이폰 케이스 목록"])
def test_phone_word_does_not_match_other_words(text: str):
    assert says_phone(text) is False


@pytest.mark.parametrize("text", ["내 폰에서 사진 목록 보여줘", "휴대폰 파일 읽어줘", "my phone files"])
def test_phone_word_matches_a_real_phone_target(text: str):
    assert says_phone(text) is True


# -- (2) an unconnected phone never falls back to the PC ----------------------

@pytest.mark.asyncio
async def test_unconnected_phone_answers_no_phone_and_does_not_use_the_pc(monkeypatch):
    from app import chat_connection_guidance, chat_connector_tools, pc_work_context

    async def no_connector_note(request, *, uid, user_text):
        return None

    async def not_a_google_turn(request, *, uid, user_text):
        return False

    async def linked(request, uid):
        return [_pc_link()]

    monkeypatch.setattr(chat_connector_tools, "connector_connect_guidance", no_connector_note)
    monkeypatch.setattr(chat_connector_tools, "google_connector_turn_for_text", not_a_google_turn)
    monkeypatch.setattr(pc_work_context, "linked_pc_targets", linked)
    request = SimpleNamespace(headers={})

    result = await chat_connection_guidance.direct_connection_guidance(
        request, uid="owner", user_text="내 폰에서 파일 목록 보여줘",
    )
    assert result == PHONE_NOT_CONNECTED_TEXTS["ko"]
    assert device_kind_choice([_pc_link()], "내 폰에서 파일 목록 보여줘") == ("phone_missing", [])


# -- (3) the PC-only owner link never picks a phone ---------------------------

def test_owner_pc_link_never_selects_a_phone():
    from app.pc_owner_link import select_owner_pc_link

    assert select_owner_pc_link([_phone_link()], owner_id="owner").resolved is False
    chosen = select_owner_pc_link([_phone_link(), _pc_link()], owner_id="owner")
    assert chosen.resolved is True
    assert chosen.link["mesh_node_id"] == PC_NODE


# -- (5) the engine copy tool is handed only for a phone -----------------------

def test_copy_tool_is_listed_only_for_a_phone():
    from app.oracle_mesh_engine_files import _pc_files_context_tools

    assert "claw.pc.copy_file" in _pc_files_context_tools(None, phone=True)
    assert "claw.pc.copy_file" not in _pc_files_context_tools(None, phone=False)


def test_phone_is_retained_in_device_choice_candidates():
    phone = {"mesh_node_id": "phone-device", "label": "내 휴대폰", "device_kind": "phone"}
    pc = {"mesh_node_id": "pc-device", "label": "사무실", "device_kind": "pc"}
    assert _pcs([phone, pc]) == [phone, pc]


def test_untyped_rows_remain_legacy_pc_choices():
    old = {"mesh_node_id": "legacy-device", "label": "예전 컴퓨터"}
    assert _pcs([old]) == [old]
