"""Running-tree check (#9696): content hashes against the commit, read-only.

Builds a throwaway repository, then service trees the way the deploy script leaves them
(links into a mirror, a copied release, a mirrored queue root), and runs the real script.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "check_running_trees.py"
TIMEOUT = 120  # tier-limit-keep: 4 시험 한 번이 끝나는 조건(제한 시간)

REPO_FILES = {
    "apps/padiem-chat/app/__init__.py": "# chat\n",
    "apps/padiem-chat/app/routes.py": "ROUTES = 1\n",
    "packages/padiem-ai-core/padiem_ai_core/__init__.py": "# core\n",
    "packages/padiem-ai-core/padiem_ai_core/limits.py": "LIMIT = 1\n",
    "packages/padiem-control-plane/padiem_control_plane/__init__.py": "# cp\n",
    "packages/padiem-auth-verify/verify.py": "VERIFY = 1\n",
    "packages/padiem-control-plane/com2_edge_proof.py": "EDGE = 1\n",
    "apps/korean-ai-code-agent/src/kagent/__init__.py": "# kagent\n",
    "apps/padiem-ai-engine/clients/python/padiem_ai_engine_client/__init__.py": "# client\n",
    "apps/padiem-ai-engine/app/asgi_app.py": "ASGI = 1\n",
    "apps/padiem-ai-engine/asgi.py": "# asgi\n",
    "apps/korean-ai-platform/asgi.py": "# b14\n",
    "apps/korean-ai-platform/core/models.py": "MODELS = 1\n",
    "apps/padiem-mesh-queue/service.py": "# queue\n",
    "apps/padiem-mesh-queue/store.py": "STORE = 1\n",
    "apps/padiem-mesh-queue/tests/test_store.py": "# not running code\n",
    "apps/padiem-mesh-queue/README.md": "docs\n",
    "apps/padiem-mesh-queue/deploy/health_check.sh": "#!/bin/sh\n",
}


def can_link() -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        try:
            os.symlink(tmp, os.path.join(tmp, "probe"), target_is_directory=True)
        except (OSError, NotImplementedError):
            return False
    return True


@unittest.skipUnless(can_link(), "this platform cannot create symbolic links")
class RunningTreeCheck(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="running-trees-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = self.tmp / "ops"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "test")
        for relative, text in REPO_FILES.items():
            self.put(self.repo, relative, text)
        self.first = self.commit("base")
        self.mirror = self.tmp / "src" / self.first
        for relative, text in REPO_FILES.items():
            self.put(self.mirror, relative, text)
        self.roots = {name: self.tmp / name for name in ("chat", "p01", "b14", "queue", "oracle")}
        self.build_chat()
        self.build_p01()
        self.build_b14()
        self.build_queue()
        self.build_executor()

    # --- fixture: the shapes the deploy installers leave on the host ----------------

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True,
                              encoding="utf-8", timeout=TIMEOUT, check=True).stdout.strip()

    def put(self, root: Path, relative: str, text: str) -> None:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def link(self, link: Path, target: Path) -> None:
        link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, link, target_is_directory=target.is_dir())

    def build_chat(self) -> None:
        root = self.roots["chat"]
        for name, repo in (("app", "apps/padiem-chat/app"), ("padiem_ai_core", "packages/padiem-ai-core/padiem_ai_core"),
                           ("padiem_control_plane", "packages/padiem-control-plane/padiem_control_plane"),
                           ("padiem_auth_verify.py", "packages/padiem-auth-verify/verify.py"),
                           ("com2_edge_proof.py", "packages/padiem-control-plane/com2_edge_proof.py"),
                           ("kagent", "apps/korean-ai-code-agent/src/kagent"),
                           ("padiem_ai_engine_client", "apps/padiem-ai-engine/clients/python/padiem_ai_engine_client")):
            self.link(root / name, self.mirror / repo)

    def build_p01(self) -> None:
        release = self.tmp / "p01-releases" / "p01.abc"
        engine = "apps/padiem-ai-engine"
        shutil.copytree(self.mirror / engine / "app", release / "app")
        shutil.copytree(self.mirror / engine / "clients", release / "clients")
        shutil.copy2(self.mirror / engine / "asgi.py", release / "asgi.py")
        shutil.copytree(self.mirror / "packages/padiem-ai-core/padiem_ai_core", release / "padiem_ai_core")
        shutil.copytree(self.mirror / "packages/padiem-control-plane/padiem_control_plane", release / "padiem_control_plane")
        shutil.copytree(self.mirror / "apps/korean-ai-code-agent/src/kagent", release / "kagent")
        self.link(self.roots["p01"] / "app", release)

    def build_b14(self) -> None:
        shutil.copytree(self.mirror / "apps/korean-ai-platform", self.tmp / "b14-tree")
        self.put(self.tmp / "b14-tree", "padiem_ai_core/pc_work_metrics.py", "# staged by the deploy\n")
        self.link(self.roots["b14"], self.tmp / "b14-tree")

    def build_queue(self) -> None:
        shutil.copytree(self.mirror / "apps/padiem-mesh-queue", self.roots["queue"])
        shutil.rmtree(self.roots["queue"] / "tests")
        self.put(self.roots["queue"], "queue.env", "SECRET=1\n")
        self.put(self.roots["queue"], "queue.sqlite3", "db\n")
        self.link(self.roots["queue"] / "app", self.mirror / "apps/padiem-chat/app")
        self.link(self.roots["queue"] / "padiem_ai_core", self.mirror / "packages/padiem-ai-core/padiem_ai_core")
        self.link(self.roots["queue"] / "padiem_control_plane", self.mirror / "packages/padiem-control-plane/padiem_control_plane")

    def build_executor(self) -> None:
        release = self.tmp / "oracle-releases" / self.first
        shutil.copytree(self.mirror / "apps/korean-ai-code-agent/src/kagent", release / "kagent")
        shutil.copytree(self.mirror / "packages/padiem-ai-core/padiem_ai_core", release / "padiem_ai_core")
        self.put(release, "padiem_agent/__init__.py", "# carried forward, not tracked\n")
        self.link(self.roots["oracle"] / "kagent-src", release)

    # --- running the check --------------------------------------------------------

    def run_check(self, *extra: str, sha: str = ""):
        roots = [f"--root={name}={path}" for name, path in
                 (("chat", self.roots["chat"]), ("p01", self.roots["p01"]), ("b14", self.roots["b14"]),
                  ("queue", self.roots["queue"]), ("executor", self.roots["oracle"]))]
        command = [sys.executable, "-I", str(SCRIPT), "--ops-checkout", str(self.repo), *roots, *extra]
        if sha:
            command += ["--sha", sha]
        return subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                              timeout=TIMEOUT, check=False)

    def snapshot(self) -> list:
        seen = []
        for base in (self.tmp / "src", self.tmp / "p01-releases", self.tmp / "b14-tree", self.tmp / "oracle-releases",
                     *self.roots.values()):
            for here, _dirs, names in os.walk(base):
                for name in names:
                    info = os.lstat(os.path.join(here, name))
                    seen.append((os.path.join(here, name), info.st_size, info.st_mtime_ns))
        return sorted(seen)

    # --- cases ----------------------------------------------------------------------

    def test_trees_that_match_the_commit_report_match(self) -> None:
        before = self.snapshot()
        done = self.run_check()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("RUNNING_TREES=MATCH", done.stdout)
        for name in ("chat", "p01", "b14", "queue", "executor"):
            self.assertRegex(done.stdout, r"RUNNING_TREE service=%s state=MATCH " % name)
        self.assertNotIn("DIFF ", done.stdout.replace("RUNNING_TREES=DIFF", ""))
        self.assertEqual(self.snapshot(), before, "the check must not change anything it reads")

    def test_a_changed_file_and_a_missing_file_are_listed(self) -> None:
        self.put(self.mirror, "apps/padiem-chat/app/routes.py", "ROUTES = 2\n")
        os.remove(self.roots["p01"] / "app" / "asgi.py")
        done = self.run_check()
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("DIFF chat apps/padiem-chat/app/routes.py", done.stdout)
        self.assertIn("DIFF queue apps/padiem-chat/app/routes.py", done.stdout)
        self.assertIn("MISSING p01 apps/padiem-ai-engine/asgi.py", done.stdout)
        self.assertRegex(done.stdout, r"RUNNING_TREES=DIFF differ=2 missing=1")
        self.assertRegex(done.stdout, r"RUNNING_TREE service=b14 state=MATCH ")

    def test_a_file_missing_inside_a_directory_is_listed_by_name(self) -> None:
        os.remove(self.mirror / "apps/padiem-chat/app/routes.py")
        done = self.run_check("--services", "chat")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("MISSING chat apps/padiem-chat/app/routes.py\n", done.stdout)
        self.assertNotIn("not in the running tree", done.stdout)
        self.assertRegex(done.stdout, r"service=chat state=DIFF files=\d+ differ=0 missing=1 ")

    def test_a_link_left_on_an_older_mirror_is_found(self) -> None:
        older = self.tmp / "src" / ("0" * 40)
        for relative, text in REPO_FILES.items():
            self.put(older, relative, text.replace("= 1", "= 0"))
        os.remove(self.roots["queue"] / "app")
        self.link(self.roots["queue"] / "app", older / "apps/padiem-chat/app")
        done = self.run_check("--services", "queue")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("DIFF queue apps/padiem-chat/app/routes.py", done.stdout)
        self.assertNotIn("service=chat", done.stdout)

    def test_a_file_only_the_running_tree_has_is_counted_and_listed_on_request(self) -> None:
        self.put(self.mirror, "apps/padiem-chat/app/hotfix.py", "PATCH = 1\n")
        quiet = self.run_check("--services", "chat")
        self.assertEqual(quiet.returncode, 0, quiet.stdout)
        self.assertRegex(quiet.stdout, r"service=chat state=MATCH files=\d+ differ=0 missing=0 extra=1")
        self.assertNotIn("EXTRA ", quiet.stdout)
        loud = self.run_check("--services", "chat", "--show-extra")
        self.assertIn("EXTRA chat apps/padiem-chat/app/hotfix.py", loud.stdout)
        strict = self.run_check("--services", "chat", "--fail-on-extra")
        self.assertEqual(strict.returncode, 1, strict.stdout)

    def test_the_commit_it_is_asked_about_is_the_one_compared(self) -> None:
        self.put(self.repo, "apps/padiem-chat/app/routes.py", "ROUTES = 5\n")
        second = self.commit("change")
        newer = self.run_check("--services", "chat", sha=second)
        self.assertEqual(newer.returncode, 1, newer.stdout)
        self.assertIn("DIFF chat apps/padiem-chat/app/routes.py", newer.stdout)
        older = self.run_check("--services", "chat", sha=self.first)
        self.assertEqual(older.returncode, 0, older.stdout)
        self.assertIn("sha=" + self.first, older.stdout)

    def test_a_service_that_is_not_installed_is_not_a_diff(self) -> None:
        shutil.rmtree(self.roots["oracle"])
        done = self.run_check()
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertRegex(done.stdout, r"RUNNING_TREE service=executor state=NOT_INSTALLED ")

    def test_an_unknown_commit_cannot_be_verified(self) -> None:
        done = self.run_check(sha="f" * 40)
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertIn("RUNNING_TREES=UNVERIFIABLE", done.stdout)

    def test_the_script_has_no_way_to_write(self) -> None:
        source = SCRIPT.read_text(encoding="utf-8")
        for word in ("shutil", "os.remove", "os.unlink", "os.rename", "os.replace", "os.mkdir", "os.makedirs",
                     "os.symlink", "os.chmod", "os.utime", "rmtree", ".write(", "systemctl", '"checkout"',
                     '"fetch"', '"pull"', '"reset"', '"clean"', '"commit"', '"add"'):
            self.assertFalse(word in source, "the script must not contain " + word)
        for call in re.findall(r"(?<![\w.])open\(([^)]*)\)", source):
            modes = re.findall(r"['\"]([rwaxbt+]+)['\"]", call)
            self.assertFalse([mode for mode in modes if set(mode) & set("wax+")], call)


if __name__ == "__main__":
    unittest.main()
