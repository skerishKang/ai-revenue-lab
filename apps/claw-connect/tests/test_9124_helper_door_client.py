"""#9124 step 7 - helper 0.4's connect client and its key file, on the helper's side.

The door itself is the server's (#9520) and is exercised end to end, against the real
Chat route, queue and SQLite, in apps/padiem-mesh-queue/tests/test_9124_helper_door_client_e2e.py.
Here the door is a stand-in that records what the helper sent and answers what a test
needs, so the signing, the pacing, the clock and the quiet can be pinned on any machine,
and so can the fact that today's helper never reaches the client at all. The key file is tested twice: with an in-memory stand-in for the
Windows calls everywhere, and with the real calls and real DPAPI on Windows.
"""
from __future__ import annotations

import email.utils
import hashlib
import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from claw_connect import helper_device_key as keys
from claw_connect import helper_door_client as door
from claw_connect import user_helper_service as service
from claw_connect.helper_device_key import DeviceKey, DeviceKeyRefused
from claw_connect.helper_door_client import (
    CONNECTED, REFUSED, THROTTLED, UNREACHABLE, DoorAnswer, HelperDoorClient, Knock,
)

SEED = bytes(range(1, 33))
NODE = "node//fixtureNodeAbcdef$@123456"
NOW = 1_765_000_000
USER_SID = "S-1-5-21-1111111111-2222222222-3333333333-1001"
OTHER_SID = "S-1-5-21-1111111111-2222222222-3333333333-1002"
#: A Korean account name and the profile folders a Korean Windows gives it.
KOREAN_ACCOUNT = "홍길동"
KOREAN_PROFILE = ("Users", KOREAN_ACCOUNT, "AppData", "Local")


def _key(node=NODE, seed=SEED):
    return DeviceKey(node=node, seed=seed)


