"""#9768: 배포 시작 SHA 가드는 main 이력 기준이다.

main 이 배포 중에 앞서 나가도 조상 SHA 는 통과하고, main 이력에 없는 SHA 는
거부한다. 시험 본문은 test_deploy_from_main.py 에서 그대로 옮겼다.
"""

from __future__ import annotations

from test_deploy_from_main import DeployHarness


class ReleasePinShaGuardTest(DeployHarness):
    scenario = "chat"

    def test_a_sha_that_is_not_origin_main_is_refused(self) -> None:
        # A diverged commit that never landed on main is still refused; the
        # refusal now keys on main history, not on being the tip.
        self._write("apps/padiem-chat/app/diverged_marker.py", "x = 1\n")
        diverged = self._commit("diverged")
        result = self._run_main(
            diverged, "--ops-checkout", self.ops.as_posix(),
            "--state-dir", self.state.as_posix(), "--chat-db", self.db.as_posix(),
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("SHA_NOT_ORIGIN_MAIN", result.stderr)

    def test_an_ancestor_sha_passes_while_origin_main_is_ahead(self) -> None:
        # self.first is an ancestor of origin/main (self.second): main moving
        # ahead during the deploy no longer stops the run at the SHA guard.
        # The assertion pins the guard itself (no SHA_NOT_ORIGIN_MAIN, and the
        # resolved SHA is reported), not the later staging outcome.
        result = self._run_main(
            self.first, "--stage-only", "--ops-checkout", self.ops.as_posix(),
            "--state-dir", self.state.as_posix(), "--chat-db", self.db.as_posix(),
        )
        combined = result.stdout + result.stderr
        self.assertNotIn("SHA_NOT_ORIGIN_MAIN", combined)
        self.assertIn(f"SHA={self.first}", combined)

