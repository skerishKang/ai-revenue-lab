"""#9124 step 7 - helper 0.4 knocks at its own door with the per-PC key.

The door is #9520's ``POST /api/pc/helper/connect`` on the dedicated direct-door host
(#9299). This module is the helper's side of that door and nothing behind it: no job
table and no command (steps 5 and 6 of the design,
docs/architecture/PADIEM_PC_HELPER_DIRECT_9124.md).

* **Not wired yet.** Nothing in the helper starts this: ``user_helper_service.main`` is
  unchanged (its command line is pinned by the #7564 contract) and never imports this
  module, so the helper behaves byte for byte as before. ``start_helper_door`` is the one
  call helper 0.4 will make once the way it is switched on is decided (design, section 5).
* **Nothing new is invented.** The key is #9480's per-PC Ed25519 key. The signed text is
  #9520's connect context: domain, POST, path, Unix time, nonce and body SHA-256 joined
  by newlines with no trailing one. The names below are copies of the server's; a
  parity test holds them equal.
* **Every request is new.** A fresh 16-byte nonce and the current time on every attempt,
  retries included. A request that may have reached the door is never sent again.
* **Quiet.** The door gives every refusal the same 404 on purpose, and an unknown path
  - the door switched off - answers the same. The client does not guess why, shows
  nothing to the user and writes one short line when its state changes: never a key, a
  signature, a nonce, a token or a whole PC identity. The PC is named only by the last
  six characters the door itself returns.
* **Paced by the door's own budget** (#9520, copied below). Refused or unreachable:
  wait one failure window divided by the failure limit (60 s), doubling up to one
  failure window (600 s), plus a spread of up to one first wait so PCs that failed
  together do not return together. Connected: confirm again after one failure window.
  Told to wait (429): the door's Retry-After, never less than the current wait and
  never more than one window. One request at a time. A refused helper therefore stays
  far below ten failures in ten minutes per source, and a connected one far below six
  connects a minute per PC.
* **Back soon after a server that was there.** When a connected helper's ask for work is not
  answered (no connection, a timeout, a 5xx), the ask itself is sent again: at once, then after
  ``SHORT_WAITS``, each a little longer by chance. These tries stand inside the pause above and
  never move its end, so no outage lasts longer than without them. It is the ask and not a knock:
  it proves the same key, a success is already a held ask, and the connect door's six a minute
  are left alone. A refusal or a 429 gets none of this; an unanswered request is not one of the
  failures the door counts, and the first refusal ends the short tries.
* **The clock is the door's.** A PC clock more than two minutes off would be refused
  forever. Every answer's ``Date`` header, and a success's ``server_time``, says how far
  this clock is off; the next request is signed with the door's time.
"""
from __future__ import annotations

import email.utils
import hashlib
import http.client
import json
import logging
import random
import re
import secrets
import ssl
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .enrollment_http import (
    DEFAULT_TIMEOUT_SECONDS, MAX_RESPONSE_BYTES, EnrollmentTransportError, _validate_origin,
)
from .device_key_storage import load_device_key
from .helper_device_key import DeviceKey, DeviceKeyRefused

_LOG = logging.getLogger(__name__)

#: #9520 wire names (``app.pc_device_key_wire``), copied for the EXE; a parity test holds them equal.
CONNECT_PATH = "/api/pc/helper/connect"
CONNECT_SIGNATURE_DOMAIN = "padiem-pc-device-connect:v1"
PUBLIC_KEY_HEADER = "X-Padiem-Device-Public-Key"
TIME_HEADER = "X-Padiem-Device-Time"
NONCE_HEADER = "X-Padiem-Device-Nonce"
PROOF_HEADER = "X-Padiem-Device-Proof"
#: The door's per-source failure budget (the queue's ``pc_device_key_store``), copied with
#: the queue's own classification; a parity test holds both values equal to the queue's.
DOOR_FAILURE_LIMIT = 10  # tier-limit-keep: 6 per-source authentication failures per surface, the queue's value
DOOR_FAILURE_WINDOW_SECONDS = 600  # tier-limit-keep: 6 per-source authentication failure window, the queue's value

#: Every pause below is derived from the door's budget; none is a number of its own.
FIRST_WAIT = DOOR_FAILURE_WINDOW_SECONDS / DOOR_FAILURE_LIMIT
LONGEST_WAIT = DOOR_FAILURE_WINDOW_SECONDS
RECONFIRM_AFTER = DOOR_FAILURE_WINDOW_SECONDS

#: The pauses between the short tries of a helper that was connected and hears nothing.
SHORT_WAITS = (5, 10, 20)

CONNECTED, REFUSED, THROTTLED, UNREACHABLE = "connected", "refused", "throttled", "unreachable"
_PC6 = re.compile(r"[A-Za-z0-9_.$:@+-]{1,6}")
_RETRY_AFTER = re.compile(r"[1-9][0-9]{0,9}")