class Door:
    """A stand-in door: records each request, answers from a script."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.seen: list[tuple[str, dict, bytes]] = []

    def __call__(self, path, headers, body):
        self.seen.append((path, dict(headers), body))
        answer = self.answers.pop(0) if self.answers else _answer(404)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _answer(status, body=None, **headers):
    raw = b"" if body is None else json.dumps(body).encode("utf-8")
    return DoorAnswer(status, {name.replace("_", "-"): value for name, value in headers.items()}, raw)


def _connected(pc="123456", server_time=NOW):
    return _answer(200, {"ok": True, "connected": True, "pc": pc, "server_time": server_time})


def _client(post, *, clock=lambda: NOW, spread=lambda: 0.0, key=None):
    return HelperDoorClient(key=key or _key(), post=post, clock=clock, spread=spread)


# -- what one knock is ---------------------------------------------------------------
def test_a_knock_is_signed_with_the_doors_connect_context_and_nothing_else():
    post = Door(_connected())
    assert _client(post).knock() == Knock(CONNECTED, pc="123456")
    (path, headers, body), = post.seen
    assert path == "/api/pc/helper/connect"
    assert set(headers) == {
        "X-Padiem-Device-Public-Key", "X-Padiem-Device-Time", "X-Padiem-Device-Nonce",
        "X-Padiem-Device-Proof", "Content-Type"}
    assert body == json.dumps({"node": NODE}, separators=(",", ":")).encode("utf-8")
    assert headers["X-Padiem-Device-Public-Key"] == _key().public_hex
    assert headers["X-Padiem-Device-Time"] == str(NOW)
    signed = "\n".join(("padiem-pc-device-connect:v1", "POST", "/api/pc/helper/connect",
                        str(NOW), headers["X-Padiem-Device-Nonce"],
                        hashlib.sha256(body).hexdigest())).encode("ascii")
    public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(_key().public_hex))
    public.verify(bytes.fromhex(headers["X-Padiem-Device-Proof"]), signed)
    # The report door's context is a different text: this proof is not one.
    with pytest.raises(InvalidSignature):
        public.verify(bytes.fromhex(headers["X-Padiem-Device-Proof"]),
                      signed.replace(b"device-connect", b"device-report"))


def test_every_knock_is_new_a_fresh_nonce_and_the_current_time():
    clock = {"now": NOW}
    post = Door(_answer(404), _answer(404), _connected(server_time=NOW + 300))
    client = _client(post, clock=lambda: clock["now"])
    for moment in (NOW, NOW + 61, NOW + 300):
        clock["now"] = moment
        client.knock()
    nonces = [headers["X-Padiem-Device-Nonce"] for _, headers, _ in post.seen]
    assert len(set(nonces)) == 3
    assert all(len(nonce) == 32 and int(nonce, 16) >= 0 for nonce in nonces)
    assert [headers["X-Padiem-Device-Time"] for _, headers, _ in post.seen] == [
        str(NOW), str(NOW + 61), str(NOW + 300)]


@pytest.mark.parametrize("answer", [
    _answer(404, {"ok": False, "error": {"code": "not_found"}}),
    _answer(413), _answer(400),
    _answer(200, {"ok": True, "connected": True, "pc": "1234567", "server_time": NOW}),
    _answer(200, {"ok": True, "connected": True, "pc": "123456", "server_time": str(NOW)}),
    _answer(200, {"ok": True, "pc": "123456", "server_time": NOW}),
    DoorAnswer(200, {}, b"not json"),
])
def test_every_refusal_and_every_odd_success_is_just_refused(answer):
    assert _client(Door(answer)).knock().outcome == REFUSED


@pytest.mark.parametrize("answer", [OSError("reset"), TimeoutError(), _answer(503), _answer(502), "not an answer"])
def test_a_door_that_was_not_heard_is_unreachable(answer):
    assert _client(Door(answer)).knock().outcome == UNREACHABLE


# -- the pacing ----------------------------------------------------------------------
def test_refusals_wait_one_window_over_the_limit_then_double_up_to_one_window():
    client = _client(Door())
    refused = Knock(REFUSED)
    assert [client.next_wait(refused) for _ in range(7)] == [60, 120, 240, 480, 600, 600, 600]
    # A success starts the ladder over, and a connected helper confirms once a window.
    assert client.next_wait(Knock(CONNECTED, pc="123456")) == 600
    assert client.next_wait(Knock(UNREACHABLE)) == 60


def test_the_spread_only_ever_adds_and_by_less_than_one_first_wait():
    client = _client(Door(), spread=lambda: 0.999)
    waits = [client.next_wait(Knock(REFUSED)) for _ in range(6)]
    for floor, wait in zip([60, 120, 240, 480, 600, 600], waits):
        assert floor <= wait < floor + 60
    assert 600 <= client.next_wait(Knock(CONNECTED, pc="123456")) < 660


def test_told_to_wait_the_door_is_obeyed_but_never_past_one_window():
    client = _client(Door())
    assert client.next_wait(Knock(THROTTLED, retry_after=300)) == 300
    assert client.next_wait(Knock(THROTTLED, retry_after=5)) == 120
    assert client.next_wait(Knock(THROTTLED, retry_after=99999)) == 600
    assert client.next_wait(Knock(THROTTLED)) == 480


def test_a_throttled_answer_carries_the_doors_retry_after():
    post = Door(_answer(429, retry_after="37"), _answer(429, retry_after="soon"))
    client = _client(post)
    assert client.knock() == Knock(THROTTLED, retry_after=37)
    assert client.knock() == Knock(THROTTLED, retry_after=None)


def test_a_helper_left_refused_for_hours_stays_far_inside_the_doors_budget():
    clock = {"now": float(NOW)}
    sent: list[float] = []

    def post(path, headers, body):
        sent.append(clock["now"])
        return _answer(404)

    def wait(seconds):
        clock["now"] += seconds
        # A client that stopped pacing would knock forever; stop it and let the checks fail.
        return clock["now"] - NOW > 6 * 3600 or len(sent) > 6 * 60 + 1

    for spread in (lambda: 0.0, lambda: 0.999):
        sent.clear()
        clock["now"] = float(NOW)
        _client(post, clock=lambda: clock["now"], spread=spread).run(threading.Event(), wait=wait)
        gaps = [later - earlier for earlier, later in zip(sent, sent[1:])]
        assert min(gaps) >= door.FIRST_WAIT
        for start in sent:
            in_window = [moment for moment in sent if start <= moment < start + door.DOOR_FAILURE_WINDOW_SECONDS]
            assert len(in_window) < door.DOOR_FAILURE_LIMIT
        assert len(sent) < 6 * 3600 / door.LONGEST_WAIT + door.DOOR_FAILURE_LIMIT


# -- the clock -----------------------------------------------------------------------
def test_a_pc_clock_ten_minutes_off_signs_with_the_doors_time_after_one_answer():
    pc_clock = NOW - 600
    stamp = email.utils.formatdate(NOW, usegmt=True)
    post = Door(_answer(404, date=stamp), _connected(server_time=NOW + 60))
    client = _client(post, clock=lambda: pc_clock)
    assert client.knock().outcome == REFUSED
    assert client.knock().outcome == CONNECTED
    sent = [int(headers["X-Padiem-Device-Time"]) for _, headers, _ in post.seen]
    assert sent == [NOW - 600, NOW]
    # A success's server time is exact and is what the next knock uses.
    client.knock()
    assert int(post.seen[-1][1]["X-Padiem-Device-Time"]) == NOW + 60


@pytest.mark.parametrize("stamp", ["not a date", "", "Mon, 32 Foo 2026 99:99:99"])
def test_an_unreadable_date_teaches_nothing(stamp):
    post = Door(_answer(404, date=stamp), _answer(404))
    client = _client(post, clock=lambda: NOW - 600)
    client.knock()
    client.knock()
    assert post.seen[-1][1]["X-Padiem-Device-Time"] == str(NOW - 600)


# -- quiet -----------------------------------------------------------------------------
def test_the_client_says_one_short_line_per_change_and_never_a_secret(caplog):
    caplog.set_level(logging.DEBUG, logger="claw_connect.helper_door_client")
    post = Door(_answer(404), _answer(404), _answer(404), _connected(), _connected(), _answer(429, retry_after="9"))
    client = _client(post)
    stop = iter([False] * 5 + [True])
    client.run(threading.Event(), wait=lambda seconds: next(stop))
    lines = [record.getMessage() for record in caplog.records]
    assert lines == [
        "helper_door state=waiting reason=refused next=60s",
        "helper_door state=connected pc=123456",
        "helper_door state=waiting reason=throttled next=60s",
    ]
    text = caplog.text
    secrets_seen = {NODE, _key().public_hex, SEED.hex()}
    for _, headers, _ in post.seen:
        secrets_seen.update({headers["X-Padiem-Device-Nonce"], headers["X-Padiem-Device-Proof"]})
    assert not [value for value in secrets_seen if value in text]
    assert repr(_key()) == "DeviceKey(<withheld>)"


# -- starting, and the helper as it is today ----------------------------------------------
@pytest.mark.parametrize("origin", [None, "", "http://door.invalid", "https://door.invalid/path",
                                    "https://door.invalid:8443", "https://user@door.invalid"])
def test_a_bad_origin_leaves_the_door_off(origin, caplog):
    caplog.set_level(logging.INFO, logger="claw_connect.helper_door_client")
    loaded = []
    started = door.start_helper_door(origin=origin, key_file=None, load_key=loaded.append)
    assert started is None and loaded == []
    assert caplog.messages == ["helper_door state=off reason=origin_invalid"]


def test_an_unusable_key_leaves_the_door_off(caplog):
    caplog.set_level(logging.INFO, logger="claw_connect.helper_door_client")

    def refuse(path):
        raise DeviceKeyRefused("device_key_acl_unverified")

    before = threading.active_count()
    assert door.start_helper_door(origin="https://door.invalid", key_file="x", load_key=refuse) is None
    assert threading.active_count() == before
    assert caplog.messages == ["helper_door state=off reason=device_key_acl_unverified"]


def test_a_started_door_knocks_on_its_own_thread_at_the_pinned_host_and_stops():
    knocked = threading.Event()
    hosts = []

    def factory(host):
        hosts.append(host)

        def post(path, headers, body):
            knocked.set()
            return _connected()
        return post

    started = door.start_helper_door(origin="https://door.invalid", key_file="x",
                                     load_key=lambda path: _key(), post_factory=factory)
    assert started is not None
    assert knocked.wait(10)
    started.stop()
    assert hosts == ["door.invalid"]
    assert started.client.state == CONNECTED
    assert "padiem-helper-door" not in [thread.name for thread in threading.enumerate()]


def _main(monkeypatch, tmp_path, argv):
    secret = tmp_path / "비밀 폴더" / "helper.secret"
    secret.parent.mkdir()
    secret.write_bytes(b"0" * 64)
    seen = {}

    def serve_pipe(**kwargs):
        seen["serve"] = kwargs
        seen["threads"] = [thread.name for thread in threading.enumerate()]
        return service.ServeStats()

    monkeypatch.setattr(service, "serve_pipe", serve_pipe)
    return service.main(["--device-id", "fixture-device", "--secret-file", str(secret), *argv]), seen


def test_the_helper_today_imports_reads_and_starts_nothing_of_the_door(monkeypatch, tmp_path, capsys):
    """Until 0.4 is switched on the helper's main never reaches the door client at all."""
    monkeypatch.delitem(sys.modules, "claw_connect.helper_door_client", raising=False)
    monkeypatch.setattr(keys, "load_device_key", lambda *a, **k: pytest.fail("key file read"))
    code, seen = _main(monkeypatch, tmp_path, [])
    assert code == 0
    assert capsys.readouterr().out == "served=0 refused=0\n"
    assert "claw_connect.helper_door_client" not in sys.modules
    assert "padiem-helper-door" not in seen["threads"]
    assert set(seen["serve"]) == {"device_id", "secret", "max_requests", "update_requested", "still_working", "announce_ready",
                                  "sessions"}


