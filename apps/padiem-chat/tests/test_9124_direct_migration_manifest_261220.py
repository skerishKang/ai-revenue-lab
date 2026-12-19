"""#9124: the old update path hands one PC its own one-use direct-migration ticket.

The manifest route is the real one. Only the queue store is a stand-in: it records the device
id it was asked about and answers one sealed ticket. The ticket value never reaches the log.
"""
from __future__ import annotations

import logging

import pytest
from starlette.testclient import TestClient

from app.app_factory import create_app
from app.pc_helper_update import UPDATER_SHA256, updater_download_url
from app.pc_helper_version_routes import DIRECT_DOOR_ORIGIN_ENV, HELPER_VERSION_PATH
from _support.ops_audit_helpers import SETTINGS

URL = "https://downloads.example.test/pc-helper/0.3.0-rc1/padiem-user-helper.exe"
SHA = "a" * 64
DEVICE = "pd-471759fc"
HANDLE = "d" * 64
EXPIRES = "2026-12-20T02:10:00.000Z"
DOOR = "https://mcp.padiem.net"
BASE = {"version": "0.3.0-rc1", "sha256": SHA, "download_url": URL,
        "min_supported_version": "0.3.0-rc1"}


class _Store:
    def __init__(self, answer):
        self.answer = answer
        self.asked = []

    async def seal_direct_migration_ticket_for_device(self, *, device_id, now):
        self.asked.append(device_id)
        return self.answer


def _answer(monkeypatch, *, switch="on", origin=DOOR, store=None, headers=None, self_refresh=None):
    if self_refresh is None:
        monkeypatch.delenv("PC_HELPER_UPDATER_SELF_REFRESH", raising=False)
    else:
        monkeypatch.setenv("PC_HELPER_UPDATER_SELF_REFRESH", self_refresh)
    monkeypatch.delenv("MESH_QUEUE_PC_HELPER_DIRECT_MIGRATION", raising=False)
    monkeypatch.delenv(DIRECT_DOOR_ORIGIN_ENV, raising=False)
    if switch is not None:
        monkeypatch.setenv("MESH_QUEUE_PC_HELPER_DIRECT_MIGRATION", switch)
    if origin is not None:
        monkeypatch.setenv(DIRECT_DOOR_ORIGIN_ENV, origin)
    app = create_app(settings=SETTINGS, history_store=object())
    app.state.pc_pairing_user_helper_url = URL
    app.state.pc_pairing_user_helper_sha256 = SHA
    app.state.pc_device_pairing_store = store if store is not None else _Store(
        {"handle": HANDLE, "expires_at": EXPIRES, "link_id": "pclink_" + "e" * 32})
    with TestClient(app) as client:
        return client.get(HELPER_VERSION_PATH, headers=headers or {})


def test_off_by_default_answers_only_the_plain_manifest(monkeypatch):
    response = _answer(monkeypatch, switch=None, origin=None, headers={"X-Padiem-Device-Id": DEVICE})
    assert response.status_code == 200
    assert response.json() == BASE
    assert "no-store" in response.headers["Cache-Control"]


@pytest.mark.parametrize("value", ["", "0", "off", "yes"])
def test_anything_but_one_true_or_on_has_no_block(monkeypatch, value):
    response = _answer(monkeypatch, switch=value, headers={"X-Padiem-Device-Id": DEVICE})
    assert response.json() == BASE


@pytest.mark.parametrize("origin", [None, "", "http://mcp.padiem.net", "https://mcp.padiem.net/x",
                                    "https://u@mcp.padiem.net", "https://mcp.padiem.net:444",
                                    "https://mcp.padiem.net?q=1"])
def test_a_missing_or_odd_door_origin_has_no_block(monkeypatch, origin):
    response = _answer(monkeypatch, origin=origin, headers={"X-Padiem-Device-Id": DEVICE})
    assert response.json() == BASE


@pytest.mark.parametrize("device", [None, "", "471759fc", "pd-471759fG", "pd-471759fc0"])
def test_a_request_without_a_valid_device_id_has_no_block(monkeypatch, device):
    store = _Store({"handle": HANDLE, "expires_at": EXPIRES, "link_id": "pclink_" + "e" * 32})
    headers = {"X-Padiem-Device-Id": device} if device is not None else {}
    assert _answer(monkeypatch, store=store, headers=headers).json() == BASE
    assert not store.asked


def test_an_eligible_pc_gets_only_its_own_ticket_and_it_is_not_logged(monkeypatch, caplog):
    store = _Store({"handle": HANDLE, "expires_at": EXPIRES, "link_id": "pclink_" + "e" * 32})
    with caplog.at_level(logging.DEBUG):
        response = _answer(monkeypatch, store=store, headers={"X-Padiem-Device-Id": DEVICE})
    assert store.asked == [DEVICE]
    assert response.json() == {**BASE, "direct_path": {
        "door_origin": DOOR, "report_origin": "https://chat.example.test",
        "ticket": HANDLE + "." + EXPIRES, "expires_at": EXPIRES}}
    assert "no-store" in response.headers["Cache-Control"]
    assert HANDLE not in caplog.text


def test_the_self_refresh_fields_travel_beside_the_block(monkeypatch):
    response = _answer(monkeypatch, headers={"X-Padiem-Device-Id": DEVICE}, self_refresh="on")
    body = response.json()
    assert body["updater_sha256"] == UPDATER_SHA256 and body["updater_url"] == updater_download_url()
    assert set(body["direct_path"]) == {"door_origin", "report_origin", "ticket", "expires_at"}


@pytest.mark.parametrize("answer", [None, {}, {"handle": "x"}, {"handle": HANDLE, "expires_at": 7}])
def test_a_refused_seal_keeps_the_manifest_plain(monkeypatch, answer):
    store = _Store(answer)
    assert _answer(monkeypatch, store=store, headers={"X-Padiem-Device-Id": DEVICE}).json() == BASE


def test_a_failing_store_keeps_the_manifest_plain(monkeypatch):
    class Broken:
        async def seal_direct_migration_ticket_for_device(self, *, device_id, now):
            raise RuntimeError("queue down")

    response = _answer(monkeypatch, store=Broken(), headers={"X-Padiem-Device-Id": DEVICE})
    assert response.status_code == 200 and response.json() == BASE
