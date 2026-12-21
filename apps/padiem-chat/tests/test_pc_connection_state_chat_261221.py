"""1단계-①: Chat guidance and the omission reason read the one connection state."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app import chat_pc_drive, chat_pc_exclusion
from app.chat_pc_drive import PC_CONNECTION_NONE, PC_CONNECTION_UNKNOWN, chat_pc_connection_state
from _support.pc_connection_state import (
    NODE,
    OWNER,
    OTHER,
    DriveStore,
    PairingStore,
    PresenceStore,
    SelectionStore,
    _helper_row,
    _link,
    _owner,
    _presence_row,
    _request,
    _true,
)

pytestmark = pytest.mark.asyncio


async def test_chat_none_requires_no_owner_pc_link(monkeypatch):
    monkeypatch.setattr(chat_pc_drive, "_resolve_chat_owner", _owner)
    empty = _request(
        pairing=PairingStore([]),
        presence=PresenceStore(_presence_row(datetime.now(timezone.utc))),
        drive=DriveStore(None),
        mesh=False,
    )
    assert await chat_pc_connection_state(empty, uid=OWNER) == PC_CONNECTION_NONE
    other = _request(
        pairing=PairingStore([_link(user_id=OTHER)]),
        presence=PresenceStore(_presence_row(datetime.now(timezone.utc))),
        drive=DriveStore(None),
    )
    assert await chat_pc_connection_state(other, uid=OWNER) == PC_CONNECTION_NONE
    offline = _request(
        pairing=PairingStore([_link()]),
        presence=PresenceStore(_presence_row(
            datetime.now(timezone.utc), connected=False,
        )),
        drive=DriveStore(None),
    )
    assert await chat_pc_connection_state(offline, uid=OWNER) == PC_CONNECTION_UNKNOWN


async def test_omission_reason_uses_state_and_keeps_selected_unconfirmed(monkeypatch):
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(chat_pc_drive, "_resolve_chat_owner", _owner)
    monkeypatch.setattr(
        chat_pc_drive, "chat_pc_route_declares_tools",
        lambda request, model_id: _true(),
    )
    offline = _request(
        pairing=PairingStore([_link()]),
        presence=PresenceStore(_presence_row(now, connected=False)),
        drive=DriveStore(_helper_row(now)),
        selection=SelectionStore(NODE),
    )
    reason = await chat_pc_exclusion.pc_tool_omission_reason(
        offline, uid=OWNER, model_id="supported/model",
    )
    assert reason == "selected_device_unconfirmed"
    no_link = _request(
        pairing=PairingStore([]),
        presence=PresenceStore(None),
        drive=DriveStore(None),
        selection=SelectionStore(None),
    )
    reason = await chat_pc_exclusion.pc_tool_omission_reason(
        no_link, uid=OWNER, model_id="supported/model",
    )
    assert reason == "pc_not_verified"
