"""#3930 public live SSE for all canonical signed-in USERs, no canary secret."""
from __future__ import annotations
from types import SimpleNamespace

from app.claw_live_canary import live_stream_allowed, valid_canonical_subject
from _support.live_sse_relay import SUBJECT

OTHER = "sub_" + "8" * 32


def test_canonical_subject_validation_and_server_flag_without_secret():
    assert live_stream_allowed(SimpleNamespace(claw_live_sse_enabled=True), SUBJECT)
    assert live_stream_allowed(SimpleNamespace(claw_live_sse_enabled=True), OTHER)
    for invalid in ("sub_", "sub_123", "sub_"+"a"*200, "sub_"+"0"*15+"!", 34, None):
        assert not valid_canonical_subject(invalid)
        assert not live_stream_allowed(SimpleNamespace(claw_live_sse_enabled=True), invalid)
    assert not live_stream_allowed(SimpleNamespace(claw_live_sse_enabled=False), SUBJECT)


def test_worker_does_not_depend_on_single_subject_secret():
    from pathlib import Path
    from app.app_factory import create_app
    app = create_app()
    assert app.state.claw_live_sse_enabled is False
    assert not hasattr(app.state, "claw_live_sse_canary_subject_id")
    worker = (Path(__file__).resolve().parents[1] / "worker.py").read_text(encoding="utf-8")
    assert "PADIEM_CLAW_P01_LIVE_CANARY_SUBJECT_ID" not in worker
    assert 'getattr(self.env, "PADIEM_CLAW_P01_LIVE_SSE_ENABLED", None) == "true"' in worker
    assert 'subject_identity_lane' in worker
