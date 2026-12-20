"""#9124 A2: an existing link moves onto the direct path over two Mesh-bound dispatches.

The queue store, its store door, the Chat-side proxy and a real SQLite file are real. The PC
side is played here with the same X25519 envelope the helper will use; no machine is touched.
"""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
import re
import sys

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

sys.path.insert(0, str(Path(__file__).parent))

import pc_direct_handoff as handoff  # noqa: E402
from test_9124_direct_migration import _linked, _registration, make_gate  # noqa: E402
from test_9124_helper_door import NODE, OTHER, OWNER, SECOND_NODE  # noqa: E402


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


def _pc_output(device_id, public_hex):
    return (handoff.DEVICE_MARKER + device_id + "\n"
            + handoff.KEY_MARKER + public_hex + "\n")


def _open_envelope(envelope_b64: str, private: X25519PrivateKey) -> dict:
    envelope = json.loads(base64.b64decode(envelope_b64))
    sender = X25519PublicKey.from_public_bytes(bytes.fromhex(envelope["epk"]))
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
               info=handoff.KEY_WRAP_INFO).derive(private.exchange(sender))
    body = AESGCM(key).decrypt(
        bytes.fromhex(envelope["nonce"]), bytes.fromhex(envelope["ct"]),
        handoff.KEY_WRAP_INFO + bytes.fromhex(envelope["epk"]))
    return json.loads(body)


def _envelope_of(command_text: str) -> str:
    return re.search(r"'--direct-handoff-apply','([A-Za-z0-9+/=]+)'", command_text).group(1)


def _received(gate, dispatch_id, *, state="received"):
    gate.db.execute("UPDATE oracle_mesh_dispatch SET state=? WHERE dispatch_id=?", (state, dispatch_id))
    gate.db.commit()


def test_two_rounds_seal_the_ticket_and_the_link_gets_its_key(make_gate, caplog):
    async def run():
        gate = make_gate(direct_migration=True)
        link_id, device_id = await _linked(gate)
        started = await gate.pairing.start_direct_handoff(
            user_id=OWNER, link_id=link_id, now=gate.now)
        assert set(started) == {"handoff_id", "first_dispatch_id", "expires_at"}
        first = started["first_dispatch_id"]
        text = gate.db.execute("SELECT command_text, node_ref, kind FROM oracle_mesh_dispatch "
                               "WHERE dispatch_id=?", (first,)).fetchone()
        assert text[0] == handoff.step_one_command(first) and text[1] == NODE and text[2] == "command"
        pc_key = X25519PrivateKey.generate()
        _received(gate, first)
        sealed = await gate.pairing.direct_handoff_output(
            dispatch_id=first, output=_pc_output(device_id, pc_key.public_key().public_bytes_raw().hex()),
            node=NODE, now=gate.now)
        assert sealed == {"outcome": "sealed", "handoff_id": started["handoff_id"]}
        second, command = gate.db.execute(
            "SELECT second_dispatch_id, (SELECT command_text FROM oracle_mesh_dispatch WHERE dispatch_id=second_dispatch_id) "
            "FROM queue_helper_direct_handoffs WHERE handoff_id=?", (started["handoff_id"],)).fetchone()
        assert command == handoff.step_two_command(_envelope_of(command), second)
        assert command.startswith(handoff.command_head(second))
        assert handoff.result_name(first) != handoff.result_name(second)
        ticket_row = gate.db.execute("SELECT sealed FROM queue_helper_direct_tickets").fetchone()
        assert ticket_row is not None and ticket_row[0] is not None
        payload = _open_envelope(_envelope_of(command), pc_key)
        assert payload["device_id"] == device_id and payload["door_origin"] == "https://door.invalid"
        assert payload["report_origin"] == "https://chat.invalid"
        handle = payload["handle"]
        assert handle not in command and payload["expires_at"] not in command
        _received(gate, second)
        done = await gate.pairing.direct_handoff_output(
            dispatch_id=second, output=handoff.DONE_MARKER + "\n", node=NODE, now=gate.now)
        assert done["outcome"] == "done"
        wrap, registration = _registration()
        issued = await gate.pairing.claim_direct_migration(
            handle=handle, device_id=device_id, registration=registration, now=gate.now)
        assert issued["outcome"] == "issued" and issued["node"] == NODE
        assert len(gate.db.execute("SELECT 1 FROM pc_device_keys WHERE link_id=?", (link_id,)).fetchall()) == 1
        assert gate.db.execute("SELECT sealed FROM queue_helper_direct_tickets").fetchone()[0] is None
        assert handle not in caplog.text and wrap is not None
    _run(run())


