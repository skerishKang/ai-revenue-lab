"""A client is ended the moment the whole answer is here, and the PC is free for the next command.

The real port and the real "node" talk over a real TLS connection to the fake mesh server, which keeps
one command per PC and drops a second one as "already busy". The client here never ends by itself,
so every run that returns was ended by the port.
"""
from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from _fake_mesh_server import PASSWORD, USER, FakeMeshServer
from kagent import local_agent_mesh_command_phases as phases
from kagent.local_agent_meshcentral_command_port import MeshCentralCliCommandPort

#: As much of the "ws" package as the client below uses.
_WS = r"""
const { EventEmitter } = require('node:events'), tls = require('node:tls'), crypto = require('node:crypto');
module.exports = class extends EventEmitter {
    constructor(url, options) {
        super();
        const at = new URL(url);
        let data = Buffer.alloc(0), open = false;
        this.socket = tls.connect({host: at.hostname, port: at.port, rejectUnauthorized: false}, () => this.socket.write(
            'GET / HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: '
            + crypto.randomBytes(16).toString('base64') + '\r\nx-meshauth: ' + options.headers['x-meshauth'] + '\r\n\r\n'));
        this.socket.on('data', (more) => {
            data = Buffer.concat([data, more]);
            if (!open) {
                const end = data.indexOf('\r\n\r\n');
                if (end < 0) return;
                open = true;
                data = data.subarray(end + 4);
                this.emit('open');
            }
            while (data.length > 1) {
                let size = data[1], from = 2;
                if (size === 126) { if (data.length < 4) return; size = data.readUInt16BE(2); from = 4; }
                if (data.length < from + size) return;
                const body = data.subarray(from, from + size);
                data = data.subarray(from + size);
                this.emit('message', body);
            }
        });
    }
    send(text) {
        const body = Buffer.from(text), head = Buffer.alloc(14);
        head[0] = 0x81; head[1] = 0xff;
        head.writeBigUInt64BE(BigInt(body.length), 2);
        this.socket.write(Buffer.concat([head, body]));
    }
};
"""
_CLIENT = r"""
const of = (name) => process.argv[process.argv.indexOf(name) + 1];
const b64 = (text) => Buffer.from(text).toString('base64');
const ws = new (require('ws'))(of('--url'), {headers: {'x-meshauth': b64(of('--loginuser')) + ',' + b64(of('--loginpass'))}});
ws.on('open', () => ws.send(JSON.stringify({action: 'runcommands', nodeids: [of('--id')], type: 2, cmds: of('--run'), responseid: 'mine', runAsUser: 0, reply: true})));
ws.on('message', (raw) => {
    const data = JSON.parse(raw);
    if (data.type === 'runcommands' && data.responseid === 'mine') console.log(data.result);
});
setInterval(() => {}, 1000);
"""


@unittest.skipIf(sys.platform == "win32" or not shutil.which("node") or not shutil.which("openssl"),
                 "POSIX pipes, node and openssl")
class EndedAtOnce(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        package = Path(folder.name) / "node_modules" / "ws"
        package.mkdir(parents=True)
        (package / "index.js").write_text(_WS, encoding="utf-8")
        client = Path(folder.name) / "meshctrl.js"
        client.write_text(_CLIENT, encoding="utf-8")
        self.server = FakeMeshServer(leave=0.1)
        self.addCleanup(self.server.close)
        self.children = []

        def popen(argv, **kwargs):
            self.children.append(subprocess.Popen(argv, **kwargs))
            self.addCleanup(self.children[-1].kill)
            return self.children[-1]

        self.port = MeshCentralCliCommandPort(
            command_runner=lambda *a, **k: None, meshctrl_js=str(client), login_user=USER,
            password_provider=lambda: PASSWORD, url=self.server.url, popen_factory=popen)

    def run_one(self, says: str, node: str = "node//pc"):
        seen = []
        outcome = self.port.run_command(
            node_ref=node, command="fixture-says-" + says, dispatch_id="dsp_" + secrets.token_hex(16),
            phase_observer=lambda name, **fields: seen.append(name))
        self.assertEqual((outcome.termination, outcome.exit_code, outcome.output), ("exited", 0, says.encode()))
        return seen

    def test_the_same_pc_takes_the_next_command_right_away(self):
        for says in ("one", "two", "three", "four", "five"):
            started = time.monotonic()
            seen = self.run_one(says)
            # The PC was free already when the answer came: its PowerShell ends before the answer is sent.
            self.assertEqual(self.server.busy, set())
            self.assertGreaterEqual(time.monotonic() - started, self.server.leave)
            self.assertEqual(seen[-3:], [phases.PC_ANSWER, phases.CLIENT_EXIT, phases.REPLY])
        self.assertEqual([says for _, says in self.server.ran], ["one", "two", "three", "four", "five"])
        self.assertEqual(self.server.refused, [])

    def test_nothing_of_a_client_is_left_when_the_answer_is_returned(self):
        for says in ("one", "two", "three"):
            self.run_one(says)
            child = self.children[-1]
            self.assertEqual(child.returncode, -9)
            self.assertTrue(all(pipe.closed for pipe in (child.stdin, child.stdout, child.stderr)))
            with self.assertRaises(ProcessLookupError):
                os.kill(child.pid, 0)
        self.assertEqual(len(self.children), 3)
        deadline = time.monotonic() + 10
        while self.server.sessions:
            self.assertLess(time.monotonic(), deadline, "the server still holds a connection")
            time.sleep(0.01)


if __name__ == "__main__":
    unittest.main()
