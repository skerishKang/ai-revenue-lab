"""Every step of one PC command has its own journal line, and a whole answer is not waited on twice.

The real ``node`` runs the real bootstrap in front of a stand-in client that opens a stand-in ``ws``, sends
one ``runcommands`` and prints the reply, as ``meshctrl.js`` does. What the PC says, and how the client
ends, is written per test.
"""
from __future__ import annotations

import base64
import json
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from kagent import local_agent_mesh_command_phases as phases
from kagent.local_agent_mesh_client_marks import CLIENT_STEPS, answer_complete, with_marks
from kagent.local_agent_meshcentral_command_port import MeshCentralCliCommandPort

TAG = "dsp_" + "a" * 32 + ":" + "b" * 32
FRAME = b"PADIEM_B64=" + TAG.encode() + b":b2s=\r\n"
STEPS = [phases.SPAWN, phases.CLIENT_UP, phases.MESH_LOGIN, phases.COMMAND_SENT, phases.PC_FIRST, phases.PC_SHELL_UP,
         phases.PC_DONE, phases.PC_ANSWER, phases.REPLY, phases.CLIENT_EXIT]
PRIVATE = "fixture-private-words"

_WS = r"""
const { EventEmitter } = require('node:events');
module.exports = class extends EventEmitter {
    constructor() {
        super();
        this.hear = (m) => this.emit('message', Buffer.from(JSON.stringify(m)));
        setImmediate(() => { this.hear({action: 'serverinfo', serverinfo: {}}); this.emit('open'); });
    }
    send(data) {
        const frame = JSON.parse(data), node = frame.nodeids[0], script = frame.cmds;
        const pid = /__PADIEM_PID__[0-9a-f]{16}=/.exec(script)[0] + '4242\r\n';
        const last = 'PADIEM_B64=' + /dsp_[0-9a-f]+:[0-9a-f]{32}/.exec(script)[0] + ':b2s=\r\n__PADIEM_EXIT__12\r\n';
        const console = (nodeid, value) => this.hear({action: 'msg', type: 'console', nodeid, value});
        const told = [
            () => console('node//another', pid + last),
            () => console(node, 'profile text\r\n'), () => console(node, pid), () => console(node, last),
            () => this.hear({action: 'msg', type: 'runcommands', result: pid + last, responseid: 'of-another-client', nodeid: node}),
            () => this.hear({action: 'msg', type: 'runcommands', result: pid + last, responseid: frame.responseid, nodeid: node}),
        ];
        told.forEach((tell, i) => setTimeout(tell, 20 * (i + 1)));
    }
};
"""
_CLIENT = r"""
const args = process.argv, of = (name) => args[args.indexOf(name) + 1];
const ws = new (require('ws'))(of('--url'));
ws.on('open', () => ws.send(JSON.stringify({action: 'runcommands', nodeids: [of('--id')], type: 2, cmds: of('--run'), responseid: 'mine', runAsUser: 0, reply: true})));
ws.on('message', (raw) => {
    const data = JSON.parse(raw);
    if (data.type !== 'runcommands' || data.responseid !== 'mine') return;
    const result = data.result;
    /*END*/
});
"""
ENDS = "console.log(result); process.exit();"


def _client(folder: Path, end: str = ENDS, *, ws: bool = True) -> str:
    if ws:
        package = folder / "node_modules" / "ws"
        package.mkdir(parents=True)
        (package / "index.js").write_text(_WS, encoding="utf-8")
    path = folder / "meshctrl.js"
    path.write_text(_CLIENT.replace("/*END*/", end), encoding="utf-8")
    return str(path)


class AnswerComplete(unittest.TestCase):
    def test_only_a_whole_frame_of_this_run_with_a_whole_exit_line_is_an_answer(self):
        whole = b"__PADIEM_PID__x=1\r\n" + FRAME + b"__PADIEM_EXIT__12\r\n"
        self.assertTrue(answer_complete([whole], TAG))
        for cut in range(len(whole)):
            self.assertFalse(answer_complete([whole[:cut]], TAG), whole[:cut])
        other = FRAME.replace(b"a" * 32, b"c" * 32)
        self.assertFalse(answer_complete([other + b"__PADIEM_EXIT__0\r\n"], TAG))
        self.assertFalse(answer_complete([FRAME + other + b"__PADIEM_EXIT__0\r\n"], TAG))
        self.assertTrue(answer_complete([other + b"__PADIEM_EXIT__0\r\n" + whole], TAG))
        self.assertFalse(answer_complete([whole], None))

    def test_the_exit_line_may_come_in_two_reads(self):
        whole = FRAME + b"__PADIEM_EXIT__12\r\n"
        for cut in range(1, len(whole)):
            self.assertTrue(answer_complete([whole[:cut], whole[cut:]], TAG), cut)


class CommandLine(unittest.TestCase):
    def test_only_the_bootstrap_of_the_node_client_changes(self):
        argv = ["node", "-e", "BOOT", "meshctrl.js", "runcommand", "--id", "node//pc"]
        marked = with_marks(argv, "node//pc", "0" * 16)
        self.assertTrue(marked[2].endswith("BOOT") and marked[2] != "BOOT")
        self.assertEqual(marked[:2] + marked[3:], argv[:2] + argv[3:])
        self.assertEqual(argv[2], "BOOT")
        self.assertEqual(with_marks(["other", "-e", "BOOT"], "node//pc", None), ["other", "-e", "BOOT"])


