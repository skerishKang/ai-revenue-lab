"""#9705 - a refused channel is retried with a growing, bounded wait; the refusal names its server.

Evidence for this file is the issue's own count: in the sixty seconds after a chat restart
finished, 3,442 of a week's 5,176 refusals were journalled, because every worker asked
again every five seconds however long the server took to come back.

Nothing here sleeps or reads a wall clock. The loops are driven against a virtual clock:
`time.sleep` and the worker's `stop.wait` record the wait and move the virtual time, and a
refusal is a function of that virtual time.
"""
from __future__ import annotations

import contextlib
import io
import unittest
import urllib.error
import urllib.request
from unittest import mock

import kagent.local_agent_mesh_concurrency as concurrency
import kagent.local_agent_oracle_mesh_executor as entry
from kagent.local_agent_mesh_refusal_backoff import (
    REFUSAL_BACKOFF_MAX_ENV,
    REFUSAL_BACKOFF_MAX_SECONDS,
    RefusalBackoff,
    ceiling_from_env,
)
from kagent.local_agent_oracle_mesh_executor import (
    OracleMeshChannelRefused,
    OracleMeshExecutor,
    ROUND_IDLE,
    ROUND_SKIPPED,
    ROUND_WORKED,
    channel_refusal_line,
)

SECRET = "deployment-channel-secret-value-261017"
CHAT = "https://chat.example.test"
QUEUE = "http://127.0.0.1:8797"
INTERVAL = 5  # tier-limit-keep: 6 시험 값: ORACLE_MESH_POLL_SECONDS 기본값과 같은 거절 뒤 첫 대기


class _Done(Exception):
    """Ends a loop that never ends on its own: the script ran out."""


class _Scripted:
    """A loop-facing executor whose rounds follow a script, one entry per round."""

    idle_poll_max_seconds = 60  # tier-limit-keep: 6 시험 값: 시험용 가짜 실행기의 유휴 간격 상한

    def __init__(self, script):
        self._script = list(script)
        self.calls = 0
        self.last_round = ROUND_SKIPPED

    def line_observations(self):
        return {"line_blocked_total": 0, "line_cleared_total": 0}

    def load_pending(self):
        return False

    def start_channel_watchdog(self):
        return None

    def run_once(self):
        self.calls += 1
        if not self._script:
            raise _Done()
        step = self._script.pop(0)
        if step == "refuse":
            raise OracleMeshChannelRefused("synthetic", leg="queue")
        if step == "error":
            raise RuntimeError("synthetic")
        self.last_round = step
        return {"ok": True} if step == ROUND_WORKED else None


class _VirtualStop:
    """Stands in for the worker's stop event: waits are recorded, never lived."""

    def __init__(self):
        self.waits = []

    def is_set(self):
        return False

    def wait(self, seconds):
        self.waits.append(seconds)


def _serial_waits(script, *, idle=INTERVAL, ceiling=REFUSAL_BACKOFF_MAX_SECONDS):
    waits = []
    executor = _Scripted(script)
    executor.refusal_backoff_max_seconds = ceiling
    with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
        with mock.patch.object(concurrency.time, "sleep", side_effect=waits.append):
            with contextlib.suppress(_Done):
                concurrency._serial_round(executor, idle)
    return waits


def _worker_waits(script, *, idle=INTERVAL, ceiling=REFUSAL_BACKOFF_MAX_SECONDS):
    stop = _VirtualStop()
    executor = _Scripted(script)
    executor.refusal_backoff_max_seconds = ceiling

    def finish(seconds, _wait=stop.wait):
        _wait(seconds)
        if not executor._script:
            stop.is_set = lambda: True

    stop.wait = finish
    with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
        concurrency._worker_round(executor, stop, idle, lambda: 0.0)
    return stop.waits


class TestTheSchedule(unittest.TestCase):
    def test_the_first_wait_is_the_interval_and_each_next_one_doubles_to_the_ceiling(self):
        backoff = RefusalBackoff(INTERVAL)
        waits = [backoff.next_wait() for _ in range(5)]
        self.assertEqual(waits, [5, 10, 15, 15, 15])

    def test_an_answer_starts_the_count_over(self):
        backoff = RefusalBackoff(INTERVAL)
        [backoff.next_wait() for _ in range(4)]
        self.assertEqual(backoff.refusals, 4)
        backoff.reset()
        self.assertEqual(backoff.refusals, 0)
        self.assertEqual([backoff.next_wait() for _ in range(2)], [5, 10])

    def test_the_ceiling_never_shortens_an_interval_the_operator_chose_longer(self):
        backoff = RefusalBackoff(60)  # tier-limit-keep: 6 시험 값: 운영자가 상한보다 길게 정한 간격
        self.assertEqual([backoff.next_wait() for _ in range(3)], [60, 60, 60])

    def test_a_ceiling_at_or_below_the_interval_is_the_old_constant_cadence(self):
        backoff = RefusalBackoff(INTERVAL, ceiling=INTERVAL)
        self.assertEqual([backoff.next_wait() for _ in range(4)], [5, 5, 5, 5])

    def test_the_wait_is_pure_arithmetic_with_no_clock_inside(self):
        with mock.patch("time.sleep", side_effect=AssertionError("slept")), \
                mock.patch("time.monotonic", side_effect=AssertionError("read the clock")):
            self.assertEqual(RefusalBackoff(INTERVAL).next_wait(), 5)


