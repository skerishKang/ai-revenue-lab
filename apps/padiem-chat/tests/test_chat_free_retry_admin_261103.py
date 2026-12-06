"""#6709 Free transient-5xx retry and COM2 central-admin host wiring."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = (ROOT / "app" / "orchestration_bridge.py").read_text(encoding="utf-8")
LOCAL = (ROOT / "app" / "local_cpython.py").read_text(encoding="utf-8")


def test_the_free_platform_lane_allows_one_same_route_retry():
    # A transient provider 5xx must retry the declared model once before the
    # B14 fallback chain can spend the turn on a slower fallback model.
    assert (
        '"model_policy": {"model": model_id, "max_retries": 0 if byok_selection is not None else 1},'
        in BRIDGE
    )
    # BYOK spends the caller's own key and keeps its no-retry contract.
    assert 'request["max_retries"] = 0' in BRIDGE


def test_the_local_host_reads_the_central_admin_email_setting():
    # #4428 follow-up: the host applies the same single operator bootstrap as
    # the Worker entrypoint, so B66 is no longer silently unconfigured there.
    assert (
        'b66_admin_google_email, central_model_admin_google_email = resolve_super_admin_bootstrap(\n'
        '        shared=os.getenv("PADIEM_SUPER_ADMIN_GOOGLE_EMAIL"),\n'
        '        legacy_b66=os.getenv("B66_ADMIN_GOOGLE_EMAIL"),\n'
        '        legacy_central=os.getenv("PADIEM_CENTRAL_MODEL_ADMIN_GOOGLE_EMAIL"),\n'
        '    )'
    ) in LOCAL
    assert 'b66_admin_google_email=b66_admin_google_email,' in LOCAL
    assert 'central_model_admin_google_email=central_model_admin_google_email,' in LOCAL
