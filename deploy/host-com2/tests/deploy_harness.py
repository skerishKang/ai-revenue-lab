"""Offline checks for deploy/host-com2/deploy_from_main.sh.

Every case runs the real script against a throwaway git repository whose
installers, health probes and systemctl are recording fakes. Nothing reaches
COM2, systemd, or a real service; no root is required.
"""
from __future__ import annotations

import getpass
import importlib.util
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SCRIPT = REPO / "deploy" / "host-com2" / "deploy_from_main.sh"
# CreateProcess prefers System32 (WSL) over PATH for "bash"; resolve it once
# through the shared locator: registry ignored, probe-verified, never WSL.
_TEST_BASH_SPEC = importlib.util.spec_from_file_location(
    "_padiem_test_bash_locator", REPO / "tests" / "_test_bash_locator.py")
_test_bash = importlib.util.module_from_spec(_TEST_BASH_SPEC)
_TEST_BASH_SPEC.loader.exec_module(_test_bash)
BASH_BIN, BASH_BIN_SKIP_REASON = _test_bash.locate_test_bash()

FAKE_INSTALL = """#!/usr/bin/env bash
set -euo pipefail
svc={svc}
echo "install ${{svc}} $*" >> "$FAKE_LOG"
# hook_<svc>: a test's own step inside the installer (e.g. a source that vanishes).
[[ -f "$FAKE_ROOT/hook_${{svc}}" ]] && bash "$FAKE_ROOT/hook_${{svc}}"
if [[ $svc == p01 && ! -f "$FAKE_ROOT/no_snapshot_p01" ]]; then
  snap="$P01_ROOT/rollback/p01.fake${{RANDOM}}"
  mkdir -p "$snap"
  printf '%s
' "$(basename "$snap")" > "$snap/SNAPSHOT_ID"
fi
exit "$(cat "$FAKE_ROOT/install_${{svc}}.rc" 2>/dev/null || echo 0)"
"""

FAKE_HEALTH = """#!/usr/bin/env python3
import os
import sys
root = os.environ.get("FAKE_ROOT", "")
counter = os.path.join(root, "calls_{svc}")
try:
    seen = int(open(counter).read().strip())
except (OSError, ValueError):
    seen = 0
open(counter, "w").write(str(seen + 1))
once = os.path.join(root, "fail_once_{svc}")
if os.path.exists(once):
    count = int(open(once).read().strip())
    if count <= 1:
        os.remove(once)
    else:
        open(once, "w").write(str(count - 1))
    print("HEALTH=FAIL STATUS=0")
    sys.exit(1)
until = os.path.join(root, "fail_{svc}")
if os.path.exists(until) and seen < int(open(until).read().strip()):
    print("HEALTH=FAIL STATUS=0")
    sys.exit(1)
print("HEALTH=PASS STATUS=200")
sys.exit(0)
"""

