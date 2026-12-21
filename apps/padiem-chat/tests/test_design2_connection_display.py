"""Design repair: mutually consistent, legible connection status controls."""
from __future__ import annotations

from _support.claw_static import sheet
from css_rules import declaration, find_rules_with_selector, parse_rules


def rule(file: str, selector: str):
    rules = find_rules_with_selector(parse_rules(sheet(file)), selector)
    assert rules, (file, selector)
    return rules[0]


def test_connected_composer_hides_connect_action_from_either_authoritative_view():
    flow = sheet("pc-connect-flow.js")
    composer = sheet("claw-composer-connection-status.js")
    assert 'action.hidden = connected || chip.dataset.state === "ready" || shown !== "none";' in flow
    assert 'connectAction.hidden = signedOut || state === "ready" ||' in composer
    assert 'state === "connected" || button.dataset.pcConnectDisplay !== "none"' in composer
    assert 'const flow = window.PadiemPcConnectFlow;' in composer
    assert 'button.addEventListener("click"' in composer


def test_all_linked_card_statuses_use_same_success_token():
    script = sheet("claw-connection-chips.js")
    assert 'el.style.color=value==="on"?"var(--success)":"var(--muted)"' in script
    assert '["pc","drive","github"]' in script


def test_off_switch_never_uses_error_red():
    css = sheet("claw-focus-layout.css")
    pc = rule("claw-focus-layout.css", '.app-shell[data-state="claw"] .claw-home-card[data-claw-card="computer"] .claw-connection-toggle[data-pc-paused="true"] .claw-state-off')
    all_off = rule("claw-focus-layout.css", '.app-shell[data-state="claw"] .claw-home-card .claw-connection-toggle[data-connection-state="off"] .claw-state-off')
    assert declaration(pc, "color") == declaration(all_off, "color") == "var(--muted)"
    assert declaration(pc, "background") == declaration(all_off, "background") == "var(--card-bg)"
    assert "rgba(220, 38, 38" not in css


def test_dark_connect_action_uses_theme_ink_with_contrast():
    action = rule("pc-connect-flow.css", ".pc-connect-chip-action")
    assert declaration(action, "background") == "var(--panel)"
    assert declaration(action, "color") == "var(--text)"
    assert declaration(action, "border") == "1px solid var(--line)"
    assert declaration(action, "font-weight") == "700"


def test_first_screen_title_has_room_above():
    panel = rule("claw-focus-layout.css", 'html[data-theme="padiem-glass"] .app-shell[data-state="claw"] .claw-task-hub')
    assert declaration(panel, "padding") == "10px 0 0"