class TestTheCeilingKnob(unittest.TestCase):
    def test_unset_is_the_default(self):
        self.assertEqual(ceiling_from_env({}), REFUSAL_BACKOFF_MAX_SECONDS)

    def test_a_number_is_taken_and_clamped_to_the_same_bound_the_interval_has(self):
        self.assertEqual(ceiling_from_env({REFUSAL_BACKOFF_MAX_ENV: "40"}), 40)  # tier-limit-keep: 6 시험 값
        self.assertEqual(ceiling_from_env({REFUSAL_BACKOFF_MAX_ENV: "9999"}), 300)  # tier-limit-keep: 6 시험 값

    def test_a_bad_value_is_the_default_not_an_error(self):
        for bad in ("", "abc", "-3", "0", "1.5"):
            self.assertEqual(ceiling_from_env({REFUSAL_BACKOFF_MAX_ENV: bad}),
                             REFUSAL_BACKOFF_MAX_SECONDS, bad)

    def test_no_mapping_reads_the_process_environment(self):
        with mock.patch.dict("os.environ", {REFUSAL_BACKOFF_MAX_ENV: "25"}):  # tier-limit-keep: 6 시험 값
            self.assertEqual(ceiling_from_env(None), 25)  # tier-limit-keep: 6 시험 값


class TestTheLoopsBackOff(unittest.TestCase):
    def _both(self, script, **kwargs):
        return _serial_waits(script, **kwargs), _worker_waits(script, **kwargs)

    def test_consecutive_refusals_wait_longer_each_time_up_to_the_ceiling(self):
        script = ["refuse"] * 5
        serial, worker = self._both(script)
        self.assertEqual(serial, [5, 10, 15, 15, 15])
        self.assertEqual(worker, [5, 10, 15, 15, 15])

    def test_an_empty_answer_resets_and_the_next_refusal_starts_from_the_interval(self):
        script = ["refuse", "refuse", ROUND_IDLE, "refuse"]
        serial, worker = self._both(script)
        # 5, 10 for the refusals; 1 is the idle schedule's own first gap; then 5 again.
        self.assertEqual(serial, [5, 10, 1, 5])
        self.assertEqual(worker, [5, 10, 1, 5])

    def test_a_claimed_dispatch_resets_too(self):
        script = ["refuse", "refuse", ROUND_WORKED, "refuse"]
        serial, worker = self._both(script)
        self.assertEqual(serial[:2], [5, 10])
        self.assertEqual(serial[-1], 5)
        self.assertEqual(worker[:2], [5, 10])
        self.assertEqual(worker[-1], 5)

    def test_a_round_this_host_skipped_does_not_count_as_an_answer(self):
        # A skipped round never asked the lane, so it cannot say the lane is back.
        script = ["refuse", ROUND_SKIPPED, "refuse"]
        serial, worker = self._both(script)
        self.assertEqual(serial[0], 5)
        self.assertEqual(serial[-1], 10)
        self.assertEqual(worker[0], 5)
        self.assertEqual(worker[-1], 10)

    def test_the_first_refusal_is_unchanged(self):
        serial, worker = self._both(["refuse"], idle=7)  # tier-limit-keep: 6 시험 값
        self.assertEqual(serial, [7])
        self.assertEqual(worker, [7])

    def test_a_worker_backs_off_from_any_failed_round_not_only_a_refusal(self):
        # The worker loop has always survived any exception; it now also backs off from it.
        self.assertEqual(_worker_waits(["error", "error", "error"]), [5, 10, 15])

    def test_the_serial_loop_still_ends_on_an_unexpected_exception(self):
        executor = _Scripted(["error"])
        with contextlib.redirect_stderr(io.StringIO()):
            with mock.patch.object(concurrency.time, "sleep", side_effect=AssertionError("slept")):
                with self.assertRaises(RuntimeError):
                    concurrency._serial_round(executor, INTERVAL)

    def test_each_worker_counts_for_itself(self):
        first, second = _worker_waits(["refuse"] * 3), _worker_waits(["refuse"])
        self.assertEqual(first, [5, 10, 15])
        self.assertEqual(second, [5], "a second worker does not inherit the first one's count")

    def test_a_ceiling_that_is_not_a_positive_number_is_the_default(self):
        # A stand-in executor answers every attribute with a Mock; a loop must still run.
        for bad in (mock.Mock(), True, False, 0, -3, "15", None):  # tier-limit-keep: 6 시험 값
            executor = _Scripted(["refuse"] * 3)
            executor.refusal_backoff_max_seconds = bad
            waits = []
            with contextlib.redirect_stderr(io.StringIO()):
                with mock.patch.object(concurrency.time, "sleep", side_effect=waits.append):
                    with contextlib.suppress(_Done):
                        concurrency._serial_round(executor, INTERVAL)
            self.assertEqual(waits, [5, 10, 15], repr(bad))

    def test_an_executor_that_names_no_ceiling_gets_the_default(self):
        waits = []
        executor = _Scripted(["refuse"] * 4)
        with contextlib.redirect_stderr(io.StringIO()):
            with mock.patch.object(concurrency.time, "sleep", side_effect=waits.append):
                with contextlib.suppress(_Done):
                    concurrency._serial_round(executor, INTERVAL)
        self.assertEqual(waits, [5, 10, 15, 15])


