"""#9407-8: readable connection-state headlines for the Claw cards."""
from pathlib import Path
import re

STATIC = Path(__file__).resolve().parents[1] / "static"
CSS = (STATIC / "claw-focus-layout.css").read_text(encoding="utf-8")
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
SELECTOR = (
    '.app-shell[data-state="claw"] .claw-workspace[data-view="general"] '
    '~ .conversation .claw-home-card > .claw-card-status'
)


def test_claw_connection_headline_has_at_least_twelve_px():
    match = re.search(re.escape(SELECTOR) + r"\s*\{([^{}]+)\}", CSS)
    assert match is not None
    declarations = dict(re.findall(r"([\w-]+)\s*:\s*([^;]+);", match.group(1)))
    assert float(declarations["font-size"].removesuffix("px")) >= 12
    assert float(declarations["max-width"].removesuffix("px")) >= 100
    assert float(declarations["line-height"]) >= 1.3
    assert declarations["position"].strip() == "absolute"
    assert declarations["text-align"].strip() == "right"
    assert "!important" not in match.group(1)


def test_connection_status_headlines_keep_real_state_and_accessible_controls():
    for key in ("clawPcCardStatus", "clawDriveCardStatus", "clawGithubCardStatus"):
        assert HTML.count(f'id="{key}"') == 1
    assert "claw-connection-toggle" in HTML
    assert "claw-connection-label" in CSS