def test_only_the_eligible_managed_link_of_the_switch_can_start(make_gate):
    async def run():
        off = make_gate(direct_migration=False)
        link_id, _device = await _linked(off)
        assert await off.pairing.start_direct_handoff(
            user_id=OWNER, link_id=link_id, now=off.now) is None
        gate = make_gate(direct_migration=True)
        plain, _plain_device = await _linked(gate, node=SECOND_NODE, managed=False)
        assert await gate.pairing.start_direct_handoff(
            user_id=OWNER, link_id=plain, now=gate.now) is None
        managed, _managed_device = await _linked(gate)
        assert await gate.pairing.start_direct_handoff(
            user_id=OTHER, link_id=managed, now=gate.now) is None
        first = await gate.pairing.start_direct_handoff(
            user_id=OWNER, link_id=managed, now=gate.now)
        assert first is not None
        assert await gate.pairing.start_direct_handoff(
            user_id=OWNER, link_id=managed, now=gate.now) is None
    _run(run())


def test_a_key_from_another_node_or_dispatch_is_refused(make_gate):
    async def run():
        gate = make_gate(direct_migration=True)
        first_link, first_device = await _linked(gate)
        second_link, second_device = await _linked(gate, node=SECOND_NODE)
        a = await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=first_link, now=gate.now)
        b = await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=second_link, now=gate.now)
        pc_key = X25519PrivateKey.generate()
        own = _pc_output(first_device, pc_key.public_key().public_bytes_raw().hex())
        _received(gate, a["first_dispatch_id"])
        _received(gate, b["first_dispatch_id"])
        wrong_node = await gate.pairing.direct_handoff_output(
            dispatch_id=a["first_dispatch_id"], output=own, node=SECOND_NODE, now=gate.now)
        assert wrong_node["outcome"] == "refused"
        assert gate.db.execute("SELECT stage FROM queue_helper_direct_handoffs WHERE handoff_id=?",
                               (a["handoff_id"],)).fetchone()[0] == "failed"
        foreign = _pc_output(first_device, pc_key.public_key().public_bytes_raw().hex())
        wrong_pc = await gate.pairing.direct_handoff_output(
            dispatch_id=b["first_dispatch_id"], output=foreign, node=SECOND_NODE, now=gate.now)
        assert wrong_pc["outcome"] == "refused"
        assert gate.db.execute("SELECT stage FROM queue_helper_direct_handoffs WHERE handoff_id=?",
                               (b["handoff_id"],)).fetchone()[0] == "failed"
        assert gate.db.execute("SELECT COUNT(*) FROM oracle_mesh_dispatch WHERE command_text LIKE "
                               "'%--direct-handoff-apply%'").fetchone()[0] == 0
    _run(run())


