"""#9124 desktop: only the server's four operations, with values in range, get past the wire check."""
from __future__ import annotations

import ast
import hashlib
import itertools
import json
from pathlib import Path
import re

import pytest

from claw_connect import helper_desktop_wire as wire
from claw_connect.helper_desktop_wire import DesktopOutcome, checked_desktop_op, desktop_request

APPS = Path(__file__).resolve().parents[2]
SERVER = APPS / "padiem-chat/app/oracle_mesh_desktop_ops.py"
EXECUTOR = APPS / "korean-ai-code-agent/src/kagent/local_agent_meshcentral_desktop_port.py"
SCREEN, DISPATCH = "a" * 64, "dsp_" + "0" * 32
CLICK = {"v": 1, "op": "click", "x": 0, "y": 65535, "screen": SCREEN}
DOUBLE = {**CLICK, "op": "double_click"}
RIGHT = {**CLICK, "op": "right_click"}
KEYS = {"v": 1, "op": "keys", "combo": "ctrl+s"}


def _type(text):
    return {"v": 1, "op": "type", "chars": len(text), "sha256": hashlib.sha256(text.encode()).hexdigest()}


def _job(op, **more):
    return {"kind": "desktop", "read_only": False, "command_text": None, "dispatch_id": DISPATCH,
            "desktop_op": op, **more}


def _pick(path, *names):
    """The named definitions of a server file, without importing that server."""
    def named(node):
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            return node.name
        return next((n.id for n in ast.walk(node) if isinstance(n, ast.Name)), None)

    body = [node for node in ast.parse(path.read_text(encoding="utf-8")).body if named(node) in names]
    space = {"re": re, "Any": object}
    exec(compile(ast.Module(body, []), str(path), "exec"), space)  # noqa: S102 - this repository's own file
    return space


def test_the_operations_pass_as_they_are():
    for op in ({"v": 1, "op": "capture"}, CLICK, DOUBLE, RIGHT, KEYS, _type("가")):
        assert checked_desktop_op(op) == op


@pytest.mark.parametrize("op", [
    None, [], "desktop:capture", {}, {"op": "capture"}, {"v": True, "op": "capture"}, {"v": 2, "op": "capture"},
    {"v": 1, "op": "capture", "monitor": 1}, {"v": 1, "op": ["capture"]},
    *({"v": 1, "op": op} for op in ("drag", "scroll", "CAPTURE", "")),
    *({**CLICK, **change} for change in (
        {"x": -1}, {"y": 65536}, {"x": 1.0}, {"x": "1"}, {"x": True}, {"screen": None}, {"screen": "a" * 63},
        {"button": "right"})),
    {key: value for key, value in CLICK.items() if key != "screen"},
    *({**KEYS, "combo": combo} for combo in (
        "", "ctrl+", "ctrl", "a+b", "ctrl+ctrl+a", "ctrl+control+a", "ctrl+win", "ctrl+alt+delete",
        "control+ALT+del", "ctrl+alt+shift+win+a", "ctrl+한", "f13", " " * 64 + "a", None)),
    *({**_type("가"), **change} for change in (
        {"chars": 0}, {"chars": 20001}, {"sha256": "x"}, {"text": "가"})),
])
def test_anything_else_is_refused(op):
    assert checked_desktop_op(op) is None and desktop_request(_job(op)) is None


def test_the_key_words_are_the_servers_and_the_executors():
    server = _pick(SERVER, "_DESKTOP_KEY_NAMES", "_DESKTOP_KEY_MODIFIER_CODES", "_DESKTOP_RESERVED_KEY_COMBOS",
                   "_desktop_key_combo_is_valid")
    executor = _pick(EXECUTOR, "_KEY_NAMES", "_MODIFIER_KEYS", "_EXTENDED_KEYCODES", "_RESERVED_COMBOS",
                     "MeshCentralDesktopRefused", "parse_key_combo")
    assert set(wire.KEY_CODES) == server["_DESKTOP_KEY_NAMES"]
    assert wire.MODIFIER_CODES == server["_DESKTOP_KEY_MODIFIER_CODES"] == executor["_MODIFIER_KEYS"]
    assert wire.KEY_CODES == {**executor["_KEY_NAMES"], "win": 91, "meta": 91}
    assert wire.EXTENDED_CODES == executor["_EXTENDED_KEYCODES"]
    words = ["ctrl", "control", "alt", "shift", "win", "meta", "a", "Delete", "del", "f12", "enter", "", "x y"]
    tried = [glue.join(parts) for size in (1, 2, 3) for parts in itertools.product(words, repeat=size)
             for glue in ("+", " + ")] + ["ctrl+alt+shift+a", "ctrl+alt+shift+win+a", "a" + " " * 63, "a" + " " * 64]
    for combo in tried:
        mine = wire.combo_codes(combo)
        if mine is not None:
            assert server["_desktop_key_combo_is_valid"](combo), combo
            sequence = executor["parse_key_combo"](combo)
            assert [code for action, code, _ in sequence if action in (1, 5)] == list(mine), combo
        else:
            # The one place where the copy is stricter: Ctrl+Alt+Delete in the other order.
            stricter = combo.lower().replace(" ", "") in ("alt+ctrl+delete", "alt+control+delete")
            assert stricter or not server["_desktop_key_combo_is_valid"](combo), combo