def test_importing_the_helper_never_loads_the_door_client_or_the_key_file():
    code = ("import sys, claw_connect.user_helper_service; "
            "print('claw_connect.helper_door_client' in sys.modules, 'claw_connect.helper_device_key' in sys.modules)")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                          cwd=str(Path(service.__file__).resolve().parents[1]))
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["False", "False"]


# -- the key file, with an in-memory stand-in for the Windows calls ---------------------
class FakeSecurity:
    """Descriptors kept in memory and keyed by file identity, so they follow a rename."""

    def __init__(self, user=USER_SID, owner=None):
        self.user, self.owner = user, owner or user
        self.described, self.links, self.loose = {}, set(), set()

    @staticmethod
    def _id(path):
        found = os.stat(path, follow_symlinks=False)
        return found.st_dev, found.st_ino

    def current_user_sid(self):
        return self.user

    def is_link(self, path):
        return os.path.basename(path) in self.links

    def describe(self, path):
        if os.path.basename(path) in self.loose:
            return f"O:{self.user}D:AI(A;ID;FA;;;{self.user})(A;ID;0x120089;;;BU)"
        return self.described.get(self._id(path), f"O:{self.owner}D:AI(A;ID;FA;;;{self.owner})")

    def owner_sid(self, path):
        return self.describe(path).split("D:", 1)[0][2:]

    def canonical(self, sddl):
        return sddl

    def create_folder(self, path, sddl):
        os.mkdir(path)
        self.described[self._id(path)] = sddl

    def set_access(self, path, sddl):
        self.described[self._id(path)] = "O:" + self.owner_sid(path) + sddl[sddl.index("D:"):]

    def create_file(self, path, sddl, payload):
        with open(path, "xb") as handle:
            handle.write(payload)
        self.described[self._id(path)] = sddl