def test_an_expired_attempt_never_seals_a_ticket(make_gate):
    async def run():
        gate = make_gate(direct_migration=True)
        link_id, device_id = await _linked(gate)
        started = await gate.pairing.start_direct_handoff(
            user_id=OWNER, link_id=link_id, now=gate.now)
        pc_key = X25519PrivateKey.generate()
        _received(gate, started["first_dispatch_id"])
        late = gate.now + __import__("datetime").timedelta(minutes=11)
        expired = await gate.pairing.direct_handoff_output(
            dispatch_id=started["first_dispatch_id"],
            output=_pc_output(device_id, pc_key.public_key().public_bytes_raw().hex()),
            node=NODE, now=late)
        assert expired["outcome"] == "expired"
        assert gate.db.execute("SELECT COUNT(*) FROM queue_helper_direct_tickets").fetchone()[0] == 0
        assert gate.db.execute("SELECT COUNT(*) FROM oracle_mesh_dispatch WHERE command_text LIKE "
                               "'%--direct-handoff-apply%'").fetchone()[0] == 0
    _run(run())


def test_a_failed_handoff_ends_the_attempt_and_leaves_no_ticket(make_gate):
    async def run():
        gate = make_gate(direct_migration=True)
        link_id, device_id = await _linked(gate)
        started = await gate.pairing.start_direct_handoff(
            user_id=OWNER, link_id=link_id, now=gate.now)
        _received(gate, started["first_dispatch_id"], state="failed")
        finished = await gate.pairing.direct_handoff_finish(
            dispatch_id=started["first_dispatch_id"], outcome="failed", now=gate.now)
        assert finished == {"outcome": "failed"}
        assert gate.db.execute("SELECT stage FROM queue_helper_direct_handoffs WHERE handoff_id=?",
                               (started["handoff_id"],)).fetchone()[0] == "failed"
        late = await gate.pairing.direct_handoff_output(
            dispatch_id=started["first_dispatch_id"], output="error output",
            node=NODE, now=gate.now)
        assert late["outcome"] == "unknown"
        assert gate.db.execute("SELECT COUNT(*) FROM queue_helper_direct_tickets").fetchone()[0] == 0
    _run(run())


