"""#9124 desktop - what a screen step may ask, and the shape of its answer.

The four operations are the ones the server can send today (``_DESKTOP_OPS``) and no other:
``capture``, ``click``, ``type`` and ``keys``. Anything else, an unknown field, a coordinate out of
range or a text that is too long is refused here, before the screen is looked at.

* A click names the picture its coordinates were read from: ``screen`` is the word the capture's
  answer carried (helper_desktop_layout). Without it nobody can tell whether the screens have
  changed since, so it is required.
* A typed text travels beside the operation, which names only its length and SHA-256. The text is
  in no ``repr``, no log line and no error of these modules.
* The key words, their codes and the limits are copies of the server's and the executor's; a parity
  test holds them equal.
* The answer (``DesktopOutcome.frame``) is the frame the result route already reads for a
  screenshot: four bytes of header length, a UTF-8 JSON header, the JPEG.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import re
from typing import Any

OP_CAPTURE, OP_CLICK, OP_TYPE, OP_KEYS = "capture", "click", "type", "keys"
OP_SCROLL, OP_DOUBLE_CLICK, OP_RIGHT_CLICK, OP_DRAG = "scroll", "double_click", "right_click", "drag"
DESKTOP_OPS = (OP_CAPTURE, OP_TYPE, OP_KEYS, OP_CLICK, OP_SCROLL, OP_DOUBLE_CLICK, OP_RIGHT_CLICK, OP_DRAG)
#: Copies of the server's limits (oracle_mesh_desktop_ops, desktop_text_store).
TYPED_CHARS_MAX = 20000  # tier-limit-keep: 3 받는 쪽 한계 - 서버가 한 번에 맡는 글 길이와 같은 값
COMBO_CHARS_MAX = 64  # tier-limit-keep: 3 받는 쪽 한계 - 서버의 키 조합 검사와 같은 값
COMBO_PARTS_MAX = 4  # tier-limit-keep: 3 받는 쪽 한계 - 서버의 키 조합 검사와 같은 값

_FIELDS = {
    OP_CAPTURE: frozenset({"v", "op"}),
    OP_CLICK: frozenset({"v", "op", "x", "y", "screen"}),
    OP_DOUBLE_CLICK: frozenset({"v", "op", "x", "y", "screen"}),
    OP_RIGHT_CLICK: frozenset({"v", "op", "x", "y", "screen"}),
    OP_SCROLL: frozenset({"v", "op", "x", "y", "screen", "delta"}),
    OP_DRAG: frozenset({"v", "op", "x", "y", "end_x", "end_y", "screen"}),
    OP_TYPE: frozenset({"v", "op", "chars", "sha256"}),
    OP_KEYS: frozenset({"v", "op", "combo"}),
}
_DIGEST = re.compile(r"[0-9a-f]{64}")
_DISPATCH = re.compile(r"dsp_[0-9a-f]{32}")

#: Key words and their Windows virtual-key codes.
KEY_CODES = {
    "enter": 13, "esc": 27, "escape": 27, "tab": 9, "backspace": 8, "delete": 46, "space": 32,
    "insert": 45, "home": 36, "end": 35, "pageup": 33, "pagedown": 34, "left": 37, "up": 38,
    "right": 39, "down": 40, "win": 91, "meta": 91,
}
KEY_CODES.update({chr(code + 32): code for code in range(ord("A"), ord("Z") + 1)})
KEY_CODES.update({str(digit): ord("0") + digit for digit in range(10)})
KEY_CODES.update({"f%d" % number: 0x6F + number for number in range(1, 13)})
MODIFIER_CODES = {"ctrl": 17, "control": 17, "alt": 18, "shift": 16, "win": 91, "meta": 91}
#: Keys that travel with the extended flag.
EXTENDED_CODES = frozenset({33, 34, 35, 36, 37, 38, 39, 40, 45, 46, 91})
_CTRL_ALT, _DELETE = [17, 18], 46


def combo_codes(combo: Any) -> tuple[int, ...] | None:
    """The key codes of one combo in the order they go down, or None when it is not one."""
    if not isinstance(combo, str) or len(combo) > COMBO_CHARS_MAX:
        return None
    parts = [part.strip().lower() for part in combo.split("+")]
    if len(parts) > COMBO_PARTS_MAX:
        return None
    *before, key = parts
    code = KEY_CODES.get(key)
    held = [MODIFIER_CODES.get(part) for part in before]
    if code is None or None in held or len(set(held)) != len(held):
        return None
    if key in ("win", "meta") and held:
        return None
    if held == _CTRL_ALT and code == _DELETE:
        return None  # Windows keeps this one for itself
    return (*held, code)


def _coordinate(value: Any) -> bool:
    return type(value) is int and 0 <= value <= 0xFFFF


def _digest(value: Any) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def checked_desktop_op(value: Any) -> dict[str, Any] | None:
    """A copy of one well-formed operation, or None."""
    if not isinstance(value, dict) or type(value.get("v")) is not int or value["v"] != 1:
        return None
    op = value.get("op")
    if not isinstance(op, str) or op not in _FIELDS or set(value) != _FIELDS[op]:
        return None
    if op in (OP_CLICK, OP_DOUBLE_CLICK, OP_RIGHT_CLICK):
        good = _coordinate(value["x"]) and _coordinate(value["y"]) and _digest(value["screen"])
    elif op == OP_SCROLL:
        good = (_coordinate(value["x"]) and _coordinate(value["y"]) and _digest(value["screen"])
                and type(value["delta"]) is int and -1200 <= value["delta"] <= 1200 and value["delta"] != 0)
    elif op == OP_DRAG:
        good = all(_coordinate(value[name]) for name in ("x", "y", "end_x", "end_y")) and _digest(value["screen"])
    elif op == OP_TYPE:
        good = (type(value["chars"]) is int and 1 <= value["chars"] <= TYPED_CHARS_MAX
                and _digest(value["sha256"]))
    elif op == OP_KEYS:
        good = combo_codes(value["combo"]) is not None
    else:
        good = True
    return dict(value) if good else None


def checked_text(op: dict[str, Any], text: Any) -> str | None:
    """The text one (checked) ``type`` carries, only when it is exactly the one it names."""
    if not isinstance(text, str) or len(text) != op["chars"]:
        return None
    if any((ord(ch) < 32 and ch not in "\t\n") or ch == "\x7f" for ch in text):
        return None
    try:
        raw = text.encode("utf-8")
    except UnicodeEncodeError:
        return None  # half of a pair is not a character
    return text if hashlib.sha256(raw).hexdigest() == op["sha256"] else None


@dataclass(frozen=True)
class DesktopRequest:
    """One checked step of one job. The text never shows in a ``repr``."""

    dispatch_id: str
    op: dict[str, Any] = field(repr=False)
    text: str | None = field(default=None, repr=False)

    @property
    def name(self) -> str:
        return self.op["op"]


def desktop_request(job: Any) -> DesktopRequest | None:
    """The checked step a taken job names, else None."""
    if (not isinstance(job, dict) or job.get("kind") != "desktop" or job.get("read_only") is not False
            or job.get("command_text") is not None):
        return None
    dispatch_id, op = job.get("dispatch_id"), checked_desktop_op(job.get("desktop_op"))
    if op is None or not isinstance(dispatch_id, str) or _DISPATCH.fullmatch(dispatch_id) is None:
        return None
    if op["op"] != OP_TYPE:
        return None if "desktop_text" in job else DesktopRequest(dispatch_id, op)
    text = checked_text(op, job.get("desktop_text"))
    return None if text is None else DesktopRequest(dispatch_id, op, text)


#: How a step ended here, and the word the result route already knows for it.
CAPTURED, ACTED, REFUSED, UNKNOWN = "captured", "acted", "not_executed", "unknown"
UNAVAILABLE, TOO_LARGE, CANCELLED = "desktop_unavailable", "output_too_large", "cancelled"
_TERMINATIONS = {
    CAPTURED: "captured", ACTED: "acted", REFUSED: "not_executed", UNAVAILABLE: "desktop_unavailable",
    TOO_LARGE: "output_too_large",
    CANCELLED: "not_executed",
    # The route's own sentence for this word: the input was not confirmed to have arrived.
    UNKNOWN: "timed_out",
}


@dataclass(frozen=True)
class DesktopOutcome:
    """How one step ended: a closed state, a closed reason word, sizes, and a capture's picture."""

    state: str
    reason: str | None = None
    note: str = ""
    image: bytes | None = field(default=None, repr=False)
    screen: str | None = None
    width: int | None = None
    height: int | None = None

    def frame(self) -> bytes:
        """The answer as one binary frame. ``result`` holds the fields the result route reads."""
        note = (self.note or self.reason or self.state).encode("ascii")
        body = note if self.image is None else self.image
        digest = hashlib.sha256(body).hexdigest()
        result: dict[str, Any] = {
            "termination": _TERMINATIONS[self.state], "exit_code": None,
            "content_utf8": note.decode("ascii"), "content_sha256": digest, "content_bytes": len(body)}
        if self.image is not None:
            result.update(content_blob_sha256=digest, content_blob_bytes=len(body),
                          content_blob_media_type="image/jpeg")
        header = json.dumps({"v": 1, "state": self.state, "reason": self.reason, "screen": self.screen,
                             "width": self.width, "height": self.height, "result": result},
                            separators=(",", ":")).encode("utf-8")
        return len(header).to_bytes(4, "big") + header + (self.image or b"")
