"""Shared harness of the deploy tests that need several releases in a row.

One throwaway host with release A good on all five services; a test adds releases and runs
the real deploy_from_main.sh again (recording fakes; no host, no systemd, no service).
"""
from __future__ import annotations

import importlib.util
import shutil
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
_SPEC = importlib.util.spec_from_file_location("_harness_for_rollback_source_261223", HERE / "deploy_harness.py")
HARNESS = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(HARNESS)

TIMEOUT = 120
ORDER = ["b14", "p01", "chat", "queue", "executor"]
LINKED = ["b14", "chat", "queue", "executor"]
UNITS = {
    "chat": "padiem-chat-com2.service",
    "queue": "padiem-mesh-queue.service",
    "executor": "padiem-oracle-mesh-executor.service",
}
SHARED = "packages/padiem-ai-core/padiem_ai_core/queue_rules.py"
FILES = {
    "b14": "apps/korean-ai-platform/asgi.py",
    "p01": "apps/padiem-ai-engine/asgi.py",
    "chat": "apps/padiem-chat/app/chat_marker.py",
    "queue": "apps/padiem-mesh-queue/service.py",
    "executor": "apps/korean-ai-code-agent/src/kagent/local_agent_oracle_mesh_executor.py",
}
QUEUE_UNIT_FILE = "apps/padiem-mesh-queue/deploy/padiem-mesh-queue.service"
SCRIPT_FILE = "deploy/host-com2/deploy_from_main.sh"


def _source(service: str, release: str) -> str:
    # The executor imports the Core package, as the real one does.
    head = "import padiem_ai_core\n\n" if service == "executor" else ""
    return f"{head}# {service} {release}\n"


# Chat's real installer moves the live link; the shared fake only records the call.
CHAT_INSTALL = """#!/usr/bin/env bash
set -euo pipefail
echo "install chat $*" >> "$FAKE_LOG"
root=${@: -1}
case " $* " in
  *' --switch '*|*' --apply '*) ln -sfn "$root/apps/padiem-chat/app" "$PADIEM_COM2_CHAT_APP" ;;
esac
if [[ -f "$FAKE_ROOT/hook_chat" ]]; then bash "$FAKE_ROOT/hook_chat" "$PPID" "$*"; fi
"""

SCENARIO = "rollback_source_261223"
HARNESS.CHANGES[SCENARIO] = (FILES["chat"], _source("chat", "A"))
HARNESS.EXTRA_CHANGES[SCENARIO] = [
    (path, _source(service, "A")) for service, path in FILES.items() if service != "chat"
]


@unittest.skipIf(HARNESS.BASH_BIN is None, HARNESS.BASH_BIN_SKIP_REASON)
class RollbackSourceHarness(HARNESS.DeployHarness):
    """The host has release A, good on all five services, before each case starts."""

    scenario = SCENARIO
    base_extra = {
        SHARED: "RULES = 1\n",
        "apps/padiem-mesh-queue/uses_rules.py": "from padiem_ai_core.queue_rules import RULES\n",
        QUEUE_UNIT_FILE: "[Service]\n# unit A\n",
    }

    def _write_base(self) -> None:
        super()._write_base()
        (self.ops / "deploy/host-com2/chat/install.sh").write_text(CHAT_INSTALL, encoding="utf-8")
        shutil.copy2(HERE.parent / "prune_deploy_copies.py", self.ops / "deploy/host-com2/prune_deploy_copies.py")

    def setUp(self) -> None:
        super().setUp()
        self.env["PADIEM_COM2_HEALTH_TIMEOUT"] = "1"
        self.env["PADIEM_COM2_PORT_WAIT_TIMEOUT"] = "1"
        self.sha = {"A": self.second}
        self.apply("A")
        self.assertEqual(self.running(), dict.fromkeys(LINKED, "A"), self.out)

    # --- driving ------------------------------------------------------------

    def release(self, name: str, *services: str, extra: dict | None = None) -> None:
        """One more commit on main; the operating checkout itself does not move."""
        head = self._head()
        self._git(str(self.ops), "checkout", "-q", "--detach", "origin/main")
        for service in services:
            self._write(FILES[service], _source(service, name))
        for path, text in (extra or {}).items():
            self._write(path, text)
        self.sha[name] = self._commit(name)
        self._git(str(self.ops), "push", "-q", "origin", "HEAD:main")
        self._git(str(self.ops), "checkout", "-q", "--detach", head)

    def apply(self, name: str, *failing: str, code: int | None = None) -> None:
        """One deploy run. The named services never come up on this release."""
        for path in self.fakes.iterdir():
            # Unit states and a test's own steps carry over; counters belong to one run.
            if not path.name.startswith(("state_", "hook_", "restarting_", "on_start_")):
                path.unlink()
        self.log.unlink(missing_ok=True)
        for service in failing:
            if service in ("b14", "p01"):
                self._install_fails(service)
            elif service == "chat":
                (self.fakes / "ss_hide_8798").write_text("1\n", encoding="utf-8")
            elif service == "queue":
                (self.fakes / "queue_health_output").write_text(
                    "MESH_QUEUE_HEALTH=UNREACHABLE curl=7\n", encoding="utf-8")
            else:
                (self.fakes / "journal_traceback").write_text("1\n", encoding="utf-8")
        self.second = self.sha[name]
        result = self._run_apply(timeout=TIMEOUT)
        self.out = result.stdout + result.stderr
        self.assertEqual(result.returncode, (1 if failing else 0) if code is None else code, self.out)

    def forget_records(self) -> None:
        shutil.rmtree(self.state)
        self.state.mkdir()

    def require_answer(self) -> None:
        self.env.update(FAKE_AI_CODE="qa_login_refused", FAKE_AI_MODE="required",
                        QA_DEPLOY_USERNAME="qa-fixture", QA_DEPLOY_PASSWORD="qa-fixture")

    # --- reading ------------------------------------------------------------

    def running(self) -> dict:
        """The release each service really runs, read from the code it is linked to."""
        code = {
            "b14": self.b14 / "asgi.py",
            "chat": self.tmp / "chat-app" / "chat_marker.py",
            "queue": self.queue / "service.py",
            "executor": self.tmp / "oracle-mesh/kagent-src/kagent/local_agent_oracle_mesh_executor.py",
        }
        return {service: path.read_text(encoding="utf-8").split()[-1] for service, path in code.items()}

    def summary(self) -> dict:
        line = next(row for row in self.out.splitlines() if row.startswith("COM2_DEPLOY_SUMMARY="))
        words = dict(word.split(":", 1) for word in line.split("=", 1)[1].split() if ":" in word)
        return {service: words[service] for service in ORDER}

    def base(self, service: str) -> str:
        prefix = f"COM2_DEPLOY_GOOD_RELEASE_{service.upper()}="
        found = [row for row in self.out.splitlines() if row.startswith(prefix)]
        self.assertEqual(len(found), 1, self.out)
        return found[0].split("=", 1)[1]
