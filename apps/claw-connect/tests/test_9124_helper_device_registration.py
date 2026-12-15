"""#9124 - helper 0.4 receives its own per-PC key: the claim, the envelope, the key file.

The Chat claim route is a stand-in here that seals a real envelope the way #9480 does; the claim
against the real route, queue and SQLite file, followed by a connect with the received key, is in
apps/padiem-mesh-queue/tests/test_9124_helper_key_claim_e2e.py.
"""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta, timezone
from functools import partial

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from claw_connect import helper_device_registration as registration
from claw_connect.helper_device_key import DeviceKey, DeviceKeyRefused
from claw_connect.helper_door_client import DoorAnswer

NODE = "node//fixtureNodeAbcdef$@123456"
CODE, TOKEN = "ABCDEFGHJKLM", "pt_" + "a" * 48
CONTEXT = b"padiem-pc-device-key-wrap:v1"


def _seal(wrap_public: str, seed: bytes) -> dict:
    """What the queue answers with: the seed sealed to the registrant's wrap key (#9480)."""
    recipient = X25519PublicKey.from_public_bytes(bytes.fromhex(wrap_public))
    ephemeral = X25519PrivateKey.generate()
    sender = ephemeral.public_key().public_bytes_raw()
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=CONTEXT).derive(ephemeral.exchange(recipient))
    nonce = secrets.token_bytes(12)
    return {"version": "1", "ephemeral_public": sender.hex(), "nonce": nonce.hex(),
            "ciphertext": AESGCM(key).encrypt(nonce, seed, CONTEXT + sender + recipient.public_bytes_raw()).hex()}


class Route:
    def __init__(self, answer):
        self.answer, self.seen = answer, []

    def __call__(self, path, headers, body):
        self.seen.append((path, headers, json.loads(body)))
        result = self.answer(json.loads(body))
        if isinstance(result, Exception):
            raise result
        return result


def _issued(seed, node=NODE, **changes):
    def answer(body):
        payload = {"ok": True, "device_key": _seal(body["device_key_wrap_public"], seed), "node": node}
        payload.update(changes)
        return DoorAnswer(201, {}, json.dumps(payload).encode("utf-8"))
    return answer


def test_a_claim_opens_its_envelope_and_keeps_the_seed_with_the_node_the_answer_names():
    seed, kept = Ed25519PrivateKey.generate().private_bytes_raw(), []
    route = Route(_issued(seed))
    outcome = registration.claim_device_key(
        code=CODE, install_token=TOKEN, post=route, key_file="키 파일",
        store=lambda path, *, node, seed: kept.append((path, node, seed)))
    assert outcome == ("issued", None)
    assert kept == [("키 파일", NODE, seed)]
    path, headers, body = route.seen[0]
    assert path == "/api/pc/pairings/claim" and headers == {"Content-Type": "application/json"}
    assert set(body) == {"code", "install_token", "device_key_wrap_public"}
    assert (body["code"], body["install_token"]) == (CODE, TOKEN) and len(body["device_key_wrap_public"]) == 64
    assert DeviceKey(node=NODE, seed=kept[0][2]).public_hex == DeviceKey(node=NODE, seed=seed).public_hex


def test_every_claim_makes_a_new_wrap_key():
    route = Route(lambda body: DoorAnswer(409, {}, b'{"ok":false}'))
    for _ in range(3):
        assert registration.claim_device_key(code=CODE, install_token=TOKEN, post=route,
                                             store=lambda *a, **k: pytest.fail("stored")) == ("pending", None)
    assert len({body["device_key_wrap_public"] for _, _, body in route.seen}) == 3


@pytest.mark.parametrize("answer, outcome", [
    (DoorAnswer(404, {}, b'{"ok":false}'), ("refused", None)),
    (DoorAnswer(400, {}, b'{"ok":false}'), ("refused", None)),
    (DoorAnswer(429, {"retry-after": "120"}, b""), ("throttled", 120)),
    (DoorAnswer(503, {}, b""), ("unreachable", None)),
    (OSError("reset"), ("unreachable", None)),
    (DoorAnswer(201, {}, b"not json"), ("refused", None)),
])
def test_every_other_answer_keeps_nothing(answer, outcome):
    assert registration.claim_device_key(code=CODE, install_token=TOKEN, post=Route(lambda body: answer),
                                         store=lambda *a, **k: pytest.fail("stored")) == outcome


@pytest.mark.parametrize("changes", [
    {"node": "C:\\Users\\홍길동"},                      # not a PC identity
    {"node": None},
    {"extra": 1},                                       # not the answer's shape
])
def test_an_answer_that_does_not_name_a_pc_properly_keeps_nothing(changes):
    seed = Ed25519PrivateKey.generate().private_bytes_raw()
    assert registration.claim_device_key(code=CODE, install_token=TOKEN, post=Route(_issued(seed, **changes)),
                                         store=lambda *a, **k: pytest.fail("stored")) == ("refused", None)