def test_the_limits_and_operations_are_the_servers():
    contract = _pick(SERVER.with_name("oracle_mesh_contract.py"), "_DESKTOP_OPS")
    picture = _pick(SERVER.with_name("history_mesh_original.py"), "ORACLE_MESH_ORIGINAL_MAX_BYTES")
    text = _pick(SERVER.with_name("desktop_typed_text.py"), "MAX_TYPED_CHARS")
    store = _pick(APPS / "padiem-mesh-queue/desktop_text_store.py", "MAX_TEXT_CHARS")
    from claw_connect.helper_desktop_capture import JPEG_BYTES_MAX

    assert set(wire.DESKTOP_OPS) == set(contract["_DESKTOP_OPS"]) == set(wire._FIELDS)
    assert wire.TYPED_CHARS_MAX == text["MAX_TYPED_CHARS"] == store["MAX_TEXT_CHARS"]
    assert JPEG_BYTES_MAX == picture["ORACLE_MESH_ORIGINAL_MAX_BYTES"]


@pytest.mark.parametrize("text", ["안녕하세요 👩‍👩‍👧 é\n둘째 줄\t끝", "x!", "가" * 20000],
                         ids=["mixed", "short", "longest"])
def test_a_text_is_taken_only_as_the_one_named_and_never_shown(text):
    request = desktop_request(_job(_type(text), desktop_text=text))
    assert request.text == text and request.name == "type"
    assert text not in repr(request) and hashlib.sha256(text.encode()).hexdigest() not in repr(request)
    assert desktop_request(_job(_type(text))) is None
    assert desktop_request(_job(_type(text), desktop_text=text + "!")) is None
    assert desktop_request(_job(_type(text), desktop_text="나" * len(text))) is None


@pytest.mark.parametrize("text", ["a\r\nb", "a\x00", "a\x1b[0m", "a\x7f"])
def test_control_characters_are_refused(text):
    assert desktop_request(_job(_type(text), desktop_text=text)) is None


def test_half_of_an_emoji_and_too_long_a_text_are_refused():
    half = {"v": 1, "op": "type", "chars": 1, "sha256": "a" * 64}
    assert desktop_request(_job(half, desktop_text="\ud83d")) is None
    assert desktop_request(_job(_type("가" * 20001), desktop_text="가" * 20001)) is None


@pytest.mark.parametrize("change", [
    {"kind": "command"}, {"read_only": True}, {"read_only": None}, {"command_text": "desktop:capture"},
    {"dispatch_id": "../x"}, {"dispatch_id": None}, {"desktop_text": "가"}])
def test_a_job_of_another_shape_is_not_a_screen_step(change):
    assert desktop_request(_job({"v": 1, "op": "capture"})) is not None
    assert desktop_request({**_job({"v": 1, "op": "capture"}), **change}) is None


def _open(frame):
    size = int.from_bytes(frame[:4], "big")
    return json.loads(frame[4:4 + size]), frame[4 + size:]


def test_the_answer_is_the_frame_the_result_route_reads():
    image = b"\xff\xd8\xff-picture"
    header, body = _open(DesktopOutcome("captured", None, "captured 2x1", image, SCREEN, 2, 1).frame())
    digest = hashlib.sha256(image).hexdigest()
    assert body == image and header["screen"] == SCREEN and (header["width"], header["height"]) == (2, 1)
    assert header["result"] == {
        "termination": "captured", "exit_code": None, "content_utf8": "captured 2x1", "content_sha256": digest,
        "content_bytes": len(image), "content_blob_sha256": digest, "content_blob_bytes": len(image),
        "content_blob_media_type": "image/jpeg"}
    accepted = {"captured", "acted", "desktop_unavailable", "timed_out", "not_executed", "output_too_large"}
    assert set(wire._TERMINATIONS.values()) <= accepted
    header, body = _open(DesktopOutcome("unknown", "focus_changed").frame())
    assert body == b"" and header["result"]["termination"] == "timed_out"
    assert header["result"]["content_utf8"] == "focus_changed"
    assert header["result"]["content_sha256"] == hashlib.sha256(b"focus_changed").hexdigest()
