"""#3930 B62 origin 504 GET-only fallback negative controls."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / ".github/scripts/b62_public_origin_504_guard.py"
WORKFLOW = ROOT / ".github/workflows/b62-production-code-deploy-gate.yml"
spec = importlib.util.spec_from_file_location("origin_504", HELPER)
assert spec and spec.loader
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

# The public /health contract since #8909: the bounded two-field liveness
# body. The readiness detail (``runtime`` and the rest) is the machine's own
# view and must never reappear on a public plane.
HEALTH = json.dumps({"status": "ok", "app": "padiem-chat"})
#: The retired pre-#8909 envelope. It carries internal configuration detail,
#: so serving it on a public plane is a leak — the contrast group below pins
#: that the gate refuses it by name instead of accepting it.
RETIRED_HEALTH = json.dumps({"status": "ok", "app": "padiem-chat", "runtime": "b14"})
#: The running release follow-up: the same envelope plus one ``sha`` field.
RELEASE_HEALTH = json.dumps({"status": "ok", "app": "padiem-chat",
                             "sha": "0123456789abcdef0123456789abcdef01234567"})
UNKNOWN_HEALTH = json.dumps({"status": "ok", "app": "padiem-chat", "sha": "unknown"})
METADATA = json.dumps({"success": True, "result": {"enabled": True}})
DISABLED = json.dumps({"success": True, "result": {"enabled": False}})


def refuse(args, expected):
    try:
        gate.prove(*args)
    except gate.OriginProofError as exc:
        assert str(exc) == expected
    else:
        raise AssertionError("invalid public-origin proof unexpectedly accepted")


def test_the_running_release_field_is_accepted_on_both_planes():
    for body in (RELEASE_HEALTH, UNKNOWN_HEALTH):
        assert gate.prove("200", METADATA, "200", body, "200", body) == "CONTROL_AND_DATA_PLANE"
    # One plane on the old build, the other on the new one during a rollout.
    assert gate.prove("504", "gateway timeout", "200", HEALTH, "200", RELEASE_HEALTH) == "DATAPLANE_504_FALLBACK"


def test_a_malformed_release_field_or_extra_detail_is_refused():
    for extra in (
        {"sha": "/opt/padiem/com2-deploy/src"},
        {"sha": "0123456789abcdef"},
        {"sha": "0123456789ABCDEF0123456789ABCDEF01234567"},
        {"sha": None},
        {"sha": "unknown", "runtime": "b14"},
        {"sha": "unknown", "env": "production"},
    ):
        body = json.dumps({"status": "ok", "app": "padiem-chat", **extra})
        refuse(("200", METADATA, "200", HEALTH, "200", body), "HEALTH_CUSTOM_DOMAIN_ENVELOPE_MISMATCH")


def test_successful_cloudflare_metadata_still_required():
    assert gate.prove("200", METADATA, "200", HEALTH, "200", HEALTH) == "CONTROL_AND_DATA_PLANE"


def test_only_504_may_use_two_independent_live_origins():
    assert gate.prove("504", "gateway timeout", "200", HEALTH, "200", HEALTH) == "DATAPLANE_504_FALLBACK"


def test_other_http_errors_are_never_accepted():
    for code in ("401", "403", "404", "429", "500", "502", "503", "599"):
        refuse((code, "{}", "200", HEALTH, "200", HEALTH), f"METADATA_HTTP_{code}")


def test_a_control_plane_that_never_answered_is_named_apart_from_an_http_error():
    for code in ("000", ""):
        refuse((code, "", "200", HEALTH, "200", HEALTH), "METADATA_NO_RESPONSE")


def test_disabled_malformed_and_failed_metadata_never_accepted():
    # #7407 reviewed the workers.dev direct address off, so a disabled
    # subdomain is the expected state — but then the address must not answer.
    refuse(("200", DISABLED, "200", HEALTH, "200", HEALTH),
           "SUBDOMAIN_DISABLED_BUT_RESPONDING")
    refuse(("200", '{"success":false,"result":{"enabled":true}}', "200", HEALTH, "200", HEALTH),
           "METADATA_SUCCESS_NOT_TRUE")
    refuse(("200", "not json", "200", HEALTH, "200", HEALTH), "METADATA_NOT_JSON")
    refuse(("200", '{"success":true,"result":"charliekant"}', "200", HEALTH, "200", HEALTH),
           "SUBDOMAIN_RESULT_NOT_OBJECT")


def test_the_reviewed_disabled_subdomain_accepts_only_the_absent_address():
    """#7407: disabled subdomain + absent workers.dev address = the expected
    state; the production origin still proves itself with the exact envelope."""
    assert gate.prove("200", DISABLED, "404", "no route", "200", HEALTH) == "CONTROL_AND_DATA_PLANE"
    # A lost connection is never the disabled signature; it stays a refusal.
    refuse(("200", DISABLED, "000", "", "200", HEALTH), "HEALTH_WORKERS_DEV_NO_RESPONSE")
    # An enabled subdomain still demands a healthy workers.dev plane.
    refuse(("200", METADATA, "404", "no route", "200", HEALTH),
           "HEALTH_WORKERS_DEV_HTTP_404")


def test_an_absent_enabled_flag_is_an_anomaly_and_never_a_pass():
    """The live per-Worker /subdomain response carries `enabled`, so a response
    without it is not a success to be excused."""

    refuse(("200", '{"success":true,"result":{"previews_enabled":true}}',
            "200", HEALTH, "200", HEALTH), "SUBDOMAIN_FLAG_ABSENT")


def test_both_health_responses_must_match_the_exact_public_envelope():
    mismatched = [
        ("200", "{}"), ("200", "invalid json"),
        ("200", json.dumps({"status":"ok","app":"fake"})),
        ("200", json.dumps({"status":"fail","app":"padiem-chat"})),
        ("200", json.dumps({"status":"ok"})),
        # A leaked detail field is a contract break, not a pass: the retired
        # pre-#8909 body and a stray readiness boolean are both refused.
        ("200", RETIRED_HEALTH),
        ("200", json.dumps({"status":"ok","app":"padiem-chat","runtime":"mock"})),
        ("200", json.dumps({"status":"ok","app":"padiem-chat","live_enabled":True})),
    ]
    for offset, plane in ((2, "WORKERS_DEV"), (4, "CUSTOM_DOMAIN")):
        for status, content in mismatched:
            args = ["504", "timeout", "200", HEALTH, "200", HEALTH]
            args[offset:offset + 2] = [status, content]
            refuse(tuple(args), f"HEALTH_{plane}_ENVELOPE_MISMATCH")
        for status, content in (("503", HEALTH), ("429", HEALTH), ("500", HEALTH)):
            args = ["504", "timeout", "200", HEALTH, "200", HEALTH]
            args[offset:offset + 2] = [status, content]
            refuse(tuple(args), f"HEALTH_{plane}_HTTP_{status}")
        for status in ("000", ""):
            args = ["504", "timeout", "200", HEALTH, "200", HEALTH]
            args[offset:offset + 2] = [status, ""]
            refuse(tuple(args), f"HEALTH_{plane}_NO_RESPONSE")


def test_the_current_two_field_envelope_is_accepted_on_every_plane():
    """#8909 contract: the bounded public body passes on both data planes."""
    assert gate.prove("200", METADATA, "200", HEALTH, "200", HEALTH) == "CONTROL_AND_DATA_PLANE"
    assert gate.prove("504", "gateway timeout", "200", HEALTH, "200", HEALTH) == "DATAPLANE_504_FALLBACK"
    assert gate.prove("200", DISABLED, "404", "no route", "200", HEALTH) == "CONTROL_AND_DATA_PLANE"