def test_after_a_failed_or_expired_handoff_the_old_path_command_still_claims(make_gate):
    async def run():
        from datetime import datetime, timedelta, timezone

        gate = make_gate(direct_migration=True)
        first_link, first_device = await _linked(gate)
        second_link, second_device = await _linked(gate, node=SECOND_NODE)
        a = await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=first_link, now=gate.now)
        b = await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=second_link, now=gate.now)
        _received(gate, a["first_dispatch_id"], state="failed")
        await gate.pairing.direct_handoff_finish(
            dispatch_id=a["first_dispatch_id"], outcome="failed", now=gate.now)
        _received(gate, b["first_dispatch_id"])
        late = gate.now + timedelta(minutes=11)
        expired = await gate.pairing.direct_handoff_output(
            dispatch_id=b["first_dispatch_id"],
            output=_pc_output(second_device, X25519PrivateKey.generate().public_key().public_bytes_raw().hex()),
            node=SECOND_NODE, now=late)
        assert expired["outcome"] == "expired"
        gate.db.execute("UPDATE oracle_mesh_dispatch SET state='failed' WHERE dispatch_id=?",
                        (b["first_dispatch_id"],))
        stamp = (datetime.now(timezone.utc) + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        gate.db.execute(
            "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, command_id, "
            "tool_request_ref, request_id, revision_ref, evidence_ref, request_fingerprint, "
            "account_ref, workspace_ref, device_id, binding_ref, node_ref, root_ref, path_relative, "
            "file_path, kind, command_text, tool_call_ref, read_only, nonce_sha256, state, "
            "expires_at, created_at, user_mode) VALUES ('dsp_old_path', ?, 'run_old', 'cmd_old', "
            "'req_old', 'req_old', 'rev_old', 'ev_old', 'fp_old', 'acct', 'work', ?, NULL, ?, "
            "'root', 'rel', 'file', 'command', 'echo old-path', NULL, 0, NULL, 'pending', ?, ?, 1)",
            (OWNER, NODE, NODE, stamp, stamp))
        gate.db.commit()
        history = gate.queue.state.history_store
        claimed = await history.claim_oracle_mesh_dispatch(
            dispatch_id="dsp_old_path", nonce_sha256="e" * 64)
        assert claimed is True
        row = gate.db.execute("SELECT state, nonce_sha256, command_text FROM oracle_mesh_dispatch "
                              "WHERE dispatch_id='dsp_old_path'").fetchone()
        assert row[0] == "pending" and row[1] == "e" * 64 and row[2] == "echo old-path"
    _run(run())


def test_the_first_command_starts_the_windowless_helper_waits_and_reads_its_result_file():
    first = "dsp_" + "ab" * 16
    command = handoff.step_one_command(first)
    name = "helper-direct-result-" + "ab" * 16 + ".txt"
    assert command == (
        "$d='C:\\ProgramData\\Padiem';$n='" + name + "';$r=Join-Path $d $n;"
        "$p=Start-Process -FilePath (Join-Path $d 'padiem-user-helper.exe') "
        "-ArgumentList '--direct-handoff-key','--ttl','600','--result-name',$n "
        "-Wait -PassThru -WindowStyle Hidden;"
        "if(Test-Path -LiteralPath $r){Get-Content -LiteralPath $r;Remove-Item -LiteralPath $r -Force}"
        "else{'PADIEM-DIRECT-REFUSED=no_result'};"
        "$global:LASTEXITCODE=$p.ExitCode")
    assert command.startswith(handoff.command_head(first)) and name == handoff.result_name(first)
    # One line (a multi-line console script needs extra care), no call operator, and no "exit":
    # an exit would end the console session before the executor reads the exit code.
    assert "\n" not in command and "&" not in command and "exit " not in command.lower()


def test_the_second_command_carries_only_the_sealed_envelope_in_the_same_shape():
    second = "dsp_" + "cd" * 16
    envelope = "QUJD+/9=="  # the sealed envelope is base64 text
    command = handoff.step_two_command(envelope, second)
    name = "helper-direct-result-" + "cd" * 16 + ".txt"
    assert command == (
        "$d='C:\\ProgramData\\Padiem';$n='" + name + "';$r=Join-Path $d $n;"
        "$p=Start-Process -FilePath (Join-Path $d 'padiem-user-helper.exe') "
        "-ArgumentList '--direct-handoff-apply','QUJD+/9==','--result-name',$n "
        "-Wait -PassThru -WindowStyle Hidden;"
        "if(Test-Path -LiteralPath $r){Get-Content -LiteralPath $r;Remove-Item -LiteralPath $r -Force}"
        "else{'PADIEM-DIRECT-REFUSED=no_result'};"
        "$global:LASTEXITCODE=$p.ExitCode")


@pytest.mark.parametrize("dispatch_id", [
    "", "dsp_", "dsp_" + "AB" * 16, "dsp_" + "ab" * 15, "dsp_" + "ab" * 17, "dsx_" + "ab" * 16,
    "dsp_" + "ab" * 16 + "\n", "../" + "ab" * 16, None, 7,
])
def test_a_command_is_named_only_after_a_real_dispatch_id(dispatch_id):
    with pytest.raises(ValueError):
        handoff.step_one_command(dispatch_id)
    with pytest.raises(ValueError):
        handoff.step_two_command("QUJD", dispatch_id)


@pytest.mark.parametrize("envelope", ["", "QUJD'; calc;'", "QUJD QUJD", 'QUJD"', "QU\nJD", None])
def test_an_envelope_that_is_not_plain_base64_never_reaches_a_command(envelope):
    with pytest.raises(ValueError):
        handoff.step_two_command(envelope, "dsp_" + "ab" * 16)


# --- a link an administrator adopted has no pairing code: the node's own first answer names its device --

PC_DEVICE = "pd-0a1b2c3d"
PC_OTHER_DEVICE = "pd-4e5f6a7b"


async def _adopted(gate, *, owner=OWNER, node=NODE, managed=True, seen=True):
    """A link made by an administrator's adoption: active, no pairing code, Mesh sees its node."""
    stored = await gate.pairing.adopt_link(
        user_id=owner, mesh_node_id=node, root_paths=[], now=gate.now, drives=["C:\\"])
    link_id = stored["link_id"]
    assert stored.get("pairing_code_id") in (None, "")
    if managed:
        await gate.pairing.set_managed(link_id=link_id, by_user_id=owner, managed=True, now=gate.now)
    if seen is not None:
        gate.db.execute(
            "INSERT OR REPLACE INTO mesh_device_presence (device_id, connected, received_at, source) "
            "VALUES (?, ?, ?, 'mesh')", (node, 1 if seen else 0, gate.now.isoformat()))
        gate.db.commit()
    return link_id


def _handoff_row(gate, handoff_id):
    return tuple(gate.db.execute("SELECT stage, device_tag_sha256 FROM queue_helper_direct_handoffs "
                                 "WHERE handoff_id=?", (handoff_id,)).fetchone())


async def _first_answer(gate, started, device_id, *, node=NODE):
    pc_key = X25519PrivateKey.generate()
    _received(gate, started["first_dispatch_id"])
    answered = await gate.pairing.direct_handoff_output(
        dispatch_id=started["first_dispatch_id"],
        output=_pc_output(device_id, pc_key.public_key().public_bytes_raw().hex()),
        node=node, now=gate.now)
    return answered, pc_key


def test_a_link_without_a_pairing_code_gets_its_key_from_the_nodes_own_first_answer(make_gate):
    async def run():
        gate = make_gate(direct_migration=True)
        link_id = await _adopted(gate)
        started = await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=link_id, now=gate.now)
        assert started is not None
        # Nothing of the request names the device: the handoff waits, unbound, for the node.
        assert _handoff_row(gate, started["handoff_id"]) == ("key", handoff.UNBOUND_TAG)
        assert not gate.db.execute("SELECT 1 FROM queue_helper_direct_tickets").fetchall()
        answered, pc_key = await _first_answer(gate, started, PC_DEVICE)
        assert answered == {"outcome": "sealed", "handoff_id": started["handoff_id"]}
        assert _handoff_row(gate, started["handoff_id"]) == ("sealed", handoff._hash(PC_DEVICE))
        (tag,) = gate.db.execute("SELECT device_tag_sha256 FROM queue_helper_direct_tickets").fetchone()
        assert tag == handoff._hash(PC_DEVICE)
        second = gate.db.execute("SELECT second_dispatch_id FROM queue_helper_direct_handoffs "
                                 "WHERE handoff_id=?", (started["handoff_id"],)).fetchone()[0]
        command = gate.db.execute("SELECT command_text FROM oracle_mesh_dispatch WHERE dispatch_id=?",
                                  (second,)).fetchone()[0]
        payload = _open_envelope(_envelope_of(command), pc_key)
        assert payload["device_id"] == PC_DEVICE
        _received(gate, second)
        done = await gate.pairing.direct_handoff_output(
            dispatch_id=second, output=handoff.DONE_MARKER + "\n", node=NODE, now=gate.now)
        assert done["outcome"] == "done"
        wrap, registration = _registration()
        issued = await gate.pairing.claim_direct_migration(
            handle=payload["handle"], device_id=PC_DEVICE, registration=registration, now=gate.now)
        assert issued["outcome"] == "issued" and issued["node"] == NODE and wrap is not None
        assert gate.db.execute("SELECT count(*) FROM pc_device_keys WHERE link_id=?",
                               (link_id,)).fetchone()[0] == 1
        # Another device id never opens this ticket.
        other = await gate.pairing.claim_direct_migration(
            handle=payload["handle"], device_id=PC_OTHER_DEVICE, registration=registration, now=gate.now)
        assert other["outcome"] == "unknown"
    _run(run())


