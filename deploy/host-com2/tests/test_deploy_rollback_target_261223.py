"""Two failed deploys in a row still roll back to the release that worked (offline).

Every case runs the real deploy_from_main.sh against the throwaway repository of the
deploy harness. The checkout moves to the new commit before any service is touched and
stays there, so after a failed run it names the release that failed. The rollback of the
next failing run used that name and put the broken release live.
"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from deploy_harness import BASH_BIN, BASH_BIN_SKIP_REASON, CHANGES, DeployHarness  # noqa: E402

CHAT_MARK = "apps/padiem-chat/app/chat_marker.py"
B14_MARK = "apps/korean-ai-platform/asgi.py"
CHAT_INSTALL = """#!/usr/bin/env bash
# Only the link swap of the real installer: --prepare touches no live link.
set -euo pipefail
root=""; swap=0
while (($#)); do
  case $1 in
    --source-root) root=$2; shift 2 ;;
    --switch|--apply) swap=1; shift ;;
    *) shift ;;
  esac
done
((swap)) && ln -sfn "$root/apps/padiem-chat/app" "$PADIEM_COM2_CHAT_APP"
exit 0
"""
#: Healthy exactly when the live release is not marked broken.
HEALTH = """import os, sys
text = open(os.path.join(os.environ["{link}"], "{name}"), encoding="utf-8").read()
print("HEALTH=FAIL" if "BROKEN" in text else "HEALTH=PASS")
sys.exit(1 if "BROKEN" in text else 0)
"""


class _BrokenReleases(DeployHarness):
    mark = ""

    def setUp(self) -> None:
        CHANGES[self.scenario] = (self.mark, "MARK = 'BROKEN B'\n")
        self.addCleanup(CHANGES.pop, self.scenario, None)
        super().setUp()
        self._ledger(["001_auth_history.sql", "002_new_owner.sql"])
        # The host runs the first release, from its own mirror.
        good = self._stage(self.first)
        good.mkdir(parents=True)
        archive = subprocess.run(
            ["git", "-C", str(self.ops), "archive", self.first], check=True, capture_output=True)
        subprocess.run(["tar", "-x", "-C", str(good)], input=archive.stdout, check=True)
        self.good = good

    def _next_broken_release(self) -> None:
        keep = self._head()
        self._git(str(self.ops), "checkout", "-q", "--detach", "origin/main")
        self._write(self.mark, "MARK = 'BROKEN C'\n")
        self.second = self._commit("another broken release")
        self._git(str(self.ops), "push", "-q", "origin", "HEAD:main")
        self._git(str(self.ops), "fetch", "-q", "origin")
        self._git(str(self.ops), "checkout", "-q", "--detach", keep)

    def _fails_back_to(self, link: Path, tree: Path, service: str) -> None:
        result = self._run_apply()
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertEqual(link.resolve(), tree.resolve(), output)
        self.assertRegex(result.stdout, r"COM2_DEPLOY_SUMMARY=.*\b%s:ROLLBACK\b" % service)


@unittest.skipIf(BASH_BIN is None, BASH_BIN_SKIP_REASON)
class ChatRollbackTarget(_BrokenReleases):
    scenario = "chat_broken_releases"
    mark = CHAT_MARK

    def _write_base(self) -> None:
        super()._write_base()
        self._write(self.mark, "MARK = 'good A'\n")
        self._write("deploy/host-com2/chat/install.sh", CHAT_INSTALL)
        self._write("deploy/host-com2/chat/health.py",
                    HEALTH.format(link="PADIEM_COM2_CHAT_APP", name="chat_marker.py"))

    def setUp(self) -> None:
        super().setUp()
        self.link = self.tmp / "chat-app"
        self.tree = self.good / "apps/padiem-chat/app"
        os.symlink(self.tree, self.link)

    def test_running_the_same_failing_command_again_keeps_the_good_release(self) -> None:
        self._fails_back_to(self.link, self.tree, "chat")
        self._fails_back_to(self.link, self.tree, "chat")

    def test_a_second_broken_release_keeps_the_good_release(self) -> None:
        self._fails_back_to(self.link, self.tree, "chat")
        self._next_broken_release()
        self._fails_back_to(self.link, self.tree, "chat")


@unittest.skipIf(BASH_BIN is None, BASH_BIN_SKIP_REASON)
class B14RollbackTarget(_BrokenReleases):
    scenario = "b14_broken_releases"
    mark = B14_MARK

    def _write_base(self) -> None:
        super()._write_base()
        self._write(self.mark, "MARK = 'good A'\n")
        self._write("deploy/host-com2/b14/health.py", HEALTH.format(link="LAB_B14_APP", name="asgi.py"))

    def setUp(self) -> None:
        super().setUp()
        self.env["LAB_B14_APP"] = str(self.b14)
        self.tree = self.good / "apps/korean-ai-platform"
        os.symlink(self.tree, self.b14)

    def test_a_second_broken_release_keeps_the_good_release(self) -> None:
        self._fails_back_to(self.b14, self.tree, "b14")
        self._next_broken_release()
        self._fails_back_to(self.b14, self.tree, "b14")


if __name__ == "__main__":
    unittest.main()