FAKE_SYSTEMCTL = """#!/usr/bin/env bash
echo "systemctl $*" >> "$FAKE_LOG"
# Shared unit state: missing file means active (the harness default), stop
# writes 0, start writes 1. The fake ss reads the same files, so a stopped
# unit's port really disappears from `ss -ltn`.
state_file() { printf '%s/%s' "$FAKE_ROOT" "state_${1}"; }
case "$1" in
  is-active)
    state=$(cat "$(state_file "$3")" 2>/dev/null || echo 1)
    [[ -f "$FAKE_ROOT/active_${3}" ]] && state=$(cat "$FAKE_ROOT/active_${3}")
    [[ $state == 1 ]]; exit $?
    ;;
  show)
    # `show -p <property> --value <unit>`: the unit name is argument 5.
    unit="${5}"
    property="${3}"
    case "$property" in
      MainPID)
        # MainPID 0 means the previous process is gone; a marker pins a wedged PID.
        if [[ -f "$FAKE_ROOT/mainpid_${unit}" ]]; then
          cat "$FAKE_ROOT/mainpid_${unit}"
        elif [[ $(cat "$(state_file "${unit}")" 2>/dev/null || echo 0) == 1 ]]; then
          echo 4242
        else
          echo 0
        fi
        ;;
      ActiveState)
        # `busy_polls_<unit>` is a oneshot that is still running: it answers
        # activating for that many reads and inactive afterwards.
        if [[ -f "$FAKE_ROOT/busy_polls_${unit}" ]]; then
          left=$(cat "$FAKE_ROOT/busy_polls_${unit}")
          if (( left > 0 )); then
            echo $((left - 1)) > "$FAKE_ROOT/busy_polls_${unit}"
            echo activating
          else
            echo inactive
          fi
          exit 0
        fi
        # `restarting_<unit>` is the Restart=always window: the last start died
        # and systemd holds the next attempt, where is-active is already false.
        if [[ -f "$FAKE_ROOT/restarting_${unit}" ]]; then
          echo activating
        elif [[ $(cat "$(state_file "${unit}")" 2>/dev/null || echo 1) == 1 ]]; then
          echo active
        else
          echo inactive
        fi
        ;;
      LoadState)
        if [[ -f "$FAKE_ROOT/not_loaded_${unit}" ]]; then echo not-found; else echo loaded; fi
        ;;
      TimeoutStartUSec)
        # The scheduler unit's own start bound, as systemd reports it. No file
        # means the fake answers nothing and the deploy keeps its fallback.
        if [[ -f "$FAKE_ROOT/timeout_start_${unit}" ]]; then
          cat "$FAKE_ROOT/timeout_start_${unit}"
        fi
        ;;
    esac
    exit 0
    ;;
  stop)
    echo 0 > "$(state_file "$2")"
    rm -f "$FAKE_ROOT/restarting_$2"
    ;;
  start)
    # `fail_start_<unit>` makes this start fail (the unit stays as it was).
    if [[ -f "$FAKE_ROOT/fail_start_$2" ]]; then exit 1; fi
    # `crashed_<unit>` models a process that dies at once: systemd reports the
    # unit inactive while it waits out RestartSec for the next attempt.
    if [[ -f "$FAKE_ROOT/crashed_$2" ]]; then
      echo 0 > "$(state_file "$2")"
      echo 1 > "$FAKE_ROOT/restarting_$2"
    else
      echo 1 > "$(state_file "$2")"
      rm -f "$FAKE_ROOT/restarting_$2"
    fi
    key="$FAKE_ROOT/starts_${2}"
    n=$(cat "$key" 2>/dev/null || echo 0)
    echo $((n + 1)) > "$key"
    # on_start_<unit>: what the started process does first (e.g. a PC beat).
    [[ -f "$FAKE_ROOT/on_start_$2" ]] && bash "$FAKE_ROOT/on_start_$2"
    # The second start of one unit in a single run is the rollback start. The
    # broken-release knobs model the failure of the NEW release only, so the
    # rollback start clears them: the old release is healthy by construction.
    if (( n + 1 >= 2 )); then
      case "$2" in
        padiem-chat-com2.service) rm -f "$FAKE_ROOT/fail_chat" "$FAKE_ROOT/ss_hide_8798" ;;
        padiem-p01.service)       rm -f "$FAKE_ROOT/fail_p01"  "$FAKE_ROOT/ss_hide_8811" ;;
        padiem-b14.service)       rm -f "$FAKE_ROOT/fail_b14"  "$FAKE_ROOT/ss_hide_8789" ;;
      esac
    fi
    ;;
esac
exit 0
"""

FAKE_JOURNALCTL = """#!/usr/bin/env bash
echo "journalctl $*" >> "$FAKE_LOG"
# journal_traceback holds how many of the next calls report a traceback: the
# deploy checks once, the rollback opens its own window.
marker="$FAKE_ROOT/journal_traceback"
if [[ -f $marker ]]; then
  left=$(cat "$marker")
  if (( left > 0 )); then
    echo "Traceback (most recent call last):"
    echo $((left - 1)) > "$marker"
  fi
fi
exit 0
"""