def test_workers_dev_failure_is_not_masked_by_a_healthy_custom_domain():
    refuse(("200", METADATA, "503", HEALTH, "200", HEALTH),
           "HEALTH_WORKERS_DEV_HTTP_503")
    refuse(("200", METADATA, "200", HEALTH, "503", HEALTH),
           "HEALTH_CUSTOM_DOMAIN_HTTP_503")


def test_the_504_fallback_still_requires_both_live_origins():
    assert gate.prove("504", "gateway timeout", "200", HEALTH, "200", HEALTH) == "DATAPLANE_504_FALLBACK"
    refuse(("504", "gateway timeout", "503", HEALTH, "200", HEALTH),
           "HEALTH_WORKERS_DEV_HTTP_503")
    # With the subdomain state unknowable, the disabled 404 stays acceptable —
    # the production origin carries the proof on its own.
    assert gate.prove("504", "gateway timeout", "404", "no route", "200", HEALTH) == "DATAPLANE_504_FALLBACK"


def test_every_refusal_prints_one_cause_line_and_no_response_content() -> None:
    """The whole point of the cause code is a stopped release that says why.

    CI runs this file directly (`python .github/tests/...`), so it uses
    tempfile rather than a pytest fixture.
    """

    import re
    import subprocess
    import sys
    import tempfile

    with tempfile.TemporaryDirectory() as workdir:
        root = Path(workdir)

        def run(metadata_body: str, workers_body: str = HEALTH, custom_body: str = HEALTH,
                metadata_status: str = "200", workers_status: str = "200") -> tuple[int, str]:
            paths = {}
            for name, content in (("m", metadata_body), ("w", workers_body), ("c", custom_body)):
                paths[name] = root / f"{name}.json"
                paths[name].write_text(content, encoding="utf-8")
            done = subprocess.run([
                sys.executable, str(HELPER),
                "--metadata-status", metadata_status, "--metadata-body", str(paths["m"]),
                "--workers-status", workers_status, "--workers-body", str(paths["w"]),
                "--custom-status", "200", "--custom-body", str(paths["c"]),
            ], capture_output=True, text=True, encoding="utf-8", check=False)
            return done.returncode, done.stdout

        rc, out = run(METADATA)
        assert rc == 0 and "B62_PUBLIC_ORIGIN_PROOF=PASS" in out

        rc, out = run(DISABLED, workers_status="404", workers_body="no route")
        assert rc == 0 and "B62_PUBLIC_ORIGIN_PROOF=PASS" in out

        rc, out = run(DISABLED)
        assert rc == 1 and "B62_PUBLIC_ORIGIN_PROOF=BLOCKED" in out
        assert "B62_PUBLIC_ORIGIN_PROOF_CAUSE=SUBDOMAIN_DISABLED_BUT_RESPONDING" in out

        rc, out = run(json.dumps({"success": True, "result": {"previews_enabled": True}}))
        assert rc == 1 and "B62_PUBLIC_ORIGIN_PROOF_CAUSE=SUBDOMAIN_FLAG_ABSENT" in out

        rc, out = run("not json at all")
        assert rc == 1 and "B62_PUBLIC_ORIGIN_PROOF_CAUSE=METADATA_NOT_JSON" in out

        rc, out = run("{}", metadata_status="403")
        assert rc == 1 and "B62_PUBLIC_ORIGIN_PROOF_CAUSE=METADATA_HTTP_403" in out

        rc, out = run(METADATA, workers_body="{}")
        assert rc == 1 and "B62_PUBLIC_ORIGIN_PROOF_CAUSE=HEALTH_WORKERS_DEV_ENVELOPE_MISMATCH" in out

        # A cause line is a condition code: upper-case identifier characters only,
        # so it can never echo a URL, a body or a credential.
        causes = []
        for body in (DISABLED, json.dumps({"success": True, "result": {}}), "not json at all"):
            rc, out = run(body)
            causes.append([ln for ln in out.splitlines() if "CAUSE=" in ln][0])
        rc, out = run(METADATA, workers_body="{}")
        causes.append([ln for ln in out.splitlines() if "CAUSE=" in ln][0])
        for line in causes:
            value = line.split("=", 1)[1]
            assert re.fullmatch(r"[A-Z0-9_]+", value), value
            assert "chat.padiem.net" not in value and "http" not in value.lower()

        # An unreadable input file names the plane it could not read.
        missing = root / "absent.json"
        done = subprocess.run([
            sys.executable, str(HELPER),
            "--metadata-status", "200", "--metadata-body", str(root / "m.json"),
            "--workers-status", "200", "--workers-body", str(missing),
            "--custom-status", "200", "--custom-body", str(root / "c.json"),
        ], capture_output=True, text=True, encoding="utf-8", check=False)
        assert done.returncode == 1
        assert "B62_PUBLIC_ORIGIN_PROOF_CAUSE=GUARD_INPUT_UNREADABLE_WORKERS_DEV" in done.stdout


def test_workflow_preserves_source_contract_and_rollback():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert text.count("python .github/scripts/b62_public_origin_504_guard.py") == 2
    assert text.count("https://${B62_WORKER}.charliekant.workers.dev/health") == 2
    assert "B62_PUBLIC_ORIGIN=CHAT_PADIEM_NET" in text
    assert "B62_PUBLIC_ORIGIN_STILL_ENABLED=PASS" in text
    assert "BINDINGS_MATCH_REPOSITORY_PLAN=PASS" in text
    assert "Auto-rollback to recorded version on any failed step" in text


if __name__ == "__main__":
    for name, fn in list(globals().copy().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(name + "=PASS")
