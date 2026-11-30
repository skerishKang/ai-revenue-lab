"""#39 — PC가 답한 뒤 결과 제출이 늦어도 임대가 끊기지 않는다.

운영센터 #39(2026-11-29, CGI-1 5건)의 증거: executor 저널에는 `claimed →
start → spawn → reply → result`가 모두 있었고 큐 DB에는 `failed/no_reply`가
남았다. PC는 답했고, 결과를 디스크에 남기고 서버에 보내는 사이(60초 임대)
에서 끊긴 것이다. 임대 갱신 스레드는 콘솔이 답한 직후 멈췄으므로, 그 뒤의
`_persist_pending()`(fsync)과 POST는 갱신 없이 진행됐다.

이 시험은 세 가지만 고정한다.

1. 결과를 POST하는 순간에도 그 claim의 갱신이 살아 있다(끊기지 않았다).
2. 서버가 결과를 받은 뒤에야 갱신이 멈춘다.
3. persist 실패는 닫힌 이름 하나(`persisted ... reason=OSError`)로 남고,
   데스크톱 leg도 텍스트 leg과 같은 `persisted → submit → submit_ok`를 찍는다.

새 시험 파일은 다른 시험 파일을 import하지 않는다.
"""
from __future__ import annotations

import contextlib
import io
import threading
import unittest

from kagent.local_agent_oracle_mesh_executor import (
    POLL_PATH,
    RESULT_PATH,
    OracleMeshDispatch,
    OracleMeshExecutionOutcome,
    OracleMeshExecutor,
)

SECRET = "deployment-channel-secret-value-261129"
CHAT = "http://127.0.0.1:8798"
EDGE = "com2-edge-proof-secret-" + "e" * 32
NODE = "node-ref-261129"
FILE_PATH = "C:/synthetic/answer.txt"
BODY = "본문".encode("utf-8")


def _dispatch(**extra) -> dict:
    payload = {
        "dispatch_id": "dsp-261129",
        "nonce": "n" * 32,
        "node_ref": NODE,
        "file_path": FILE_PATH,
        "command_id": "cmd-261129",
        "run_id": "run-261129",
        "granted_root": "C:/synthetic",
    }
    payload.update(extra)
    return payload


class _ReadPort:
    """The real read port's own signature: a fake must not swallow a bad call."""

    def read_bytes(self, *, node_ref: str, file_path: str,
                   timeout_seconds: int = 60, max_bytes: int = 1_048_576) -> bytes:
        del node_ref, file_path, timeout_seconds, max_bytes
        return BODY


def _executor(**kwargs) -> OracleMeshExecutor:
    return OracleMeshExecutor(
        chat_origin=CHAT, channel_secret=SECRET, edge_secret=EDGE,
        read_port=_ReadPort(), **kwargs,
    )


def _phases(journal: str) -> list[str]:
    return [
        line.split(" phase=")[1].split(" ")[0]
        for line in journal.splitlines() if " phase=" in line
    ]


class TestTheClaimOutlivesThePersistAndSubmitGap(unittest.TestCase):
    def test_the_claim_is_still_renewed_when_the_result_is_posted(self):
        """#39: the lease must cover the post, not only the console answer."""
        executor = _executor()
        renewers: list[threading.Event] = []

        def fake_renewal(dispatch):
            del dispatch
            event = threading.Event()
            renewers.append(event)
            return event

        executor.start_lease_renewal = fake_renewal
        seen: dict[str, bool] = {}

        def transport(path, payload):
            del payload
            if path == POLL_PATH:
                return 200, {"ok": True, "dispatch": _dispatch()}
            self.assertEqual(path, RESULT_PATH)
            seen["stopped_at_submit"] = renewers[0].is_set()
            return 200, {"ok": True, "accepted": True}

        executor._transport = transport
        with contextlib.redirect_stderr(io.StringIO()):
            executor.run_once()

        self.assertEqual(len(renewers), 1, "one claim, one renewal")
        self.assertFalse(
            seen.get("stopped_at_submit"),
            "the claim stopped renewing before the result was posted (#39)",
        )
        self.assertTrue(renewers[0].is_set(), "the renewal stops after the server has it")

    def test_a_failed_persist_prints_its_closed_name_only(self):
        executor = _executor()
        executor._persist_pending = lambda: "OSError"
        dispatch = OracleMeshDispatch(**_dispatch())
        outcome = OracleMeshExecutionOutcome(
            termination="exited", exit_code=0, body=BODY,
        )
        # A transient refusal is the leg that reports the persist warning to its
        # caller, so the closed name is observable where an operator reads it.
        executor._transport = lambda path, payload: (503, {"error": {"code": "store_busy"}})
        journal = io.StringIO()
        with contextlib.redirect_stderr(journal):
            report = executor.submit(dispatch, outcome)

        self.assertEqual(report.get("persist_error"), "OSError", report)
        self.assertIs(report.get("resend_pending"), True, report)
        lines = [line for line in journal.getvalue().splitlines()
                 if " phase=persisted" in line]
        self.assertEqual(len(lines), 1, journal.getvalue())
        self.assertIn("reason=OSError", lines[0])
        self.assertNotIn(FILE_PATH, journal.getvalue())

    def test_the_desktop_leg_marks_persist_then_submit_then_ok(self):
        executor = _executor()
        dispatch = OracleMeshDispatch(**_dispatch(kind="desktop", file_path=""))
        outcome = OracleMeshExecutionOutcome(
            termination="captured", exit_code=None, body=b"", note="화면",
        )
        executor._transport = lambda path, payload: (200, {"ok": True, "accepted": True})
        journal = io.StringIO()
        with contextlib.redirect_stderr(journal):
            report = executor.submit(dispatch, outcome)

        self.assertIs(report.get("ok"), True, report)
        marked = [phase for phase in _phases(journal.getvalue())
                  if phase in ("persisted", "submit", "submit_ok")]
        self.assertEqual(marked, ["persisted", "submit", "submit_ok"], journal.getvalue())


if __name__ == "__main__":
    unittest.main()