@unittest.skipIf(sys.platform == "win32" or not shutil.which("node"), "POSIX pipes and node")
class OneCommand(unittest.TestCase):
    def run_one(self, end: str = ENDS, *, ws: bool = True, observer=None):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.children, seen = [], []

        def popen(argv, **kwargs):
            self.children.append(subprocess.Popen(argv, **kwargs))
            return self.children[-1]

        port = MeshCentralCliCommandPort(
            command_runner=lambda *a, **k: None, meshctrl_js=_client(Path(folder.name), end, ws=ws),
            login_user="operator", password_provider=lambda: "word", popen_factory=popen)
        started = time.monotonic()
        outcome = port.run_command(
            node_ref="node//pc", command="Write-Output '" + PRIVATE + "'", dispatch_id="dsp_" + secrets.token_hex(16),
            phase_observer=observer or (lambda name, **fields: seen.append((name, fields))))
        self.took = time.monotonic() - started
        deadline = time.monotonic() + 10
        while self.children[0].poll() is None or not observer and phases.CLIENT_EXIT not in [name for name, _ in seen]:
            self.assertLess(time.monotonic(), deadline, seen)
            time.sleep(0.01)
        self.assertEqual(len(self.children), 1)
        return outcome, seen

    def assert_answered(self, outcome):
        self.assertEqual((outcome.termination, outcome.exit_code, outcome.output), ("exited", 12, b"ok"))

    def assert_steps(self, seen):
        names = [name for name, _ in seen]
        # The client's own end is seen beside the next step, so those two have no order.
        self.assertEqual(names[:-2] + sorted(names[-2:], key=STEPS.index), STEPS)

    def test_each_step_is_journaled_once_in_order_and_says_nothing_else(self):
        outcome, seen = self.run_one()
        self.assert_answered(outcome)
        self.assert_steps(seen)
        self.assertEqual([fields for _, fields in seen], [{}] * len(STEPS))

    def test_a_client_that_stays_after_the_whole_answer_is_not_waited_for_and_is_ended(self):
        outcome, seen = self.run_one("process.stdout.write(result + '\\n'); setInterval(() => {}, 1000);")
        self.assert_answered(outcome)
        self.assertLess(self.took, 1.0)
        self.assert_steps(seen)
        self.assertEqual(self.children[0].returncode, -9)

    def test_an_answer_that_comes_in_parts_is_waited_for_to_its_last_line(self):
        for cut in ("12\\r", "2\\r", "\\r"):
            with self.subTest(cut):
                outcome, _ = self.run_one(
                    "const at = result.lastIndexOf('" + cut + "'); process.stdout.write(result.slice(0, at));"
                    " setTimeout(() => { process.stdout.write(result.slice(at)); process.exit(); }, 300);")
                self.assert_answered(outcome)
                self.assertGreater(self.took, 0.3)

    def test_an_answer_that_never_ends_is_no_answer(self):
        outcome, seen = self.run_one("process.stdout.write(result.slice(0, result.lastIndexOf('__PADIEM'))); process.exit();")
        self.assertEqual((outcome.termination, outcome.exit_code, outcome.output), ("no_reply", None, b""))
        self.assertIn(phases.CLIENT_EXIT, [name for name, _ in seen])

    def test_a_journal_that_fails_changes_nothing(self):
        def broken(name, **fields):
            raise OSError("the journal is gone")

        outcome, _ = self.run_one(observer=broken)
        self.assert_answered(outcome)

    def test_a_client_in_which_the_words_cannot_be_set_up_runs_as_before(self):
        self.enterContext(_no_ws_in_client())
        outcome, seen = self.run_one(ws=False)
        self.assert_answered(outcome)
        self.assertEqual([name for name, _ in seen],
                         [phases.SPAWN, phases.CLIENT_UP, phases.REPLY, phases.CLIENT_EXIT])

    def test_the_words_themselves_carry_nothing_of_the_command(self):
        with tempfile.TemporaryDirectory() as folder:
            script = PRIVATE + "' + $PID __PADIEM_PID__" + "0" * 16 + "= " + TAG
            argv = with_marks(["node", "-e", "require(process.argv[1]);", _client(Path(folder)), "--id", "node//pc",
                               "--url", "x", "--run", script], "node//pc", "0" * 16)
            done = subprocess.run(argv, capture_output=True, timeout=30)
        said = done.stderr.decode().split("\n")
        self.assertEqual(said.pop(), "")
        self.assertEqual({word.removeprefix("\x00PADIEM_CLIENT:") for word in said}, set(CLIENT_STEPS))
        self.assertNotIn(b"PADIEM_CLIENT", done.stdout)


class _no_ws_in_client:
    """The stand-in client carries its connection itself: there is no ``ws`` module to look at."""

    def __enter__(self):
        global _CLIENT
        self.before = _CLIENT
        inline = _WS.replace("module.exports = ", "const Inline = ").strip()
        _CLIENT = inline + _CLIENT.replace("require('ws')", "Inline")

    def __exit__(self, *exc):
        global _CLIENT
        _CLIENT = self.before


if __name__ == "__main__":
    unittest.main()
