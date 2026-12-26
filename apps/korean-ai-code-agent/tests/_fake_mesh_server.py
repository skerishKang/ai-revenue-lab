"""A MeshCentral control server and its PCs, small enough to break on purpose.

It speaks what the command lane speaks (TLS, the operator header, ``runcommands`` and its reply, the
agent's live console text, ``ping``) as release 1.3.1 does: one command per PC at a time, a second one
answered with "already busy" on the console and dropped, the whole answer sent once when the PC's
PowerShell has ended. A PC here runs nothing; it prints what the wrapper would have printed.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from pathlib import Path

USER, PASSWORD = "fixture-operator", "fixture-word"
_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_PID = re.compile(r"(__PADIEM_PID__[0-9a-f]{16}=)' \+ \$PID")
_TAG = re.compile(r"dsp_[0-9a-f]{16,64}:[0-9a-f]{32}")
_SAYS = re.compile(r"fixture-says-([a-z0-9-]+)")


def certificate(folder: Path) -> tuple[str, str]:
    """A throw-away certificate for the loopback address, made on the spot."""
    key, cert = folder / "key.pem", folder / "cert.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                    "-keyout", str(key), "-out", str(cert), "-subj", "/CN=localhost", "-days", "2"],
                   check=True, capture_output=True)
    return str(cert), str(key)


class _Session:
    """One signed-in control connection."""

    def __init__(self, server: "FakeMeshServer", sock: ssl.SSLSocket) -> None:
        self.server, self.sock = server, sock
        self.lock = threading.Lock()

    def say(self, message: dict) -> None:
        data = json.dumps(message, separators=(",", ":")).encode()
        size = len(data)
        head = b"\x81" + (bytes([size]) if size < 126 else b"\x7e" + size.to_bytes(2, "big") if size < 65536
                          else b"\x7f" + size.to_bytes(8, "big"))
        try:
            with self.lock:
                self.sock.sendall(head + data)
        except OSError:
            pass

    def cut(self) -> None:
        for step in (lambda: self.sock.shutdown(socket.SHUT_RDWR), self.sock.close):
            try:
                step()
            except OSError:
                pass


class FakeMeshServer:
    """``shell``, ``work`` and ``leave`` are how long a PC's PowerShell takes to start, run and end."""

    def __init__(self, *, port: int = 0, shell: float = 0.0, work: float = 0.0, leave: float = 0.0) -> None:
        self.shell, self.work, self.leave = shell, work, leave
        self.slow: dict[str, float] = {}         # a PC's own time for the work
        self.ran: list[tuple[str, str]] = []     # (PC, what the command says), one entry per run
        self.busy: set[str] = set()
        self.refused: list[str] = []             # PCs that dropped a second command
        self.logins = 0
        self.sessions: list[_Session] = []
        self.password = PASSWORD
        self.answers = True                      # False: accepts everything and says nothing
        self.on_command = None                   # called with (session, frame); True = nothing more is done
        self.shape = lambda text: text           # what becomes of a whole answer on its way
        self._lock = threading.Lock()
        self._folder = tempfile.TemporaryDirectory(prefix="fake-mesh-")
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._context.load_cert_chain(*certificate(Path(self._folder.name)))
        self._listen(port)

    # -- the listening side ------------------------------------------------------------------

    def _listen(self, port: int) -> None:
        self._listener = socket.create_server(("127.0.0.1", port), reuse_port=False)
        self.port = self._listener.getsockname()[1]
        self.url = "wss://127.0.0.1:%d" % self.port
        self.open = True
        threading.Thread(target=self._accept, args=(self._listener,), daemon=True).start()

    def _accept(self, listener: socket.socket) -> None:
        while True:
            try:
                raw, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(raw,), daemon=True).start()

    def stop(self) -> None:
        """The server goes away: every connection is cut and nobody listens."""
        self.open = False
        try:
            self._listener.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._listener.close()
        for session in list(self.sessions):
            session.cut()

    def restart(self) -> None:
        self.stop()
        self._listen(self.port)

    def close(self) -> None:
        self.stop()
        self._folder.cleanup()

    # -- one connection ----------------------------------------------------------------------

    def _serve(self, raw: socket.socket) -> None:
        raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            sock = self._context.wrap_socket(raw, server_side=True)
            head = b""
            while b"\r\n\r\n" not in head:
                piece = sock.recv(4096)
                if not piece:
                    return
                head += piece
        except OSError:
            return
        text, _, rest = head.partition(b"\r\n\r\n")
        headers = dict((line.split(": ", 1) + [""])[:2] for line in text.decode("latin-1").split("\r\n")[1:])
        headers = {name.lower(): value for name, value in headers.items()}
        accept = base64.b64encode(hashlib.sha1((headers["sec-websocket-key"] + _GUID).encode()).digest()).decode()
        sock.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      "Sec-WebSocket-Accept: " + accept + "\r\n\r\n").encode())
        session = _Session(self, sock)
        given = [base64.b64decode(part).decode() for part in headers.get("x-meshauth", "").split(",") if part]
        self.logins += 1
        if given[:2] != [USER, self.password]:
            session.say({"action": "close", "cause": "noauth", "msg": "noauth"})
            session.cut()
            return
        self.sessions.append(session)
        if self.answers:
            session.say({"action": "serverinfo", "serverinfo": {"domain": ""}})
            session.say({"action": "userinfo", "userinfo": {"_id": "user//" + USER}})
        try:
            for message in self._messages(sock, rest):
                self._heard(session, json.loads(message))
        except (OSError, ValueError):
            pass
        finally:
            if session in self.sessions:
                self.sessions.remove(session)
            session.cut()

    @staticmethod
    def _messages(sock: ssl.SSLSocket, data: bytes):
        def take(count: int) -> bytes:
            nonlocal data
            while len(data) < count:
                piece = sock.recv(65536)
                if not piece:
                    raise OSError("closed")
                data += piece
            taken, data = data[:count], data[count:]
            return taken

        while True:
            first, size = take(2)
            size &= 0x7F
            if size == 126:
                size = int.from_bytes(take(2), "big")
            elif size == 127:
                size = int.from_bytes(take(8), "big")
            mask, body = take(4), take(size)
            if first & 0x0F == 0x8:
                return
            key = int.from_bytes((mask * (size // 4 + 1))[:size], "big")
            plain = (int.from_bytes(body, "big") ^ key).to_bytes(size, "big")
            if first & 0x0F == 0x1:
                yield plain.decode("utf-8")

    def _heard(self, session: _Session, frame: dict) -> None:
        if not self.answers:
            return
        if frame.get("action") == "ping":
            session.say({"action": "pong"})
        elif frame.get("action") == "runcommands":
            if self.on_command is not None and self.on_command(session, frame):
                return
            for node in frame["nodeids"]:
                node = node if "/" in node else "node//" + node
                threading.Thread(target=self._run, args=(session, node, frame), daemon=True).start()

    # -- one PC ------------------------------------------------------------------------------

    def _console(self, node: str, text: str) -> None:
        for session in list(self.sessions):
            session.say({"action": "msg", "type": "console", "nodeid": node, "value": text})

    def _run(self, session: _Session, node: str, frame: dict) -> None:
        with self._lock:
            if node in self.busy:
                self.refused.append(node)
                busy = True
            else:
                self.busy.add(node)
                busy = False
        if busy:
            self._console(node, "Run commands can't execute, already busy.")
            return
        script = frame["cmds"]
        says = (_SAYS.search(script) or [None, ""])[1]
        self.ran.append((node, says))
        try:
            time.sleep(self.shell)
            answer = ""
            pid = _PID.search(script)
            if pid:
                answer += pid[1] + "4242\r\n"
                self._console(node, answer)
            time.sleep(self.slow.get(node, self.work))
            body = base64.b64encode(says.encode()).decode()
            last = "PADIEM_B64=" + _TAG.search(script)[0] + ":" + body + "\r\n__PADIEM_EXIT__0\r\n"
            self._console(node, last)
            time.sleep(self.leave)
        finally:
            with self._lock:
                self.busy.discard(node)
        session.say({"action": "msg", "type": "runcommands", "result": self.shape(answer + last),
                     "responseid": frame["responseid"], "nodeid": node})
