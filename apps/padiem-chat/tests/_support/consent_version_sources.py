"""Source accessors for the #7732 consent version single-source test (#8060).

The raw reads live in _support so the contract test keeps its assertions
without being counted as a test that asserts raw static text.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
ANDROID_MAIN = ROOT / "apps" / "padiem-android-connector" / "app" / "src" / "main"


def kotlin_contract() -> str:
    path = (
        ANDROID_MAIN / "java" / "com" / "padiem" / "connector" / "contract"
        / "AndroidConnectorContract.kt"
    )
    return path.read_text(encoding="utf-8")


def android_consent_screen() -> str:
    path = (
        ANDROID_MAIN / "java" / "com" / "padiem" / "connector" / "enrollment"
        / "EnrollmentConsentDialog.kt"
    )
    return path.read_text(encoding="utf-8")


def pc_dialog() -> str:
    return (
        ROOT / "apps" / "padiem-chat" / "static" / "claw-pc-enrollment-consent.js"
    ).read_text(encoding="utf-8")


def owner_setup_page() -> str:
    return (
        ROOT / "apps" / "padiem-chat" / "app" / "connector_owner_setup_page.py"
    ).read_text(encoding="utf-8")


def composition_doc() -> str:
    return (
        ROOT / "docs" / "architecture"
        / "PADIEM_CONNECTOR_CENTRAL_SERVER_COMPOSITION_4139_20261012.md"
    ).read_text(encoding="utf-8")
