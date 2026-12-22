"""#261222 — the queue service imports with only the queue folder and app link.

The production queue runs with ``PYTHONPATH`` set to the queue root only; the
Chat app is a symlink there and kagent, the Engine client and the other Worker
packages are not installed. CI already had those packages on the path, so
#10235 broke the queue startup unnoticed. This test runs the import in a
separate interpreter with that production shape and blocks every package the
queue does not ship, so the same break fails here.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

_SCRIPT = r"""
import importlib.abc
import sys

BLOCKED = (
    "kagent", "padiem_ai_engine_client", "padiem_auth_verify",
    "PIL", "js", "pyodide", "workers",
)

class _BlockQueueAbsentPackages(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in BLOCKED:
            raise ModuleNotFoundError(
                "queue does not ship " + fullname, name=fullname,
            )
        return None

sys.meta_path.insert(0, _BlockQueueAbsentPackages())

try:
    import kagent  # noqa: F401
except ModuleNotFoundError:
    pass
else:
    raise SystemExit("blocker did not block kagent")

import service

assert not any(
    name == "kagent" or name.startswith("kagent.")
    for name in sys.modules
), "kagent was imported by the queue graph"

# Startup and poll-time lazy imports the queue reaches only after import service.
for module_name in (
    "app.oracle_mesh_poll",
    "app.pc_helper_update_policy",
    "app.mcp_gateway_shell",
):
    __import__(module_name)

print("QUEUE_IMPORT_OK")
"""


def _make_directory_link(target: Path, link: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except OSError:
        if os.name != "nt":
            raise
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise AssertionError(
            "could not create the app directory link: " + result.stderr.strip(),
        )


def _queue_root() -> Path:
    return Path(__file__).resolve().parents[3]


def test_queue_service_imports_with_only_queue_folder_and_app_link(tmp_path):
    repo_root = _queue_root()
    queue_copy = tmp_path / "mesh-queue"
    shutil.copytree(
        repo_root / "apps" / "padiem-mesh-queue",
        queue_copy,
        ignore=shutil.ignore_patterns("__pycache__", "tests", "*.pyc", ".venv"),
    )
    _make_directory_link(
        repo_root / "apps" / "padiem-chat" / "app",
        queue_copy / "app",
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(queue_copy)
    completed = subprocess.run(
        [sys.executable, "-c", _SCRIPT],
        cwd=queue_copy,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, (
        "queue service import failed without queue-absent packages:\n"
        + completed.stdout + "\n" + completed.stderr
    )
    assert "QUEUE_IMPORT_OK" in completed.stdout