def _seal(raw):
    return b"sealed:" + raw[::-1]


def _open(raw):
    assert raw.startswith(b"sealed:")
    return raw[len(b"sealed:"):][::-1]


def _key_path(tmp_path):
    return tmp_path.joinpath(*KOREAN_PROFILE, "Padiem", keys.KEY_FOLDER_NAME, keys.KEY_FILE_NAME)


def test_the_key_file_round_trips_under_a_korean_profile_and_holds_no_raw_seed(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path.joinpath(*KOREAN_PROFILE)))
    assert keys.default_key_path() == _key_path(tmp_path)
    security = FakeSecurity()
    keys.store_device_key(None, node=NODE, seed=SEED, security=security, protect=_seal)
    loaded = keys.load_device_key(None, security=security, unprotect=_open)
    assert (loaded.node, loaded.public_hex) == (NODE, _key().public_hex)
    record = json.loads(_key_path(tmp_path).read_bytes().decode("utf-8"))
    assert set(record) == {"version", "node", "public", "protected_seed"}
    assert SEED.hex() not in json.dumps(record) and SEED.hex().upper() not in json.dumps(record)
    folder = security.describe(str(_key_path(tmp_path).parent))
    assert folder == f"O:{USER_SID}D:PAI(A;OICI;FA;;;{USER_SID})"
    assert security.describe(str(_key_path(tmp_path))) == f"O:{USER_SID}D:PAI(A;;FA;;;{USER_SID})"
    assert [child.name for child in _key_path(tmp_path).parent.iterdir()] == [keys.KEY_FILE_NAME]