ENTRY_ENV = {
    "ORACLE_MESH_CHAT_ORIGIN": "https://chat.example.test",
    "ORACLE_MESH_CHANNEL_SECRET_FILE": "fake",
    "ORACLE_MESH_MESHCTRL_JS": "fake",
    "ORACLE_MESH_LOGIN_USER": "synthetic",
    "ORACLE_MESH_PASSWORD_FILE": "fake",
}


class TestTheEntrypointCarriesTheCeiling(unittest.TestCase):
    """`main()` reads the operator's number once and hands it to every executor it builds."""

    def _gaps(self, environ):
        built, waits = {}, []

        def factory(**kwargs):
            built.update(kwargs)
            executor = _Scripted(["refuse"] * 4)
            executor.refusal_backoff_max_seconds = kwargs["refusal_backoff_max_seconds"]
            return executor

        env = {**ENTRY_ENV, **environ}
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            with mock.patch.object(entry, "deployment_secret_password_provider",
                                   return_value=lambda: "fake"), \
                    mock.patch.object(entry, "_read_secret_file", return_value=SECRET), \
                    mock.patch.object(entry, "make_oracle_mesh_executor", side_effect=factory), \
                    mock.patch("time.sleep", side_effect=waits.append):
                with contextlib.suppress(_Done):
                    entry.main(env)
        return built["refusal_backoff_max_seconds"], waits

    def test_unset_is_the_default_backoff(self):
        ceiling, waits = self._gaps({})
        self.assertEqual(ceiling, REFUSAL_BACKOFF_MAX_SECONDS)
        self.assertEqual(waits, [5, 10, 15, 15])

    def test_a_ceiling_at_the_interval_gives_the_old_constant_cadence_back(self):
        ceiling, waits = self._gaps({REFUSAL_BACKOFF_MAX_ENV: "5"})
        self.assertEqual(ceiling, 5)
        self.assertEqual(waits, [5, 5, 5, 5])

    def test_the_operators_interval_is_still_the_first_wait(self):
        _, waits = self._gaps({"ORACLE_MESH_POLL_SECONDS": "3"})
        self.assertEqual(waits, [3, 6, 12, 15])


class TestARestartOnAVirtualClock(unittest.TestCase):
    """The same loop against a server that is down until a virtual instant."""

    def _asks(self, outage_seconds, ceiling):
        state = {"now": 0.0, "asks": [], "answered": False}

        class _Lane:
            idle_poll_max_seconds = 60  # tier-limit-keep: 6 시험 값
            refusal_backoff_max_seconds = ceiling
            last_round = ROUND_SKIPPED

            def run_once(self):
                state["asks"].append(state["now"])
                if state["now"] < outage_seconds:
                    raise OracleMeshChannelRefused("synthetic", leg="queue")
                self.last_round = ROUND_IDLE
                state["answered"] = True
                return None

        def sleep(seconds):
            state["now"] += seconds
            if state["answered"]:
                raise _Done()

        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            with mock.patch.object(concurrency.time, "sleep", side_effect=sleep):
                with contextlib.suppress(_Done):
                    concurrency._serial_round(_Lane(), INTERVAL)
        return state["asks"]

    def test_the_ask_times_of_a_twenty_three_second_restart(self):
        # 23 s is the issue's own average (sixteen workers, about 73 refusals).
        asks = self._asks(23, REFUSAL_BACKOFF_MAX_SECONDS)  # tier-limit-keep: 6 시험 값
        self.assertEqual(asks, [0, 5, 15, 30])
        constant = self._asks(23, INTERVAL)  # tier-limit-keep: 6 시험 값
        self.assertEqual(constant, [0, 5, 10, 15, 20, 25])
        self.assertLess(len(asks) - 1, len(constant) - 1, "fewer refused asks than before")

    def test_a_long_restart_is_asked_at_least_half_as_often(self):
        backed = self._asks(185, REFUSAL_BACKOFF_MAX_SECONDS)  # tier-limit-keep: 6 시험 값
        constant = self._asks(185, INTERVAL)  # tier-limit-keep: 6 시험 값
        refused_backed, refused_constant = len(backed) - 1, len(constant) - 1
        self.assertEqual(refused_constant, 37)  # tier-limit-keep: 6 시험 값
        self.assertEqual(refused_backed, 14)  # tier-limit-keep: 6 시험 값
        self.assertLessEqual(refused_backed * 2, refused_constant)

    def test_the_server_is_asked_again_within_the_ceiling_after_it_comes_back(self):
        for outage in range(1, 120):  # tier-limit-keep: 6 시험 값
            asks = self._asks(outage, REFUSAL_BACKOFF_MAX_SECONDS)
            lag = asks[-1] - outage
            self.assertLessEqual(lag, REFUSAL_BACKOFF_MAX_SECONDS, "outage=%s" % outage)


