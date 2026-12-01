"""#헝거8: connector computer page copy and layout contract.

Executed browser behaviour is pinned by ``pc_pairing_card_harness.js`` (the
row's drive/last-seen line and its existing rename route) and by the local
headless before/after captures. These source checks guard the page-facing
choices: one back action, content-sized directory, no landing portrait.
"""
from __future__ import annotations

from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "static"


def _sheet(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_the_back_action_does_not_repeat_the_page_title():
    html = _sheet("index.html")
    assert 'id="connectorDetailBack" type="button">← 뒤로<' in html
    assert 'id="connectorDetailBack" type="button">← 연결<' not in html


def test_the_connectors_page_does_not_reuse_the_landing_portrait():
    sheet = _sheet("standalone-views.css")
    for selector in (
        '.app-shell[data-state="connectors"] .main-panel::before',
        '.app-shell[data-state="connectors"] .glass-shell-portrait',
        '.app-shell[data-state="connectors"] .glass-shell-field',
    ):
        assert selector in sheet
    assert "display: none;" in sheet


def test_the_connector_directory_is_content_sized_with_the_same_cap():
    sheet = _sheet("padiem-glass-panel-layout.css")
    # The override is additive: the shared settings/connector lane remains, and
    # the directory only changes its own height to auto under the original cap.
    assert 'html[data-theme="padiem-glass"] body .app-shell[data-state="settings"] .settings-advanced-view,\n' in sheet
    assert 'html[data-theme="padiem-glass"] body .app-shell[data-state="connectors"] .connectors-view {\n    height: auto;' in sheet
    assert "max-height: var(--padiem-six-panel-height);" in sheet


def test_the_row_detail_uses_theme_ink_and_the_existing_card_response():
    css = _sheet("pc-pairing-card.css")
    assert ".pc-pairing-detail" in css
    assert "color: var(--text);" in css
    script = _sheet("pc-pairing-card.js")
    assert "link.drivesStatus" in script
    assert "link.last_seen_at" in script
    assert "deviceDetail(link, t)" in script