@pytest.mark.parametrize("spoil, code", [
    (lambda security, path: path.unlink(), "device_key_missing"),
    (lambda security, path: security.loose.add(path.parent.name), "device_key_folder_untrusted"),
    (lambda security, path: security.loose.add(path.name), "device_key_acl_unverified"),
    (lambda security, path: security.links.add(path.name), "device_key_acl_unverified"),
    (lambda security, path: security.links.add(path.parent.name), "device_key_folder_untrusted"),
    (lambda security, path: setattr(security, "user", OTHER_SID), "device_key_folder_untrusted"),
])
def test_a_key_file_that_is_not_exactly_what_was_written_is_refused(tmp_path, spoil, code):
    path, security = _key_path(tmp_path), FakeSecurity()
    keys.store_device_key(path, node=NODE, seed=SEED, security=security, protect=_seal)
    spoil(security, path)
    with pytest.raises(DeviceKeyRefused) as refused:
        keys.load_device_key(path, security=security, unprotect=_open)
    assert refused.value.code == code


@pytest.mark.parametrize("change, code", [
    (lambda record: record.update(public="ab" * 32), "device_key_mismatch"),
    (lambda record: record.update(node="C:\\Users\\홍길동"), "device_key_node_invalid"),
    (lambda record: record.update(version=2), "device_key_unreadable"),
    (lambda record: record.update(extra=1), "device_key_unreadable"),
    (lambda record: record.update(protected_seed="!!"), "device_key_unreadable"),
])
def test_a_key_file_whose_contents_do_not_hold_together_is_refused(tmp_path, change, code):
    path, security = _key_path(tmp_path), FakeSecurity()
    keys.store_device_key(path, node=NODE, seed=SEED, security=security, protect=_seal)
    record = json.loads(path.read_bytes().decode("utf-8"))
    change(record)
    identity = security._id(str(path))
    path.write_bytes(json.dumps(record).encode("utf-8"))
    assert security._id(str(path)) == identity
    with pytest.raises(DeviceKeyRefused) as refused:
        keys.load_device_key(path, security=security, unprotect=_open)
    assert refused.value.code == code


def test_a_key_folder_somebody_else_made_is_never_adopted(tmp_path):
    path = _key_path(tmp_path)
    path.parent.mkdir(parents=True)
    with pytest.raises(DeviceKeyRefused) as refused:
        keys.store_device_key(path, node=NODE, seed=SEED, security=FakeSecurity(owner=OTHER_SID), protect=_seal)
    assert refused.value.code == "device_key_folder_untrusted"
    assert list(path.parent.iterdir()) == []


def test_the_node_grammar_is_the_cores_own():
    from padiem_ai_core.pc_device_identity import PC_DEVICE_ID_PATTERN, PC_MESH_NODE_ID_PATTERN

    assert keys.PC_DEVICE_ID_PATTERN == PC_DEVICE_ID_PATTERN
    assert keys.PC_MESH_NODE_ID_PATTERN == PC_MESH_NODE_ID_PATTERN


