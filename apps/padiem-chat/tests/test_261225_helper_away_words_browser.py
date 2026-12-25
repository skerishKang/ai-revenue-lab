"""The PC row, the composer hint, the PC list and the device manager say why a PC is offline.

The state word stays 현재 연결 끊김. The sentence is added only for a link that carries the server's
``offline_reason``; a PC on the old path shows exactly what it showed before.
"""
from __future__ import annotations

import json
import re

import pytest

pytest.importorskip("playwright.sync_api")

from _support.glass_browser_9407 import calendar_browser, calendar_site  # noqa: E402, F401

KO = "PC가 꺼져 있거나, 로그인하지 않았거나, 연결 프로그램이 멈춰 있어요."
EN = "The PC may be off, not signed in, or the connector may have stopped."


def _link(name, letter, **extra):
    return {"link_id": "link." + letter * 32, "state": "active", "online": False,
            "connection_state": "offline", "label": name, "mesh_node_id": "node//" + letter,
            "offline_reason": None, "last_seen_at": "2026-12-24T01:02:00Z", **extra}


AWAY = _link("작업실 PC", "a", offline_reason="helper_away")
OLD = _link("옛 길 PC", "b")
READY = _link("켜진 PC", "c", online=True, connection_state="ready")


def _answers(value):
    body = json.dumps(value, ensure_ascii=False)
    return lambda route: route.fulfill(status=200, content_type="application/json", body=body)


def _open(page, site, pairings):
    page.set_viewport_size({"width": 390, "height": 844})
    signed_in = {"ok": True, "ready": True, "authenticated": True, "history_ready": True,
                 "user": {"email": "member@example.invalid", "name": "Member"}}
    for path, answer in ((r".*/api/.*$", {}), (r".*/api/auth/status$", signed_in),
                         (r".*/api/pc/pairings$", pairings)):
        page.route(re.compile(path), _answers(answer))
    page.goto(site, wait_until="domcontentloaded")
    page.wait_for_function("() => window.PadiemAuthGate?.authenticated?.() === true", timeout=15000)


def _screens(page, links, lang="ko"):
    page.wait_for_function(
        "(n) => window.PadiemPcConnectFlow?.current?.().links.length === n", arg=len(links), timeout=15000)
    page.evaluate("""() => {
      document.getElementById('connectorsNavButton').click();
      window.PadiemConnectorPages?.open?.('computer');
    }""")
    page.wait_for_function(
        "(n) => document.querySelectorAll('#pcPairingSection .pc-pairing-detail').length === n",
        arg=len(links), timeout=15000)
    return page.evaluate("""(lang) => {
      document.documentElement.lang = lang;
      const flow = window.PadiemPcConnectFlow;
      const links = flow.current().links;
      flow.togglePopover(document.getElementById('composerPcStatus'));
      const popover = [...document.querySelectorAll('.pc-connect-popover .pc-pairing-list > li')];
      return {
        card: links.map((link) => window.PadiemPcPairingRowDetail.text(link)),
        drawn: [...document.querySelectorAll('#pcPairingSection .pc-pairing-detail')].map((n) => n.textContent),
        badge: [...document.querySelectorAll('#pcPairingSection .pc-pairing-state')].map((n) => n.textContent),
        popover: popover.map((n) => n.textContent),
        whole: [...document.querySelectorAll('.pc-pairing-detail')]
          .every((n) => n.scrollWidth <= n.clientWidth + 1),
        hint: document.getElementById('composerPcStatus').getAttribute('aria-label'),
        shared: window.PadiemPcConnectionDisplay.sharedOfflineReason(links),
        manager: window.PadiemClawDeviceManagerPairings.derive(flow.current()).devices
          .map((device) => device.offlineReason),
      };
    }""", lang)


def test_only_the_pc_with_a_silent_helper_gets_the_sentence(calendar_browser, calendar_site):
    page = calendar_browser.new_page()
    try:
        _open(page, calendar_site, {"ok": True, "links": [AWAY, OLD, READY], "codes": []})
        seen = _screens(page, [AWAY, OLD, READY])
        for surface in ("card", "drawn"):
            assert [KO in text for text in seen[surface]] == [True, False, False], (surface, seen[surface])
        assert "작업실 PC" in seen["popover"][0] and seen["popover"][1] == KO and len(seen["popover"]) == 4
        assert seen["badge"][0].startswith("현재 연결 끊김") and seen["badge"][1].startswith("현재 연결 끊김")
        assert seen["whole"] is True, "the sentence must not be cut on a 390 px screen"
        assert seen["manager"] == [KO, "", ""]
        assert seen["shared"] == "" and KO not in seen["hint"]
    finally:
        page.close()


@pytest.mark.parametrize("links,expected", [([AWAY], True), ([OLD], False), ([AWAY, OLD], False)])
def test_the_composer_hint_speaks_only_when_every_offline_pc_agrees(calendar_browser, calendar_site, links, expected):
    page = calendar_browser.new_page()
    try:
        _open(page, calendar_site, {"ok": True, "links": links, "codes": []})
        assert (KO in _screens(page, links)["hint"]) is expected
    finally:
        page.close()


def test_the_english_screen_says_the_same(calendar_browser, calendar_site):
    page = calendar_browser.new_page()
    try:
        _open(page, calendar_site, {"ok": True, "links": [AWAY], "codes": []})
        seen = _screens(page, [AWAY], lang="en")
        assert EN in seen["card"][0] and seen["shared"] == EN and seen["manager"] == [EN]
    finally:
        page.close()