FAKE_SS = """#!/usr/bin/env bash
# Stand-in for `ss -ltn`: one line per listening loopback port in the REAL
# shape (state, queues, local address, peer address) — 11-02 the old fake
# printed the local address alone, which hid an end-of-line-anchor bug.
# A port shows up only while its unit is running (the shared state_ files the
# fake systemctl maintains), and additionally:
# ss_hide_<port>    the port does not listen while the marker exists (a release
#                   that never binds the watched port).
# ss_delay_<port>   the port starts listening on invocation N+1 only — a slow
#                   bind, one poll per second in production.
root=${FAKE_ROOT:-}
shown=""
for entry in 8798:padiem-chat-com2.service 8811:padiem-p01.service 8789:padiem-b14.service; do
  port=${entry%%:*}
  unit=${entry#*:}
  state=$(cat "$root/state_${unit}" 2>/dev/null || echo 1)
  [[ $state == 1 ]] || continue
  [[ -f "$root/ss_hide_$port" ]] && continue
  if [[ -f "$root/ss_delay_$port" ]]; then
    threshold=$(cat "$root/ss_delay_$port")
    counter="$root/calls_ss_delay_$port"
    n=0
    [[ -f $counter ]] && n=$(cat "$counter")
    echo $((n + 1)) > "$counter"
    (( n >= threshold )) || continue
  fi
  shown+="LISTEN 0      2048       127.0.0.1:$port      0.0.0.0:*"$'\\n'
done
printf '%s' "$shown"
"""

APPLY_WRAPPER = """set -euo pipefail
source "$1"
shift
apply=1
ops_checkout=$OPS_CHECKOUT
state_dir=$STATE_DIR
chat_db=$CHAT_DB
chat_db_user=
p01_root=$P01_ROOT
b14_app=$B14_APP
queue_root=$QUEUE_ROOT
queue_unit_dir=$QUEUE_UNIT_DIR
systemctl_bin=$SYSTEMCTL_BIN
journalctl_bin=$JOURNALCTL_BIN
executor_root=$ORACLE_MESH_ROOT
executor_src=$executor_root/kagent-src
executor_releases=$executor_root/src
executor_unit_dir=$EXECUTOR_UNIT_DIR
python_bin=$PYTHON_BIN
git_bin=git
ai_check=${FAKE_AI_MODE:-warn}
run_deploy "$1"
"""

# One service function, without the pre-deploy "enabled but stopped" start.
DEPLOY_CHAT_WRAPPER = """set -euo pipefail
source "$1"
apply=1
systemctl_bin=$SYSTEMCTL_BIN
python_bin=$PYTHON_BIN
staged=$OPS_CHECKOUT
deploy_chat
"""

# The queue's own probe is a shell script, with the same failure knobs.
QUEUE_HEALTH = """#!/usr/bin/env bash
root=${FAKE_ROOT:-}
counter="$root/calls_queue"
seen=0
[[ -f $counter ]] && seen=$(cat "$counter")
echo $((seen + 1)) > "$counter"
starts=$(cat "$root/starts_padiem-mesh-queue.service" 2>/dev/null || echo 0)
if [[ -f $root/queue_health_output ]] && (( starts == 1 )); then
  cat "$root/queue_health_output"
  exit 0
fi
if [[ -f $root/fail_once_queue ]]; then
  count=$(cat "$root/fail_once_queue")
  if (( count <= 1 )); then rm -f "$root/fail_once_queue"; else echo $((count - 1)) > "$root/fail_once_queue"; fi
  echo 'MESH_QUEUE_HEALTH=UNREACHABLE curl=7'
  exit 1
fi
if [[ -f $root/fail_queue ]] && (( seen < $(cat "$root/fail_queue") )); then
  echo 'MESH_QUEUE_HEALTH=UNREACHABLE curl=7'
  exit 1
fi
echo 'MESH_QUEUE_HEALTH=OK pending_unclaimed=0 pending_claimed=0 received=0'
"""