def test_a_pairing_code_claimed_after_the_start_is_not_overridden_by_the_nodes_answer(make_gate):
    async def run():
        gate = make_gate(direct_migration=True)
        link_id = await _adopted(gate)
        started = await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=link_id, now=gate.now)
        _same_link, code_device = await _linked(gate)  # the account pairs this PC with a code meanwhile
        assert code_device != PC_DEVICE
        answered, _key = await _first_answer(gate, started, PC_DEVICE)
        assert answered["outcome"] == "refused"
        assert _handoff_row(gate, started["handoff_id"]) == ("failed", handoff.UNBOUND_TAG)
        assert not gate.db.execute("SELECT 1 FROM queue_helper_direct_tickets").fetchall()
    _run(run())


def test_a_link_with_a_pairing_code_still_takes_its_tag_from_the_code(make_gate):
    async def run():
        gate = make_gate(direct_migration=True)
        link_id, device_id = await _linked(gate)
        started = await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=link_id, now=gate.now)
        assert _handoff_row(gate, started["handoff_id"]) == ("key", handoff._hash(device_id))
        wrong, _key = await _first_answer(gate, started, PC_DEVICE)  # a device id the code does not name
        assert wrong["outcome"] == "refused"
        assert _handoff_row(gate, started["handoff_id"])[0] == "failed"
    _run(run())


