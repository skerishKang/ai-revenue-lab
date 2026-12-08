"""#9601 PR A: settings order, BYOK home, role label, depth value visibility.

Static contracts over the shipped files: the settings dialog opens with the
Account section, the BYOK form lives in the settings window (the composer
popover keeps one link line), the administrator role renders beside the
member grade, and the thinking-depth select always shows its current value
instead of an empty control.
"""
from __future__ import annotations

from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "static"


def _read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_settings_sections_follow_the_new_order() -> None:
    html = _read("index.html")
    markers = [
        'id="accountSettingsSection"',
        'id="appearanceTitle"',
        'id="languageTitle"',
        'id="clawPushSetting"',
        'id="accountSkillAutoReferenceSection"',
        'id="memorySuggestionSettingsSection"',
        'id="byokSettingsSection"',
        'id="adminSettingsSection"',
    ]
    positions = [html.index(marker) for marker in markers]
    assert positions == sorted(positions), markers
    # The BYOK host sits inside its settings section.
    section_at = html.index('id="byokSettingsSection"')
    host_at = html.index('id="byokSettingsHost"')
    admin_at = html.index('id="adminSettingsSection"')
    assert section_at < host_at < admin_at


def test_byok_form_mounts_in_settings_not_in_the_popover() -> None:
    js = _read("product-capabilities.js")
    assert 'getElementById("byokSettingsHost")' in js
    assert "byokHost.appendChild(customSection)" in js
    # The popover keeps exactly one quiet link line to the settings section.
    assert 'byokLink.id = "modeByokSettingsLink"' in js
    assert "openByokSettings" in js
    # The settings-bound open path replaces the old panel-bound one.
    assert "openByokSettings();\n    syncCustomSection();" in js


def test_depth_select_always_shows_a_value() -> None:
    js = _read("conversation-model-options.js")
    assert "const wantedDepth" in js
    assert "depth.options.length === 0" in js
    assert "depthLabels[wantedDepth] || wantedDepth" in js
    assert "return depthLabels[value] || value || \"\";" in js


def test_administrator_role_renders_beside_the_grade() -> None:
    caps = _read("product-capabilities.js")
    assert "isAdministrator" in caps
    assert "padiem:admin-presence" in caps
    assert "adminRole" in caps
    auth = _read("chat-auth-module.js")
    assert "renderAccountGrade" in auth
    assert "padiem:admin-presence" in auth
    assert "isAdministrator" in auth


def test_auto_update_section_inserts_before_the_admin_section() -> None:
    js = _read("pc-helper-update-ui.js")
    assert 'closest(".settings-panel")' in js
    assert '"#adminSettingsSection"' in js
    assert "panel.insertBefore(settings, insertBefore)" in js


def test_no_important_added_for_the_settings_link() -> None:
    css = _read("mode-presentation.css")
    start = css.index(".mode-byok-settings-link")
    block = css[start:css.index("}", start)]
    assert "!important" not in block