BASE_FILES = {
    "apps/padiem-chat/app/chat_marker.py": "CHAT = 1\n",
    "apps/padiem-chat/app/__init__.py": "",
    "apps/padiem-chat/migrations/001_auth_history.sql": "CREATE TABLE a (id INTEGER);\n",
    "apps/padiem-ai-engine/asgi.py": "# engine\n",
    "apps/padiem-ai-engine/app/__init__.py": "",
    "apps/padiem-ai-engine/clients/placeholder": "clients",
    "apps/padiem-ai-engine/ingress/placeholder": "ingress",
    "apps/padiem-ai-engine/migrations/placeholder": "migrations",
    "apps/padiem-ai-engine/worker.py": "# worker\n",
    "apps/padiem-ai-engine/worker_identity.py": "# identity\n",
    "packages/padiem-ai-core/padiem_ai_core/__init__.py": "# core\n",
    "packages/padiem-ai-core/padiem_ai_core/pc_work_metrics.py": "# metrics\n",
    # The installer stages every Core module deploy.sh lists (#6855 fix), so the
    # fixture tree must carry the whole list the real checkout carries.
    "packages/padiem-ai-core/padiem_ai_core/document_semantics.py": "# semantics\n",
    "packages/padiem-ai-core/padiem_ai_core/document_normalization.py": "# normalization\n",
    "packages/padiem-ai-core/padiem_ai_core/document_parser_boundary.py": "# boundary\n",
    "packages/padiem-ai-core/padiem_ai_core/conversation_bounds.py": "# bounds\n",
    "packages/padiem-ai-core/padiem_ai_core/evidence_blocks.py": "# evidence\n",
    "packages/padiem-ai-core/padiem_ai_core/tier_limits.py": "# tiers\n",
    "packages/padiem-ai-core/padiem_ai_core/pc_tool_limits.py": "# pc tiers\n",
    "packages/padiem-ai-core/padiem_ai_core/sensitive_redaction.py": "# redaction\n",
    "packages/padiem-ai-core/padiem_ai_core/contracts.py": "# contracts\n",
    "packages/padiem-ai-core/padiem_ai_core/web_runtime.py": "# web runtime\n",
    "packages/padiem-control-plane/padiem_control_plane/__init__.py": "# control\n",
    "packages/padiem-control-plane/padiem_control_plane/models_registry.py": "# registry\n",
    "apps/korean-ai-code-agent/src/kagent/__init__.py": "# kagent\n",
    # The executor imports the Core package, as the real one does.
    "apps/korean-ai-code-agent/src/kagent/local_agent_oracle_mesh_executor.py": (
        "import padiem_ai_core\n\n# executor\n"
    ),
    "apps/korean-ai-platform/asgi.py": "# b14\n",
    "apps/padiem-mesh-queue/service.py": "# queue\n",
    "apps/padiem-mesh-queue/deploy/health_check.sh": QUEUE_HEALTH,
    "packages/shared/placeholder.txt": "shared\n",
}

# The second commit decides which service the change belongs to.
CHANGES = {
    "chat": ("apps/padiem-chat/app/chat_marker.py", "CHAT = 2\n"),
    "council": ("apps/padiem-council-apps/static/index.html", "council update\n"),
    "p01": ("apps/padiem-ai-engine/asgi.py", "# engine 2\n"),
    "b14": ("apps/korean-ai-platform/asgi.py", "# b14 2\n"),
    "queue": ("apps/padiem-mesh-queue/service.py", "# queue 2\n"),
    "migration": (
        "apps/padiem-chat/migrations/002_new_owner.sql",
        "CREATE TABLE IF NOT EXISTS new_owner (id INTEGER);\n",
    ),
}


