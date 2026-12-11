"""#9565 PR1 — the shared auth/status read contract, run by the node harness.

The behaviour lives in tests/auth_session_cache_harness.js (the repo's harness
convention, see pc_pairing_card_harness.js): one network read for overlapping
boot reads, a 2s shared window, and a session write (logout/login) or a 401
never serving a stale cached answer. This file only runs the harness and reads
its PASS/FAIL marker — no raw-text assertions against the static file.
"""
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
HARNESS = HERE / "auth_session_cache_harness.js"
STATIC = HERE.parent / "static"


def run_harness(static_dir: Path = STATIC, scenario: str = "all") -> str:
    result = subprocess.run(
        ["node", str(HARNESS), str(static_dir), scenario],
        capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    marker = [line for line in result.stdout.splitlines() if line.startswith("AUTH_STATUS_READ_CACHE=")]
    assert marker, result.stdout
    return marker[-1]


@pytest.mark.parametrize("scenario", [
    "dedupe", "ttl_expiry", "logout", "login", "unauthorized",
    # #9565 3단계: 첫 인증 확인을 head에서 미리 보내고 공용 읽기가 한 번 이어받는다.
    "early_takeover", "early_shape", "early_shared", "early_slow", "early_failure",
    "early_unclaimed_failure", "early_not_ok", "early_script_after_reader", "early_absent",
    # #9565 3단계: 부팅 비행이 선행 실패와 재시도를 한 번만 타고 두 호출자가 나눠 쓴다.
    "boot_shared_retry", "boot_shared_failure",
])
def test_auth_status_shared_read_scenario(scenario: str):
    assert run_harness(scenario=scenario) == "AUTH_STATUS_READ_CACHE=PASS"