# -- the key file with the real Windows calls and real DPAPI --------------------------------
windows = pytest.mark.skipif(sys.platform != "win32", reason="real ACL and DPAPI exist on Windows only")
ICACLS = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "icacls.exe")


@windows
def test_on_windows_the_key_file_names_this_user_and_nobody_else(tmp_path):
    from claw_connect.user_helper_provisioning import (
        WindowsSecurity, descriptor_facts, user_only_folder_sddl,
    )

    path, security = _key_path(tmp_path), WindowsSecurity()
    keys.store_device_key(path, node=NODE, seed=SEED)
    assert keys.load_device_key(path).public_hex == _key().public_hex
    me = security.current_user_sid()
    # Windows may spell this account with an alias of its own (the built-in administrator
    # is "LA"), so the owner is read as an exact SID and the entries compared as Windows spells them.
    for target, wanted in ((path, keys.key_file_sddl(me)), (path.parent, user_only_folder_sddl(me))):
        assert security.owner_sid(str(target)) == me
        _, protected, entries = descriptor_facts(security.describe(str(target)))
        assert protected
        assert entries == descriptor_facts(security.canonical(wanted))[2]
        assert len({account for account, _, _ in entries}) == 1
    assert SEED not in path.read_bytes()


@windows
@pytest.mark.parametrize("extra", ["(A;;FR;;;WD)", "(A;;FR;;;BU)", "(A;;FA;;;BA)", "(A;;FA;;;SY)", "(A;;FR;;;AU)"])
def test_on_windows_a_widened_key_file_is_refused(tmp_path, extra):
    from claw_connect.user_helper_provisioning import WindowsSecurity

    path, security = _key_path(tmp_path), WindowsSecurity()
    keys.store_device_key(path, node=NODE, seed=SEED)
    me = security.current_user_sid()
    security.set_access(str(path), f"O:{me}D:PAI(A;;FA;;;{me}){extra}")
    with pytest.raises(DeviceKeyRefused) as refused:
        keys.load_device_key(path)
    assert refused.value.code == "device_key_acl_unverified"
    security.set_access(str(path), keys.key_file_sddl(me))
    security.set_access(str(path.parent), f"O:{me}D:PAI(A;OICI;FA;;;{me}){extra.replace('(A;;', '(A;OICI;')}")
    with pytest.raises(DeviceKeyRefused) as refused:
        keys.load_device_key(path)
    assert refused.value.code == "device_key_folder_untrusted"


@windows
def test_on_windows_a_key_file_that_inherits_again_is_refused(tmp_path):
    path = _key_path(tmp_path)
    keys.store_device_key(path, node=NODE, seed=SEED)
    done = subprocess.run([ICACLS, str(path), "/inheritance:e"], capture_output=True, timeout=60)
    assert done.returncode == 0
    with pytest.raises(DeviceKeyRefused) as refused:
        keys.load_device_key(path)
    assert refused.value.code == "device_key_acl_unverified"


@windows
def test_on_windows_a_seed_sealed_otherwise_does_not_open(tmp_path, monkeypatch):
    path = _key_path(tmp_path)
    keys.store_device_key(path, node=NODE, seed=SEED)
    record = json.loads(path.read_bytes().decode("utf-8"))
    sealed = bytearray(__import__("base64").b64decode(record["protected_seed"]))
    sealed[-1] ^= 0x01
    tampered = dict(record, protected_seed=__import__("base64").b64encode(bytes(sealed)).decode("ascii"))
    path.write_bytes(json.dumps(tampered).encode("utf-8"))
    with pytest.raises(DeviceKeyRefused) as refused:
        keys.load_device_key(path)
    assert refused.value.code == "device_key_unreadable"
    # The same seed sealed for another use (other entropy) does not open as this key either.
    monkeypatch.setattr(keys, "DPAPI_ENTROPY", b"padiem-some-other-use:v1")
    keys.store_device_key(path, node=NODE, seed=SEED)
    monkeypatch.setattr(keys, "DPAPI_ENTROPY", b"padiem-pc-device-key-file:v1")
    with pytest.raises(DeviceKeyRefused) as refused:
        keys.load_device_key(path)
    assert refused.value.code == "device_key_unreadable"
