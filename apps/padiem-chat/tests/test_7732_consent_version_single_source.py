"""#7732: the accepted enrollment consent versions are decided in ONE place.

The server owns the list: `padiem_connector_enrollment.CONNECTOR_ENROLLMENT_UI_CONSENT_VERSIONS`.
Each UI sends its own version from that list — the Android app (its Kotlin
contract and its consent wording), the PC web dialog and the owner setup page —
and the architecture document names the list instead of a copied literal. The
app and static sources are read as text, so a client value that drifts from the
server fails here instead of turning into a 403 on a real device.
"""
from __future__ import annotations

import re
from pathlib import Path
from xml.etree import ElementTree

from padiem_control_plane.padiem_connector_enrollment import (
    CONNECTOR_ENROLLMENT_ANDROID_UI_CONSENT_VERSION,
    CONNECTOR_ENROLLMENT_PC_UI_CONSENT_VERSION,
    CONNECTOR_ENROLLMENT_UI_CONSENT_VERSIONS,
)

ROOT = Path(__file__).resolve().parents[3]
ANDROID_MAIN = ROOT / "apps" / "padiem-android-connector" / "app" / "src" / "main"
KOTLIN_CONTRACT = ANDROID_MAIN / "java" / "com" / "padiem" / "connector" / "contract" / "AndroidConnectorContract.kt"
ANDROID_STRINGS = ANDROID_MAIN / "res" / "values" / "strings.xml"
ANDROID_CONSENT_SCREEN = ANDROID_MAIN / "java" / "com" / "padiem" / "connector" / "enrollment" / "EnrollmentConsentDialog.kt"
PC_DIALOG = ROOT / "apps" / "padiem-chat" / "static" / "claw-pc-enrollment-consent.js"
OWNER_SETUP = ROOT / "apps" / "padiem-chat" / "app" / "connector_owner_setup_page.py"
COMPOSITION_DOC = ROOT / "docs" / "architecture" / "PADIEM_CONNECTOR_CENTRAL_SERVER_COMPOSITION_4139_20261012.md"
CONSENT_WORDING = (
    "enrollment_consent_title",
    "enrollment_consent_allowed_title",
    "enrollment_consent_allowed_body",
    "enrollment_consent_denied_title",
    "enrollment_consent_denied_body",
    "enrollment_consent_ack",
    "enrollment_consent_confirm",
    "enrollment_consent_cancel",
)


def _kotlin_const(name: str) -> str:
    found = re.findall(rf'^\s*const val {name} = "([^"]*)"\s*$', KOTLIN_CONTRACT.read_text(encoding="utf-8"), re.M)
    assert len(found) == 1, name
    return found[0]


def _pc_dialog_version() -> list[str]:
    return re.findall(r'const CONSENT_VERSION = "([^"]*)";', PC_DIALOG.read_text(encoding="utf-8"))


def test_the_android_app_sends_the_server_android_version() -> None:
    assert _kotlin_const("ENROLLMENT_CONSENT_VERSION") == CONNECTOR_ENROLLMENT_ANDROID_UI_CONSENT_VERSION
    assert CONNECTOR_ENROLLMENT_ANDROID_UI_CONSENT_VERSION in CONNECTOR_ENROLLMENT_UI_CONSENT_VERSIONS


def test_the_android_app_posts_to_the_route_that_compares_that_version() -> None:
    from app.android_device_enrollment_routes import (
        ANDROID_ENROLLMENT_CHALLENGE_PATH,
        ANDROID_ENROLLMENT_CONFIRMATION_VERSION,
    )

    assert _kotlin_const("ENROLLMENT_CHALLENGE_PATH") == ANDROID_ENROLLMENT_CHALLENGE_PATH
    assert ANDROID_ENROLLMENT_CONFIRMATION_VERSION == CONNECTOR_ENROLLMENT_ANDROID_UI_CONSENT_VERSION
    assert _kotlin_const("ENROLLMENT_CONSENT_REQUIRED") == "connector_enrollment_explicit_consent_required"


def test_the_accepted_android_version_has_its_consent_screen_and_wording_in_the_app() -> None:
    strings = {
        node.get("name"): (node.text or "").strip()
        for node in ElementTree.parse(ANDROID_STRINGS).getroot().findall("string")
    }
    for key in CONSENT_WORDING:
        assert strings.get(key), key
    # Same scope as the PC dialog: what the consent allows, and what it does not.
    assert "휴대폰" in strings["enrollment_consent_allowed_body"]
    assert "허용되지 않습니다" in strings["enrollment_consent_denied_body"]
    screen = ANDROID_CONSENT_SCREEN.read_text(encoding="utf-8")
    for key in CONSENT_WORDING:
        assert f"R.string.{key}" in screen, key


def test_the_pc_clients_send_the_server_pc_version() -> None:
    assert _pc_dialog_version() == [CONNECTOR_ENROLLMENT_PC_UI_CONSENT_VERSION]
    page = OWNER_SETUP.read_text(encoding="utf-8")
    assert re.findall(r'confirmation_version: "([^"]*)"', page) == [CONNECTOR_ENROLLMENT_PC_UI_CONSENT_VERSION]


def test_every_accepted_version_is_sent_by_a_ui_in_this_repository() -> None:
    """The list holds exactly the versions a UI here shows and sends — never
    a version without its screen, and never "any version"."""
    sent = {_kotlin_const("ENROLLMENT_CONSENT_VERSION"), *_pc_dialog_version()}
    assert CONNECTOR_ENROLLMENT_UI_CONSENT_VERSIONS == sent


def test_the_composition_document_names_the_single_list() -> None:
    text = COMPOSITION_DOC.read_text(encoding="utf-8")
    assert "CONNECTOR_ENROLLMENT_UI_CONSENT_VERSIONS" in text
    assert "require the exact confirmation version `pc-enrollment-consent-v1`" not in text