class _Response(io.BytesIO):
    def __init__(self, payload, code=200):
        super().__init__(payload)
        self.status = code

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
        return False


def _executor(**kwargs):
    class _StubPort:
        def read_bytes(self, *, node_ref, file_path, timeout_seconds):
            del node_ref, file_path, timeout_seconds
            return b""

    return OracleMeshExecutor(chat_origin=CHAT, channel_secret=SECRET,
                              read_port=_StubPort(), **kwargs)


class TestTheRefusalNamesItsServer(unittest.TestCase):
    def _refusal(self, executor, answer):
        class _Opener:
            def open(self, request, timeout=None):
                del request, timeout
                if isinstance(answer, Exception):
                    raise answer
                body, status = answer
                return _Response(body, status)

        with mock.patch("urllib.request.build_opener", return_value=_Opener()):
            with self.assertRaises(OracleMeshChannelRefused) as caught:
                executor.poll_once()
        return caught.exception

    def test_a_refused_poll_is_labelled_by_the_server_that_was_asked(self):
        refused = (b'{"ok":false}', 503)  # tier-limit-keep: 6 시험 값: HTTP 상태 코드
        queue = self._refusal(_executor(queue_origin=QUEUE), refused)
        chat = self._refusal(_executor(), refused)
        self.assertEqual(str(queue), "queue channel refused the poll")
        self.assertEqual(queue.leg, "queue")
        self.assertEqual(str(chat), "chat channel refused the poll")
        self.assertEqual(chat.leg, "chat")

    def test_a_transport_failure_is_labelled_the_same_way(self):
        down = urllib.error.URLError("connection refused")
        queue = self._refusal(_executor(queue_origin=QUEUE), down)
        chat = self._refusal(_executor(), down)
        self.assertEqual(str(queue), "queue channel transport refused")
        self.assertEqual(str(chat), "chat channel transport refused")

    def test_a_dispatch_the_queue_got_wrong_is_the_queues_refusal(self):
        cases = {
            b'{"ok":true,"dispatch":"x"}': "queue channel returned a malformed dispatch",
            b'{"ok":true,"dispatch":{"kind":"other"}}': "queue channel returned an unknown dispatch kind",
            b'{"ok":true,"dispatch":{"kind":"command"}}':
                "queue channel returned a command dispatch without a command",
        }
        for body, message in cases.items():
            # One executor per case: it builds its HTTP opener once and keeps it.
            executor = _executor(queue_origin=QUEUE)
            self.assertEqual(str(self._refusal(executor, (body, 200))), message)  # tier-limit-keep: 6 시험 값: HTTP 상태 코드

    def test_the_word_and_the_leg_field_never_disagree(self):
        # The defect of #9705: the line said chat while the field said queue.
        down = urllib.error.URLError("connection refused")
        for executor, leg in ((_executor(queue_origin=QUEUE), "queue"), (_executor(), "chat")):
            exc = self._refusal(executor, down)
            line = channel_refusal_line(exc)
            self.assertTrue(line.startswith("oracle-mesh-executor channel refusal: " + leg + " channel "), line)
            self.assertTrue(line.endswith(" leg=" + leg), line)
            other = "chat" if leg == "queue" else "queue"
            self.assertNotIn(other + " channel", line)

    def test_a_refusal_with_no_leg_keeps_its_old_wording(self):
        line = channel_refusal_line(OracleMeshChannelRefused("the deployment secret file is empty"))
        self.assertEqual(line, "oracle-mesh-executor channel refusal: the deployment secret file is empty")


if __name__ == "__main__":
    unittest.main()