def test_a_link_without_a_code_does_not_start_unless_its_node_is_known_and_its_own(make_gate):
    async def run():
        gate = make_gate(direct_migration=True)
        unseen = await _adopted(gate, node=NODE, seen=None)  # Mesh never saw the node
        assert await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=unseen, now=gate.now) is None
        offline = await _adopted(gate, node=SECOND_NODE, seen=False)
        assert await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=offline, now=gate.now) is None
        unmanaged = await _adopted(gate, owner=OTHER, node=NODE, managed=False)
        assert await gate.pairing.start_direct_handoff(user_id=OTHER, link_id=unmanaged, now=gate.now) is None
        assert gate.db.execute("SELECT count(*) FROM queue_helper_direct_handoffs").fetchone()[0] == 0
        # The node is used by another active link as well: one helper, one account.
        gate.db.execute("INSERT OR REPLACE INTO mesh_device_presence (device_id, connected, received_at, source) "
                        "VALUES (?, 1, ?, 'mesh')", (NODE, gate.now.isoformat()))
        gate.db.commit()
        await gate.pairing.set_managed(link_id=unmanaged, by_user_id=OTHER, managed=True, now=gate.now)
        assert await gate.pairing.start_direct_handoff(user_id=OTHER, link_id=unmanaged, now=gate.now) is None
        assert await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=unseen, now=gate.now) is None
        assert gate.db.execute("SELECT count(*) FROM queue_helper_direct_handoffs").fetchone()[0] == 0
        alone = await _adopted(gate, owner=OWNER, node="node//alone1234567890", seen=True)
        assert await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=alone, now=gate.now) is not None
    _run(run())


def test_the_first_answer_of_another_node_does_not_bind_a_link_without_a_code(make_gate):
    async def run():
        gate = make_gate(direct_migration=True)
        link_id = await _adopted(gate)
        started = await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=link_id, now=gate.now)
        answered, _key = await _first_answer(gate, started, PC_DEVICE, node=SECOND_NODE)
        assert answered["outcome"] == "refused"
        assert _handoff_row(gate, started["handoff_id"]) == ("failed", handoff.UNBOUND_TAG)
        assert not gate.db.execute("SELECT 1 FROM queue_helper_direct_tickets").fetchall()
    _run(run())