def connect_message(sent_at: str, nonce: str, body_sha256: str) -> bytes:
    """What the helper signs to connect: the door's own domain and path, never a report's."""
    return "\n".join((
        CONNECT_SIGNATURE_DOMAIN, "POST", CONNECT_PATH, sent_at, nonce, body_sha256,
    )).encode("ascii")


@dataclass(frozen=True)
class DoorAnswer:
    """One HTTP answer: status, lower-case header names, body."""

    status: int
    headers: Mapping[str, str]
    body: bytes


#: ``post(path, headers, body) -> DoorAnswer``; raises when the door was not heard.
Post = Callable[[str, "dict[str, str]", bytes], DoorAnswer]


def https_post(host: str, *, context: ssl.SSLContext | None = None,
               answer_bytes: int = MAX_RESPONSE_BYTES, waits: float = 0) -> Post:
    """POST to one pinned HTTPS host on 443: verified TLS, no proxy, no redirect, bounded read.

    ``waits`` is how long the caller asked the server to hold its answer, on top of the usual time.
    """

    def post(path: str, headers: dict[str, str], body: bytes) -> DoorAnswer:
        connection = http.client.HTTPSConnection(
            host, 443, timeout=DEFAULT_TIMEOUT_SECONDS + waits, context=context or ssl.create_default_context())
        try:
            connection.request("POST", path, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read(answer_bytes + 1)
            names = {name.lower(): value for name, value in response.getheaders()}
            status = response.status
        finally:
            connection.close()
        if len(raw) > answer_bytes:
            raise OSError("door answer too large")
        return DoorAnswer(status, names, raw)

    return post


@dataclass(frozen=True)
class Knock:
    """What one connect attempt came to."""

    outcome: str
    pc: str | None = None
    retry_after: int | None = None


def _json(body: bytes) -> Any:
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


def _retry_after(value: Any) -> int | None:
    if isinstance(value, str) and _RETRY_AFTER.fullmatch(value.strip()):
        return int(value.strip())
    return None


class HelperDoorClient:
    """Knock, read the answer, decide the pause. One request at a time."""

    def __init__(self, *, key: DeviceKey, post: Post, clock: Callable[[], float] = time.time,
                 spread: Callable[[], float] = random.random,
                 elapsed: Callable[[], float] = time.monotonic) -> None:
        self._key = key
        self._post = post
        self._clock = clock
        self._spread = spread
        self._offset = 0
        self._wait = 0.0
        self._elapsed = elapsed
        self._tries = 0
        #: When the usual pause that began with the silence ends; None while the server answers.
        self._due: float | None = None
        #: Whether that pause is the one before a knock (nothing was heard), not the one between two asks.
        self._silent = False
        self.state = "starting"
        self.pc: str | None = None

    def _now(self) -> int:
        return int(self._clock()) + self._offset

    def now(self) -> int:
        """Unix seconds on the door's clock: this PC's clock plus what the door taught it."""
        return self._now()

    def learn(self, answer: DoorAnswer, server_time: Any = None) -> None:
        """Take the door's time from another answer on the same host (the jobs door, step six)."""
        self._learn_clock(answer)
        if type(server_time) is int and server_time > 0:
            self._offset = server_time - int(self._clock())

    def request(self) -> tuple[dict[str, str], bytes]:
        """One freshly signed request: new time, new nonce, the key's own PC."""
        body = json.dumps({"node": self._key.node}, separators=(",", ":")).encode("utf-8")
        sent_at = str(self._now())
        nonce = secrets.token_hex(16)
        message = connect_message(sent_at, nonce, hashlib.sha256(body).hexdigest())
        return {
            PUBLIC_KEY_HEADER: self._key.public_hex,
            TIME_HEADER: sent_at,
            NONCE_HEADER: nonce,
            PROOF_HEADER: self._key.sign(message).hex(),
            "Content-Type": "application/json",
        }, body

    def _learn_clock(self, answer: DoorAnswer) -> None:
        stamp = answer.headers.get("date")
        if not isinstance(stamp, str):
            return
        try:
            moment = email.utils.parsedate_to_datetime(stamp)
        except (TypeError, ValueError, IndexError):
            return
        if moment is None or moment.tzinfo is None:
            return
        self._offset = int(moment.timestamp()) - int(self._clock())

    def _read(self, answer: DoorAnswer) -> Knock:
        if answer.status == 429:
            return Knock(THROTTLED, retry_after=_retry_after(answer.headers.get("retry-after")))
        if answer.status >= 500:
            return Knock(UNREACHABLE)
        if answer.status != 200:
            return Knock(REFUSED)
        payload = _json(answer.body)
        if (type(payload) is not dict or payload.get("ok") is not True
                or payload.get("connected") is not True or not isinstance(payload.get("pc"), str)
                or _PC6.fullmatch(payload["pc"]) is None or type(payload.get("server_time")) is not int):
            return Knock(REFUSED)
        self._offset = payload["server_time"] - int(self._clock())
        return Knock(CONNECTED, pc=payload["pc"])

    def knock(self) -> Knock:
        """Send one signed connect and say what it came to. Never raises for the door."""
        headers, body = self.request()
        try:
            answer = self._post(CONNECT_PATH, headers, body)
        except Exception:
            return Knock(UNREACHABLE)
        if not isinstance(answer, DoorAnswer):
            return Knock(UNREACHABLE)
        self._learn_clock(answer)
        return self._read(answer)

    def next_wait(self, knock: Knock) -> float:
        """The pause before the next knock, from the door's own budget."""
        if knock.outcome == CONNECTED:
            self._wait = 0.0
            return RECONFIRM_AFTER + self._spread() * FIRST_WAIT
        if not self._wait:
            self._wait = FIRST_WAIT
        else:
            doubled = self._wait * 2
            self._wait = doubled if doubled < LONGEST_WAIT else LONGEST_WAIT
        pause = self._wait + self._spread() * FIRST_WAIT
        if knock.outcome == THROTTLED and knock.retry_after is not None:
            pause = max(pause, min(knock.retry_after, LONGEST_WAIT))
        return pause

    def heard(self) -> None:
        """The server gave this helper's ask its usual answer: the next silence starts from the beginning."""
        self._tries, self._due, self._silent, self._wait = 0, None, False, 0.0

    def let_go(self, usual: float) -> float:
        """The pause after an ask that a server about to stop let go: short, never past the usual one."""
        now = self._elapsed()
        if self._due is None or now >= self._due:
            self._due, self._silent = now + usual, False
        return self._next_try(now)[0]

    def lost(self) -> tuple[float, bool]:
        """An ask of a connected helper was not answered: (pause, ask again); False means knock, as ever."""
        now, first = self._elapsed(), self._due is None
        if not self._silent and (first or now >= self._due):
            self._due, self._silent = now + FIRST_WAIT + self._spread() * FIRST_WAIT, True
        if first:
            # Most often only this connection is gone (the PC slept, its network changed).
            return 0.0, True
        pause, again = self._next_try(now)
        # The knock that ends the short tries is the ladder's second step, as it always was.
        self._wait = 0.0 if again else FIRST_WAIT
        return pause, again

    def _next_try(self, now: float) -> tuple[float, bool]:
        """(pause, whether to go on asking): a short one while one fits, else what is left of the usual one."""
        left = max(0.0, self._due - now)
        if self._tries < len(SHORT_WAITS):
            short = SHORT_WAITS[self._tries] * (1 + self._spread() / 2)
            if short < left:
                self._tries += 1
                return short, True
        return left, not self._silent

    def _note(self, knock: Knock, pause: float) -> None:
        state = knock.outcome
        if state == self.state and knock.pc == self.pc:
            return
        self.state, self.pc = state, knock.pc
        if state == CONNECTED:
            _LOG.info("helper_door state=connected pc=%s", knock.pc)
        else:
            _LOG.info("helper_door state=waiting reason=%s next=%ds", state, int(pause))

    def run(self, stop: threading.Event, *, wait: Callable[[float], bool] | None = None) -> None:
        """Knock until told to stop. ``wait(seconds)`` returns True when it is time to stop."""
        pause_for = wait or stop.wait
        while not stop.is_set():
            knock = self.knock()
            pause = self.next_wait(knock)
            self._note(knock, pause)
            if pause_for(pause):
                return


class HelperDoor:
    """The running door client of one helper process."""

    def __init__(self, client: HelperDoorClient, thread: threading.Thread, stop: threading.Event) -> None:
        self.client = client
        self._thread = thread
        self._stop = stop

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(DEFAULT_TIMEOUT_SECONDS)


def start_helper_door(*, origin: str | None, key_file: str | None,
                      load_key: Callable[[str | None], DeviceKey] = load_device_key,
                      post_factory: Callable[[str], Post] = https_post) -> HelperDoor | None:
    """Start knocking when this helper was told where its door is; otherwise nothing.

    A bad origin, a missing or untrusted key file, or no signing library leaves the
    helper exactly as it is, with one short line saying the door stays off.
    """
    try:
        host, _ = _validate_origin(origin)
    except EnrollmentTransportError:
        _LOG.info("helper_door state=off reason=origin_invalid")
        return None
    try:
        key = load_key(key_file)
    except DeviceKeyRefused as refused:
        _LOG.info("helper_door state=off reason=%s", refused.code)
        return None
    client = HelperDoorClient(key=key, post=post_factory(host))
    stop = threading.Event()
    thread = threading.Thread(target=client.run, args=(stop,), name="padiem-helper-door", daemon=True)
    thread.start()
    return HelperDoor(client, thread, stop)
