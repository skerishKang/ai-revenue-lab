"""Tool/continuation rounds: the Engine stamps Chat attribution, reads only.

Orchestration turns execute in the Engine, so their B14 calls ride the
Engine transports. The collector identity already carries the product
(``chat``/``claw`` from the app id); these tests pin that the correlation
headers built from that identity also stamp the fixed
``x-padiem-client-app: padiem-chat`` — and that turns without a Chat/Claw
identity (including the apps_ai lanes, whose own attribution is applied by
the loopback binding) gain no such header here.
"""
from __future__ import annotations

from app.cloudflare_transport import _correlation_header
from app.pc_work_metrics import (
    PcWorkMetricsCollector,
    reset_pc_work_metrics,
    set_pc_work_metrics,
)

TURN_ID = "pcturn_" + "a" * 64


def _headers_for(product: str | None) -> dict[str, str]:
    if product is None:
        return _correlation_header()
    collector = PcWorkMetricsCollector(TURN_ID)
    collector.ledger_identity = {
        "product": product,
        "subject_ref": "usr_synthetic",
        "session_ref": TURN_ID,
    }
    token = set_pc_work_metrics(collector)
    try:
        return _correlation_header()
    finally:
        reset_pc_work_metrics(token)


def test_chat_identity_stamps_padiem_chat_client_app():
    headers = _headers_for("chat")
    assert headers["X-Padiem-Product"] == "chat"
    assert headers["X-Padiem-Client-App"] == "padiem-chat"


def test_claw_identity_stamps_padiem_chat_client_app():
    headers = _headers_for("claw")
    assert headers["X-Padiem-Product"] == "claw"
    assert headers["X-Padiem-Client-App"] == "padiem-chat"


def test_no_identity_means_no_client_app_stamp():
    headers = _headers_for(None)
    assert "X-Padiem-Client-App" not in headers
    assert "X-Padiem-Product" not in headers


def test_non_chat_products_are_not_stamped():
    for product in ("engine", "b66", "unknown"):
        headers = _headers_for(product)
        assert "X-Padiem-Client-App" not in headers, product