@pytest.mark.parametrize("answer", ["pd-XYZ", "pd-0a1b2c3", "PD-0A1B2C3D", "", "pd-0a1b2c3d0"])
def test_a_device_id_that_is_not_the_helpers_shape_binds_nothing(make_gate, answer):
    async def run():
        gate = make_gate(direct_migration=True)
        link_id = await _adopted(gate)
        started = await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=link_id, now=gate.now)
        answered, _key = await _first_answer(gate, started, answer)
        assert answered["outcome"] == "refused"
        assert _handoff_row(gate, started["handoff_id"]) == ("failed", handoff.UNBOUND_TAG)
    _run(run())


def test_a_device_id_another_pairing_already_claims_is_never_bound_to_this_link(make_gate):
    async def run():
        gate = make_gate(direct_migration=True)
        _other_link, claimed_device = await _linked(gate, owner=OTHER, node=SECOND_NODE)
        link_id = await _adopted(gate)
        started = await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=link_id, now=gate.now)
        answered, _key = await _first_answer(gate, started, claimed_device)
        assert answered["outcome"] == "refused"
        assert _handoff_row(gate, started["handoff_id"]) == ("failed", handoff.UNBOUND_TAG)
        assert not gate.db.execute("SELECT 1 FROM queue_helper_direct_tickets").fetchall()
    _run(run())


def test_a_different_device_id_than_the_links_completed_exchange_is_refused(make_gate):
    async def run():
        gate = make_gate(direct_migration=True)
        link_id = await _adopted(gate)
        first = await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=link_id, now=gate.now)
        answered, pc_key = await _first_answer(gate, first, PC_DEVICE)
        second = gate.db.execute("SELECT second_dispatch_id FROM queue_helper_direct_handoffs "
                                 "WHERE handoff_id=?", (first["handoff_id"],)).fetchone()[0]
        handle = _open_envelope(_envelope_of(gate.db.execute(
            "SELECT command_text FROM oracle_mesh_dispatch WHERE dispatch_id=?", (second,)).fetchone()[0]),
            pc_key)["handle"]
        _received(gate, second)
        await gate.pairing.direct_handoff_output(
            dispatch_id=second, output=handoff.DONE_MARKER + "\n", node=NODE, now=gate.now)
        _wrap, registration = _registration()
        assert (await gate.pairing.claim_direct_migration(
            handle=handle, device_id=PC_DEVICE, registration=registration, now=gate.now))["outcome"] == "issued"
        gate.db.execute("DELETE FROM pc_device_keys WHERE link_id=?", (link_id,))  # an operator reset
        gate.db.commit()
        again = await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=link_id, now=gate.now)
        assert again is not None
        swapped, _key = await _first_answer(gate, again, PC_OTHER_DEVICE)
        assert swapped["outcome"] == "refused"
        assert _handoff_row(gate, again["handoff_id"])[0] == "failed"
        third = await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=link_id, now=gate.now)
        same, _key = await _first_answer(gate, third, PC_DEVICE)
        assert same["outcome"] == "sealed"
    _run(run())


def test_a_ticket_for_a_link_without_a_code_is_sealed_only_for_the_device_its_handoff_bound(make_gate):
    async def run():
        gate = make_gate(direct_migration=True)
        link_id = await _adopted(gate)
        # No handoff at all: sealing by hand finds no pairing code and no bound handoff.
        assert await gate.pairing.seal_direct_migration_ticket(
            user_id=OWNER, link_id=link_id, device_id=PC_DEVICE, now=gate.now) is None
        started = await gate.pairing.start_direct_handoff(user_id=OWNER, link_id=link_id, now=gate.now)
        assert started is not None  # an open handoff that has bound nothing yet
        assert await gate.pairing.seal_direct_migration_ticket(
            user_id=OWNER, link_id=link_id, device_id=PC_DEVICE, now=gate.now) is None
        assert not gate.db.execute("SELECT 1 FROM queue_helper_direct_tickets").fetchall()
        await _first_answer(gate, started, PC_DEVICE)
        assert gate.db.execute("SELECT count(*) FROM queue_helper_direct_tickets").fetchone()[0] == 1
    _run(run())