CHANGES.update({
    "tests_only": ("apps/padiem-chat/tests/test_added.py", "test fixture\n"),
    "code_and_test": ("apps/padiem-chat/app/chat_marker.py", "CHAT = 2\n"),
    "docs_only": ("docs/ops/deploy-note.md", "documentation\n"),
    "runtime_config": ("apps/padiem-chat/.env", "SAMPLE_SETTING=changed\n"),
    "common_unit_policy": (
        "deploy/host-com2/restart-policy/10-padiem-restart.conf",
        "[Service] changed\\n",
    ),
    "shared_runtime": (
        "packages/padiem-ai-core/padiem_ai_core/pc_work_metrics.py",
        "# shared runtime changed\\n",
    ),
    "historical_test_paths": (
        "apps/korean-ai-platform/tests/test_5784_b14_local_runtime.py",
        "test fixture\n",
    ),
    # The deploy script itself has no service mapping: the plan selects nothing
    # for it, which is exactly the case that used to strand the checkout.
    "deploy_script_only": (
        "deploy/host-com2/deploy_from_main.sh",
        "#!/usr/bin/env bash\n# script-only change\n",
    ),
    # #8010: a file-lane source change rides with a chat deploy so the FAIL
    # gate is exercised. The file lane itself is never installed by this run.
    "chat_file_lane": ("apps/padiem-chat/app/chat_marker.py", "CHAT = 2\n"),
})


EXTRA_CHANGES = {
    "tests_only": [
        ("apps/padiem-ai-engine/test_engine.py", "assert True\\n"),
        ("apps/korean-ai-platform/test_registry.py", "assert True\\n"),
        ("apps/padiem-mesh-queue/conftest.py", "# fixture\\n"),
        ("deploy/host-com2/p01/tests/test_p01_packaging.py", "# fixture\\n"),
        ("apps/padiem-chat/static/interaction.test.mjs", "test fixture\\n"),
        ("apps/padiem-chat/scripts/check_test.py", "test fixture\\n"),
        ("apps/padiem-chat/pytest.ini", "[pytest]\\n"),
        ("apps/padiem-chat/.env.example", "SAMPLE_SETTING=example\\n"),
        ("docs/operations/plan.md", "documentation\\n"),
        (".gitignore", "artifact\\n"),
        ("progress.md", "checkpoint\\n"),
    ],
    "code_and_test": [
        ("apps/padiem-chat/tests/test_chat_marker.py", "assert True\\n"),
    ],
    "docs_only": [
        ("README.md", "documentation\\n"),
    ],
    "runtime_config": [
        ("apps/padiem-ai-engine/uv.lock", "# lock\\n"),
        ("apps/korean-ai-platform/requirements.txt", "# requirements\\n"),
        ("apps/padiem-mesh-queue/deploy/padiem-mesh-queue.service", "[Service]\\n"),
        ("deploy/host-com2/chat/padiem-chat-com2.service", "[Service]\\n"),
        ("apps/padiem-chat/.env.example", "SAMPLE_SETTING=example\\n"),
    ],
    "chat_file_lane": [
        ("apps/padiem-file-lane/src/padiem_file_lane/app.py", "# file lane changed\n"),
    ],
    "historical_test_paths": [
        ("apps/korean-ai-platform/tests/test_b14_model_registry_file.py", "test fixture\\n"),
        ("apps/korean-ai-platform/tests/test_owner_startup_command.py", "test fixture\\n"),
        ("apps/korean-ai-platform/tests/test_pc_work_metrics_com2_staging.py", "test fixture\\n"),
        ("apps/padiem-mesh-queue/conftest.py", "# fixture\\n"),
        ("apps/padiem-mesh-queue/tests/test_copy_state.py", "test fixture\\n"),
        ("apps/padiem-mesh-queue/tests/test_mesh_drive_refresh_end_to_end.py", "test fixture\\n"),
        ("apps/padiem-mesh-queue/tests/test_queue_to_d1.py", "test fixture\\n"),
        ("apps/padiem-mesh-queue/tests/test_queue_watchdog.py", "test fixture\\n"),
        ("deploy/host-com2/p01/tests/test_p01_packaging.py", "test fixture\\n"),
        ("apps/padiem-chat/app/local_cpython.py", "CHAT_RUNTIME = changed\\n"),
        ("apps/padiem-chat/conftest.py", "# fixture\\n"),
        ("apps/padiem-chat/tests/test_2505_chat_claw_conversation_continuity.py", "test fixture\\n"),
        ("deploy/host-com2/tests/test_deploy_from_main.py", "test fixture\\n"),
        ("packages/padiem-ai-core/tests/test_pillow_wheel_receipts.py", "test fixture\\n"),
        ("deploy/host-com2/chat/.env.example", "EXAMPLE_SETTING=changed\\n"),
        (".gitignore", "generated\\n"),
        ("progress.md", "checkpoint\\n"),
    ],
}