def test_an_envelope_sealed_to_another_key_or_tampered_with_does_not_open():
    seed = Ed25519PrivateKey.generate().private_bytes_raw()
    other = X25519PrivateKey.generate()

    def sealed_elsewhere(body):
        payload = {"ok": True, "device_key": _seal(other.public_key().public_bytes_raw().hex(), seed), "node": NODE}
        return DoorAnswer(201, {}, json.dumps(payload).encode("utf-8"))

    assert registration.claim_device_key(code=CODE, install_token=TOKEN, post=Route(sealed_elsewhere),
                                         store=lambda *a, **k: pytest.fail("stored")) == ("refused", None)
    wrap = X25519PrivateKey.generate()
    envelope = _seal(wrap.public_key().public_bytes_raw().hex(), seed)
    assert registration.open_envelope(envelope, wrap) == seed
    flipped = envelope["ciphertext"][:-1] + ("0" if envelope["ciphertext"][-1] != "0" else "1")
    assert registration.open_envelope({**envelope, "ciphertext": flipped}, wrap) is None
    assert registration.open_envelope({**envelope, "version": "2"}, wrap) is None
    assert registration.open_envelope({**envelope, "extra": "x"}, wrap) is None


def test_a_key_file_that_cannot_be_written_is_a_refusal_not_a_crash():
    seed = Ed25519PrivateKey.generate().private_bytes_raw()

    def refuse(*args, **kwargs):
        raise DeviceKeyRefused("device_key_folder_untrusted")

    assert registration.claim_device_key(code=CODE, install_token=TOKEN, post=Route(_issued(seed)),
                                         store=refuse) == ("refused", None)


def test_nothing_secret_is_logged(caplog):
    seed = Ed25519PrivateKey.generate().private_bytes_raw()
    registration.claim_device_key(code=CODE, install_token=TOKEN, post=Route(_issued(seed)),
                                  store=lambda *a, **k: None)
    assert not [value for value in (CODE, TOKEN, seed.hex()) if value in caplog.text]


# #9124: the installer and the console user may be different accounts. These
# synthetic tickets are inputs to the user-side handoff, never real downloads.
TAG = "pd-0d89cd8b"  # derive_install_tag(CODE) on the issuing side
EXPIRES = datetime(2026, 12, 15, 2, 10, 0, 123000, tzinfo=timezone.utc)
BEFORE = EXPIRES - timedelta(milliseconds=1)


def _ticket():
    return {"code": CODE, "install_token": "pt_" + "ab" * 16, "expires_at": "2026-12-15T02:10:00.123Z"}


def test_installer_ticket_hands_off_to_one_real_claim_only_when_enabled(caplog):
    from claw_connect.helper_install_ticket import claim_install_ticket

    ticket = _ticket()
    seed = Ed25519PrivateKey.generate().private_bytes_raw()
    route = Route(_issued(seed))
    kept = []

    def save(path, *, node, seed):
        kept.append((path, node, seed))

    attempt = partial(claim_install_ticket, ticket, device_id=TAG, now=BEFORE, post=route, store=save)
    assert attempt() == ("disabled", None)
    assert attempt(enabled=json.loads('"true"')) == ("disabled", None)
    assert route.seen == [] and kept == []
    assert attempt(enabled=True) == ("issued", None)
    assert kept == [(None, NODE, seed)]
    [(path, headers, body)] = route.seen
    assert path == registration.CLAIM_PATH and headers == {"Content-Type": "application/json"}
    assert set(body) == {"code", "install_token", "device_key_wrap_public"}
    assert (body["code"], body["install_token"]) == (CODE, ticket["install_token"])
    assert all(value not in caplog.text for value in (CODE, ticket["install_token"], seed.hex()))


@pytest.mark.parametrize("change", [
    {"code": "ABCD0FGHJKLM"}, {"code": CODE.lower()}, {"code": CODE + "\n"},
    {"code": "ZZZZZZZZZZZZ"}, {"install_token": "pt_" + "a" * 31},
    {"install_token": "pt_" + "A" * 32}, {"install_token": None},
    {"expires_at": "2026-02-30T10:00:00.000Z"}, {"expires_at": "2026-12-15T02:10:00.123"},
    {"expires_at": 0}, {"post": "other"}, {"enabled": True}, {"device_kind": "phone"},
])
def test_bad_install_ticket_never_sends_or_stores(change):
    from claw_connect.helper_install_ticket import claim_install_ticket

    route = Route(lambda _: DoorAnswer(409, {}, b""))
    outcome = claim_install_ticket({**_ticket(), **change}, enabled=True, device_id=TAG, now=BEFORE,
                                   post=route, store=lambda *a, **k: pytest.fail("unexpected write"))
    assert outcome == ("refused", None)
    assert route.seen == []


def test_install_ticket_requires_a_complete_ticket_a_matching_task_and_a_trusted_clock():
    from claw_connect.helper_install_ticket import claim_install_ticket

    route = Route(lambda _: DoorAnswer(409, {}, b""))
    for ticket, tag, now in ((None, TAG, BEFORE), ({}, TAG, BEFORE),
                             (_ticket(), "pd-00000000", BEFORE),
                             (_ticket(), TAG, BEFORE.replace(tzinfo=None))):
        outcome = claim_install_ticket(ticket, enabled=True, device_id=tag, now=now, post=route,
                                       store=lambda *a, **k: pytest.fail("unexpected write"))
        assert outcome == ("refused", None)
    assert route.seen == []


def test_install_ticket_rechecks_expiry_after_pending_and_never_loops():
    from claw_connect.helper_install_ticket import claim_install_ticket

    route = Route(lambda _: DoorAnswer(409, {}, b""))
    attempt = partial(claim_install_ticket, _ticket(), device_id=TAG, enabled=True, post=route,
                      store=lambda *a, **k: pytest.fail("unexpected write"))
    assert attempt(now=BEFORE) == ("pending", None)
    assert len(route.seen) == 1
    assert attempt(now=EXPIRES) == ("expired", None)
    assert attempt(now=EXPIRES + timedelta(seconds=1)) == ("expired", None)
    assert len(route.seen) == 1
