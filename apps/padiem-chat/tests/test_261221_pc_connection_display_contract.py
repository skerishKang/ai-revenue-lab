"""#10228 — static UI contracts for the one PC connection state source.

The server's six connection_state verdicts are mapped once
(pc-connection-display.js) and every PC surface reads that map instead of
re-deriving a state from online/helper flags. The shared pairing-list snapshot
(PadiemPcConnectFlow) is the default read for the other consumers, and the
device manager / connection toggle prefer it over the broker directory.
"""
from __future__ import annotations

from _support.claw_static import sheet

SERVER_STATES = ("ready", "preparing", "offline", "paused", "none", "check_failed")
LABELS = {
    "ready": ("연결됨", "Connected"),
    "preparing": ("연결 준비 중", "Preparing"),
    "offline": ("현재 연결 끊김", "PC offline"),
    "paused": ("일시 중지", "Paused"),
    "none": ("연결 안 됨", "Not connected"),
    "check_failed": ("확인 실패 · 다시 시도", "Check failed · Try again"),
}
COLORS = {
    "ready": "--success",
    "preparing": "--pc-warning",
    "offline": "--muted",
    "paused": "--pc-warning",
    "none": "--muted",
    "check_failed": "--danger",
}


def test_one_shared_mapping_covers_the_six_server_states_with_words_and_colours():
    display = sheet("pc-connection-display.js")
    for state in SERVER_STATES:
        assert f'    "{state}"' in display or f'"{state}"' in display
        ko, en = LABELS[state]
        assert ko in display and en in display
        assert f"    {state}: Object.freeze({{" in display
    for token in set(COLORS.values()):
        assert token in display
    assert "PadiemPcConnectionDisplay" in display
    assert "link.connection_state" in display
    assert "Array.isArray(links)" in display


def test_index_loads_the_mapping_and_pairing_helper_before_the_surfaces():
    from _support.html_tags import tags_for_page

    scripts = [attrs["src"] for tag, attrs in tags_for_page("index.html")
               if tag == "script" and attrs.get("src")]
    mapping = scripts.index("./pc-connection-display.js")
    for later in (
        "./pc-connect-flow.js", "./claw-connection-state.js",
        "./claw-composer-connection-status.js", "./claw-home-choices.js",
        "./claw-connection-chips.js", "./claw-device-manager-pairings.js",
        "./claw-device-manager.js",
    ):
        assert mapping < scripts.index(later), later
    assert scripts.index("./claw-device-manager-pairings.js") < scripts.index(
        "./claw-device-manager.js")


def test_flow_reads_the_server_connection_state_instead_of_recomputing_it():
    flow = sheet("pc-connect-flow.js")
    assert "function connectionDisplay()" in flow
    assert "display.aggregate(state.links)" in flow
    assert "onlineLinks" not in flow and "offlineLinks" not in flow
    assert "state === \"connected\"" not in flow
    assert "connection_state: classifiedState()" in flow
    assert "api.label(link.connection_state)" in flow


def test_connection_state_and_composer_delegate_to_the_shared_map():
    state_js = sheet("claw-connection-state.js")
    assert "serverVerdict" in state_js
    assert "snapshot.connection_state" in state_js
    assert "window.PadiemPcConnectionDisplay" in state_js
    composer = sheet("claw-composer-connection-status.js")
    assert "window.PadiemPcConnectionDisplay" in composer
    assert "shared.classifyPairing(snapshot)" in composer
    assert 'if (next === "ready") return t.connectedHint;' in composer or \
        'if (next === "ready" || next === "connected") return t.connectedHint;' in composer


def test_home_card_event_handling_uses_the_shared_map():
    home = sheet("claw-home-choices.js")
    assert "window.PadiemPcConnectionDisplay" in home
    assert "api.of(key)" in home
    assert "statusText.textContent = display ? display.label" in home
    assert "statusText.style.color = display ? display.color" in home
    assert "VOCAB_STATE" not in home


def test_device_manager_prefers_pairings_and_keeps_broker_only_as_fallback():
    manager = sheet("claw-device-manager.js")
    helper = sheet("claw-device-manager-pairings.js")
    assert "readSharedPairings" in manager
    assert "PadiemPcConnectFlow" in manager
    assert "PadiemClawDeviceManagerPairings" in manager
    assert "applyPairingDirectory" in manager
    assert "device_directory_unconfigured" in manager  # legacy broker fallback stays
    assert "link.connection_state" in helper
    assert "link.online" not in helper
    assert "state: state" in helper and "connectionState: state" in helper
    assert "api.of(device.connectionState).label" in manager


def test_connection_chips_prefer_pairings_and_use_link_pause_resume():
    chips = sheet("claw-connection-chips.js")
    assert "PadiemPcConnectionDisplay" in chips
    assert "pairingNow?Promise.resolve(pairingNow)" in chips
    assert '"/api/pc/pairings/"+encodeURIComponent(link.link_id)' in chips
    assert '"/pause":"/resume"' in chips
    assert "SERVER_STATES.includes(state)" in chips
    assert '"/api/claw/local-access/devices"' in chips  # legacy fallback only
    assert 'method:"POST"' in chips


def test_shared_snapshot_consumers_use_the_flow_and_report_remaining_fallbacks():
    card = sheet("pc-pairing-card.js")
    assert "flow && typeof flow.refresh === \"function\"" in card
    assert "await flow.refresh()" in card
    command = sheet("pc-command-ready.js")
    assert "window.PadiemPcConnectFlow" in command
    deleg = sheet("pc-delegation-settings.js")
    assert "root.PadiemPcConnectFlow" in deleg
    assert "return flow.read();" in deleg
    mcp = sheet("mcp-gateway-settings.js")
    assert "root.PadiemPcConnectFlow" in mcp
    assert "return flow.read();" in mcp
    admin = sheet("admin.js")
    admin_html = sheet("admin.html")
    assert "flow.sharedFetch(\"/api/pc/pairings\")" in admin
    assert admin_html.index("./pc-connection-display.js") < admin_html.index("./pc-connect-flow.js")
    assert admin_html.index("./pc-connect-flow.js") < admin_html.index("./admin.js")
    for util in ("util-tools.js", "util-pdfmd.js"):
        text = sheet(util)
        assert "window.PadiemPcConnectFlow?.sharedFetch" in text, util
        assert "/api/pc/pairings" in text, util  # fetch fallback for pages without the flow


def test_council_apps_remain_out_of_scope():
    # Owner boundary: the council apps belong to the council CTO. This lane
    # only lists their direct pairing read in the report and edits nothing.
    council = sheet("../../padiem-council-apps/static/council-app.js")
    assert "/api/pc/pairings" in council
    assert "PadiemPcConnectFlow" not in council