@unittest.skipIf(BASH_BIN is None, BASH_BIN_SKIP_REASON)
class DeployHarness(unittest.TestCase):
    """A throwaway origin + production checkout; no test methods of its own."""

    scenario = "chat"
    base_extra: dict[str, str] = {}

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="com2-deploy-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.origin = self.tmp / "origin.git"
        self._git(str(self.tmp), "init", "--bare", "-q", str(self.origin))
        self.ops = self.tmp / "ops"
        self.ops.mkdir()
        self._git(str(self.ops), "init", "-q")
        self._git(str(self.ops), "config", "user.email", "test@example.invalid")
        self._git(str(self.ops), "config", "user.name", "test")
        self._write_base()
        self.first = self._commit("base")
        self._git(str(self.ops), "remote", "add", "origin", str(self.origin))
        self._git(str(self.ops), "push", "-q", "-u", "origin", "HEAD:main")
        for relative, text in [CHANGES[self.scenario], *EXTRA_CHANGES.get(self.scenario, [])]:
            self._write(relative, text)
        self.second = self._commit("change")
        self._git(str(self.ops), "push", "-q", "origin", "HEAD:main")
        # The host is still on the previous release; origin/main is ahead.
        self._git(str(self.ops), "checkout", "-q", "--detach", self.first)

        self.state = self.tmp / "state"
        self.previous = self.tmp / "releases" / "previous"
        self.fakes = self.tmp / "fakes"
        self.fakes.mkdir()
        # The fake reads a missing unit state as active. The COM2 scheduled
        # automation timer is off on the host, so the two cron units start
        # inactive here; a test that wants them on writes its own state.
        (self.fakes / "state_padiem-chat-cron-com2.timer").write_text("0\n", encoding="utf-8")
        (self.fakes / "state_padiem-chat-cron-com2.service").write_text("0\n", encoding="utf-8")
        self.log = self.tmp / "calls.log"
        self.p01 = self.tmp / "p01"
        (self.p01 / "rollback").mkdir(parents=True)
        release = self.p01 / "releases" / "initial"
        shutil.copytree(self.ops / "apps/padiem-ai-engine", release)
        for source, name in (
            ("packages/padiem-ai-core/padiem_ai_core", "padiem_ai_core"),
            ("packages/padiem-control-plane/padiem_control_plane", "padiem_control_plane"),
            ("apps/korean-ai-code-agent/src/kagent", "kagent"),
        ):
            shutil.copytree(self.ops / source, release / name)
        (self.p01 / "app").symlink_to(release, target_is_directory=True)
        # No B14 tree by default: the running-code comparison must report
        # NOT_INSTALLED, not a mismatch, for every scenario that never installs it.
        self.b14 = self.tmp / "b14-app"
        self.queue = self.tmp / "mesh-queue"
        self.queue.mkdir()
        self.units = self.tmp / "units"
        self.units.mkdir()
        self.executor_units = self.tmp / "executor-units"
        self.executor_units.mkdir()
        self.db = self.tmp / "chat.sqlite3"
        self._ledger(
            ["001_auth_history.sql"]
            + (["002_new_owner.sql"] if self.scenario != "migration" else [])
        )
        self.systemctl = self.tmp / "fake-systemctl"
        self.systemctl.write_text(FAKE_SYSTEMCTL, encoding="utf-8")
        self.systemctl.chmod(0o755)
        self.journalctl = self.tmp / "fake-journalctl"
        self.journalctl.write_text(FAKE_JOURNALCTL, encoding="utf-8")
        self.journalctl.chmod(0o755)
        self.fake_ss = self.tmp / "fake-ss"
        self.fake_ss.write_text(FAKE_SS, encoding="utf-8")
        self.fake_ss.chmod(0o755)
        self.env = {
            **os.environ,
            "FAKE_LOG": str(self.log),
            "FAKE_ROOT": str(self.fakes),
            "P01_ROOT": str(self.p01),
            "PADIEM_COM2_STAGING_CHECKOUT": str(self.tmp / "staging-elsewhere"),
            "PADIEM_COM2_PYTHON": Path(sys.executable).as_posix(),
            "PADIEM_COM2_PREVIOUS_DIR": self.previous.as_posix(),
            "PADIEM_COM2_P01_APP": self.p01.as_posix(),
            "PADIEM_COM2_CHAT_APP": (self.tmp / "chat-app").as_posix(),
            "PADIEM_COM2_SS": self.fake_ss.as_posix(),
            # Bounded so a retry test finishes in seconds, not in the 30s default.
            "PADIEM_COM2_HEALTH_TIMEOUT": "4",
            "PADIEM_COM2_HEALTH_INTERVAL": "1",
            "PADIEM_COM2_UNIT_WAIT_TIMEOUT": "2",
            "PADIEM_COM2_PORT_WAIT_TIMEOUT": "2",
            "PADIEM_COM2_STOP_WAIT_TIMEOUT": "2",
            "PADIEM_COM2_WAIT_POLL_INTERVAL": "0",
            "PADIEM_COM2_QUEUE_PRESENCE_WAIT": "3",
            "PADIEM_COM2_QUEUE_PRESENCE_POLL": "1",
            "PADIEM_COM2_DEPLOY_LOCK": str(self.state / "deploy.lock"),  # #9894 fixture lock
            "PADIEM_COM2_DEPLOY_LOCK_WAIT": "0",
            # The script's release switches and drift proofs read through real
            # symlinks (`ln -s`, `readlink -f`); MSYS's default ln -s copies
            # instead, which turns the staged release into a plain directory.
            # On Windows these tests demand the native behavior — their own
            # fixtures already need the symlink privilege (#7630 dev-box run).
            **({"MSYS": "winsymlinks:nativestrict"} if os.name == "nt" else {}),
        }

    # --- harness -----------------------------------------------------------

    def _git(self, cwd: str, *args: str) -> str:
        result = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=True
        )
        return result.stdout.strip()

    def _write(self, relative: str, text: str) -> None:
        path = self.ops / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _write_base(self) -> None:
        for relative, text in BASE_FILES.items():
            self._write(relative, text)
        # A scenario may need a base file of its own (an import chain the
        # queue really has) without changing what every scenario starts from.
        for relative, text in type(self).base_extra.items():
            self._write(relative, text)
        target = self.ops / "deploy/host-com2"
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SCRIPT, target / "deploy_from_main.sh")
        self._write(".github/scripts/post_deploy_ai_answer_check.py", """
import os
import sys
code = os.getenv("FAKE_AI_CODE", "none")
if code.startswith("DEGRADED:"):
    print("ai:DEGRADED error_code=" + code.split(":", 1)[1])
    sys.exit(0)
print("ai:PASS" if code == "none" else "ai:FAIL error_code=" + code)
sys.exit(0 if code == "none" else 1)
""")
        for service in ("chat", "p01", "b14"):
            install = self.ops / f"deploy/host-com2/{service}/install.sh"
            install.parent.mkdir(parents=True, exist_ok=True)
            install.write_text(FAKE_INSTALL.format(svc=service), encoding="utf-8")
            health = self.ops / f"deploy/host-com2/{service}/health.py"
            health.write_text(FAKE_HEALTH.format(svc=service), encoding="utf-8")
        # #6898's backup kit is run by the queue leg, so it gets the same fake.
        backup_install = self.ops / "deploy/host-com2/mesh-queue-backup/install.sh"
        backup_install.parent.mkdir(parents=True, exist_ok=True)
        backup_install.write_text(
            FAKE_INSTALL.format(svc="mesh-queue-backup"), encoding="utf-8"
        )

    def _commit(self, message: str) -> str:
        self._git(str(self.ops), "add", "-A")
        self._git(str(self.ops), "commit", "-q", "-m", message)
        return self._git(str(self.ops), "rev-parse", "HEAD")

    def _ledger(self, applied: list[str]) -> None:
        con = sqlite3.connect(self.db)
        try:
            con.execute(
                "CREATE TABLE IF NOT EXISTS padiem_local_migration_ledger "
                "(name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            for name in applied:
                con.execute(
                    "INSERT OR REPLACE INTO padiem_local_migration_ledger VALUES (?, ?)",
                    (name, "2026-10-31T00:00:00+00:00"),
                )
            # Production's Chat database carries an EMPTY table of the name the
            # queue's presence beat uses; the beat itself lives in the queue
            # database (12-22: reading this one always ended "unverifiable").
            con.execute(
                "CREATE TABLE IF NOT EXISTS mesh_device_presence ("
                "device_id TEXT PRIMARY KEY, connected INTEGER NOT NULL, "
                "received_at TEXT NOT NULL, credential_generation INTEGER NOT NULL, "
                "source TEXT NOT NULL DEFAULT 'broker')"
            )
            con.commit()
        finally:
            con.close()

    def _quiet_queue_env(self) -> str:
        """queue.env text naming a readable queue database no PC has beaten into."""
        path = self.tmp / "keep.sqlite3"
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE IF NOT EXISTS mesh_device_presence (received_at TEXT)")
        con.close()
        return f"MESH_QUEUE_DB_PATH={path}\n"

    def _head(self) -> str:
        return self._git(str(self.ops), "rev-parse", "HEAD")

    def _run_main(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [BASH_BIN, (self.ops / "deploy/host-com2/deploy_from_main.sh").as_posix(), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=self.env, check=False,
        )

    def _run_apply(self, *, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        env = {
            **self.env,
            "OPS_CHECKOUT": self.ops.as_posix(),
            "STATE_DIR": self.state.as_posix(),
            "CHAT_DB": self.db.as_posix(),
            "P01_ROOT": self.p01.as_posix(),
            "B14_APP": self.b14.as_posix(),
            "SYSTEMCTL_BIN": self.systemctl.as_posix(),
            "JOURNALCTL_BIN": self.journalctl.as_posix(),
            "ORACLE_MESH_ROOT": (self.tmp / "oracle-mesh").as_posix(),
            "PYTHON_BIN": Path(sys.executable).as_posix(),
            "QUEUE_ROOT": self.queue.as_posix(),
            "QUEUE_UNIT_DIR": self.units.as_posix(),
            "EXECUTOR_UNIT_DIR": self.executor_units.as_posix(),
        }
        return subprocess.run(
            [BASH_BIN, "-c", APPLY_WRAPPER, "bash",
             (self.ops / "deploy/host-com2/deploy_from_main.sh").as_posix(), self.second],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, check=False,
            timeout=timeout,
        )

    def _calls(self) -> list[str]:
        if not self.log.exists():
            return []
        return [line for line in self.log.read_text(encoding="utf-8").splitlines() if line]

    def _fail_health_once(self, service: str) -> None:
        (self.fakes / f"fail_once_{service}").write_text("1\n", encoding="utf-8")

    def _fail_service(self, service: str, times: int) -> None:
        # Fail the first `times` probes: long enough to outlast the retry window.
        (self.fakes / f"fail_{service}").write_text(f"{times}\n", encoding="utf-8")

    def _install_fails(self, service: str) -> None:
        # A failing installer is a verdict at once: no probe has to time out.
        (self.fakes / f"install_{service}.rc").write_text("1\n", encoding="utf-8")

    def _stage(self, sha: str | None = None) -> Path:
        return self.previous.parent / "src" / (sha or self.second)

    def _started(self, unit: str) -> int:
        return sum(1 for line in self._calls() if line == f"systemctl start {unit}")

    def _stage_dir(self) -> Path:
        stage = self.tmp / "src"
        self.env["PADIEM_COM2_SOURCE_DIR"] = stage.as_posix()
        return stage

    def _cached_stage(self, sha: str, stage: Path) -> Path:
        """A mirror that looks finished, so the run trusts it and only checks it."""
        target = stage / sha
        (target / "deploy/host-com2").mkdir(parents=True, exist_ok=True)
        (target / ".padiem-stage-complete").write_text(sha + "\n", encoding="utf-8")
        return target
