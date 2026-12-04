"""#9124: delayed verified PASS gets CI warning rather than FAIL."""
from pathlib import Path


def test_the_existing_canary_summary_warns_on_verified_late_completion():
    root = Path(__file__).resolve().parents[3]
    workflow = (root / ".github" / "workflows" / "pc-connector-canary.yml").read_text(
        encoding="utf-8",
    )
    script = (root / ".github" / "scripts" / "pc_connector_canary.py").read_text(
        encoding="utf-8",
    )
    assert "PC_CANARY_DELAYED_RESULT=1" in script
    assert "grep -Fxq 'PC_CANARY_DELAYED_RESULT=1'" in workflow
    assert "::warning::Verified PC result completed after the Chat response window" in workflow
    assert 'PASS) state="success"' in workflow
