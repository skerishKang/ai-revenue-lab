"""Settings restores update the real project and conversion views without a second write."""
from pathlib import Path

import pytest

from _project_module_test_support import _DOM_SETUP, _node

STATIC = Path(__file__).resolve().parents[1] / "static"
SCRIPT = Path(__file__).with_name("settings_restore_order.js")


@pytest.mark.parametrize("case", [
    "jobs", "items", "jobs-error", "items-error", "switch", "switch-error",
    "projects", "files", "dialog", "logout", "owner", "projects-logout", "projects-owner",
    "projects-denied", "files-denied", "dialog-denied",
    "projects-overlap",
    "dialog-count-denied", "dialog-count-503", "dialog-count-success",
    "files-dialog-denied", "files-dialog-503", "files-dialog-success",
])
def test_settings_restore_view(case):
    result = _node(
        _DOM_SETUP + SCRIPT.read_text(encoding="utf-8"),
        STATIC / "chat-project-module.js", Path(__file__).with_name("_r5_strict_deps.js"),
        STATIC, Path(case),
    )
    # 기대값: 복원 요청을 반복하지 않고, 마지막 유효한 목록과 선택·개수를 표시한다.
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == case + " passed"
