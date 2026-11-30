"""#9124 item 18 - a verified text above one record is sent and checked part by part.

A text within the caller's bound but above one record (768 bytes) travels as ordered
``part`` records on the one text-result route. Each part carries its byte offset, its
own digest and the digest and size of the whole; the broker completes the result only
when the parts cover every byte up to the last and the whole digest matches. The
bound is the caller's: one record by default, the grade table's value for a member,
none for an administrator. The default behaviour and the one-record shape are unchanged.

No live broker, MeshCentral server or approval is used: the broker is modeled in this file
from its contract, and a golden vector pins the wire shape (the broker's own test uses the
same vector). Every blocking call is bounded.
"""
from __future__ import annotations

import base64
import hashlib
import json
import sys
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "apps" / "padiem-chat"))

from app.connector_txt_approval_material import (  # noqa: E402
    OwnerTxtApprovalProof,
    mint_txt_read_receipt,
)
from padiem_ai_core.pc_action_verification import mutation_observation, verify_pc_action
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS  # noqa: E402

from kagent.local_agent_command_admission import (  # noqa: E402
    AdmittedLocalCommandExecutionReceipt,
)
from kagent.local_agent_control_plane_admission import (  # noqa: E402
    ControlPlaneAdmittedExecutionReceipt,
)
from kagent.local_agent_meshcentral_private_reader import (  # noqa: E402
    MAX_READ_ENVELOPE_BYTES,
    MeshCentralVerifiedTextReader,
)
from kagent.local_agent_meshcentral_resident_lane import (  # noqa: E402
    MeshCentralResidentTextLane,
    MeshCentralTrialTextTarget,
    SingleFileMeshCentralTrialTargetSource,
    compose_meshcentral_verified_text_delivery,
)
from kagent.local_agent_pairing import (  # noqa: E402
    DeviceBinding,
    DeviceCommandEnvelope,
    DeviceLifecycle,
)
from kagent.local_agent_secure_transport import (  # noqa: E402
    OutboundBrokerEndpoint,
    OutboundTransportConfig,
    OutboundTransportMode,
)
from kagent.local_agent_verified_text_result import (  # noqa: E402
    MAX_VERIFIED_TEXT_RESULT_BYTES,
    TEXT_PART_BYTES,
    ContinuedTextResult,
    LocalAgentTextResultPublisher,
    VerifiedTextResult,
    VerifiedTextResultRefused,
    build_verified_text_result,
)
from kagent.local_resident_verified_text_delivery import (  # noqa: E402
    AdmittedTextReadContext,
)
from kagent.windows_local_executor import WindowsExecutionTermination  # noqa: E402

NOW = datetime(2026, 10, 16, 5, 0, 0, tzinfo=timezone.utc)
CREDENTIAL = b"synthetic-canonical-credential-v1"
FINGERPRINT = "b" * 64
CORRELATION = {"command_id": "cmd.9124.18", "run_id": "run.9124.18", "request_fingerprint": FINGERPRINT}

#: The golden vector shared with the broker's own test: 10,000 ASCII lines, 110,000 bytes,
#: three parts of 49,152 + 49,152 + 11,696 bytes.
GOLDEN = b"".join(b"line-%05d\n" % number for number in range(10_000))
GOLDEN_TOTAL_SHA = "4518a25979dd55a4a50acd5a1a534fc0cb0f29c860c71bc23913650b2afec17e"
GOLDEN_PARTS = (
    (0, 49152, "0d2ddfb9da6fdf51b2d915135751c8f49d2fa5558ff753ae835be6fbc4e1e700"),
    (49152, 49152, "06b1409dc7254486f4a57a0ea7f311a94742ccb30fe06c612eba2f5e38fe7d23"),
    (98304, 11696, "250af7b7491642c817f4f278347c26f2d94433f61175f5a6101635ba2d91b2bc"),
)
PART_KEYS = frozenset({
    "contract_version", "command_id", "run_id", "request_fingerprint", "state",
    "offset", "part_b64", "part_bytes", "part_sha256", "eof", "total_bytes", "total_sha256",
})


def _build(raw, **bound):
    return build_verified_text_result(content=raw, **CORRELATION, **bound)


class ContractBroker:
    """The broker's part contract, modeled from its rules: strictly in order, replay inert,
    the whole checked at the last byte. A fault hook lets a test fail one request."""

    def __init__(self, *, fail_on=None, early_complete=False, forget_commit=False,
                 short_commit_call=None):
        self.calls = []
        self.parts = {}
        self.total = None
        self.complete = False
        self.assembled = None
        self.fail_on = fail_on
        self.early_complete = early_complete
        self.forget_commit = forget_commit
        self.short_commit_call = short_commit_call

    @property
    def states(self):
        return [call["state"] for call in self.calls]

    def committed(self):
        return sum(len(raw) for _, raw in sorted(self.parts.items()))

    def post(self, *, config, operation, payload, timeout_seconds):
        self.calls.append(dict(payload))
        if payload["state"] == "pending":
            return {"ok": True, "text_result": {
                "stored": True, "reused": False, "state": "pending", "content_present": False}}
        if self.fail_on is not None and len(self.calls) - 1 == self.fail_on:
            raise OSError("synthetic transport failure")
        assert frozenset(payload) - {"binding_ref", "credential_b64"} == PART_KEYS
        raw = base64.b64decode(payload["part_b64"], validate=True)
        assert hashlib.sha256(raw).hexdigest() == payload["part_sha256"]
        offset, total = payload["offset"], payload["total_bytes"]
        assert self.total in (None, (total, payload["total_sha256"]))
        self.total = (total, payload["total_sha256"])
        reused = offset in self.parts
        if reused:
            assert self.parts[offset] == raw
        else:
            if offset != self.committed():
                return {"ok": False, "error": {"code": "text_result_refused"}}
            self.parts[offset] = raw
        committed = self.committed()
        if committed == total and not self.complete:
            whole = b"".join(raw for _, raw in sorted(self.parts.items()))
            assert hashlib.sha256(whole).hexdigest() == payload["total_sha256"]
            self.assembled, self.complete = whole.decode("utf-8"), True
        done = self.complete or self.early_complete
        if self.short_commit_call == len(self.calls) - 1:
            committed -= 1  # answers one byte short for this call only
        return {"ok": True, "text_result": {
            "stored": True, "reused": reused, "state": "content" if done else "part",
            "content_present": done,
            "committed_bytes": committed - (1 if self.forget_commit else 0),
            "next_offset": committed - (1 if self.forget_commit else 0), "eof": done}}


def _config():
    return OutboundTransportConfig(
        endpoint=OutboundBrokerEndpoint(
            endpoint_ref="broker.text.9124", url="https://broker.example.test/",
            mode=OutboundTransportMode.HTTPS_LONG_POLL,
        ),
    )


def _publisher(broker):
    return LocalAgentTextResultPublisher(transport=broker, config=_config())


class BoundTests(unittest.TestCase):
    def test_the_default_bound_is_one_record_and_unchanged(self):
        self.assertIsInstance(_build(b"x" * MAX_VERIFIED_TEXT_RESULT_BYTES), VerifiedTextResult)
        with self.assertRaises(VerifiedTextResultRefused):
            _build(b"x" * (MAX_VERIFIED_TEXT_RESULT_BYTES + 1))

    def test_an_explicit_bound_lets_a_larger_text_continue_across_the_part_boundaries(self):
        for size in (769, 770, TEXT_PART_BYTES - 1, TEXT_PART_BYTES, TEXT_PART_BYTES + 1,
                     2 * TEXT_PART_BYTES, len(GOLDEN)):
            raw = (GOLDEN * 2)[:size]
            for bound in (None, 10**7):
                result = _build(raw, max_bytes=bound)
                self.assertIsInstance(result, ContinuedTextResult, size)
                self.assertEqual(result.content_bytes, size)
                self.assertEqual(result.content_sha256, hashlib.sha256(raw).hexdigest())
                self.assertEqual(result.part_count, -(-size // TEXT_PART_BYTES))

    def test_a_text_that_fits_one_record_stays_one_record_whatever_the_bound(self):
        for bound in (None, 10**7, 768):
            self.assertIsInstance(_build(b"x" * 768, max_bytes=bound), VerifiedTextResult)

    def test_an_explicit_bound_is_still_enforced_never_truncated(self):
        self.assertIsInstance(_build(b"x" * 1000, max_bytes=1000), ContinuedTextResult)
        with self.assertRaises(VerifiedTextResultRefused):
            _build(b"x" * 1001, max_bytes=1000)

    def test_the_grade_table_decides_the_bound_a_member_none_for_an_administrator(self):
        member = MEMBER_LIMITS.read_max_bytes
        self.assertIsInstance(_build(b"y" * member, max_bytes=member), ContinuedTextResult)
        with self.assertRaises(VerifiedTextResultRefused):
            _build(b"y" * (member + 1), max_bytes=member)
        self.assertIsNone(ADMIN_LIMITS.read_max_bytes)
        beyond = _build(b"y" * (member + 1), max_bytes=ADMIN_LIMITS.read_max_bytes)
        self.assertEqual(beyond.content_bytes, member + 1)

    def test_a_large_text_is_still_never_repaired_or_transcoded(self):
        for raw in (b"x" * 5000 + b"\xff" + b"x" * 5000, b"x" * 5000 + b"\x00" + b"x" * 5000):
            with self.assertRaises(VerifiedTextResultRefused):
                _build(raw, max_bytes=None)

    def test_a_continued_result_cannot_be_built_for_a_text_that_fits_one_record(self):
        with self.assertRaises(VerifiedTextResultRefused):
            ContinuedTextResult(
                content_utf8="small", content_sha256=hashlib.sha256(b"small").hexdigest(),
                content_bytes=5, **CORRELATION)


class PartsTests(unittest.TestCase):
    def test_the_golden_vector_pins_the_wire_shape(self):
        result = _build(GOLDEN, max_bytes=None)
        payloads = list(result.part_payloads())
        self.assertEqual(result.content_sha256, GOLDEN_TOTAL_SHA)
        self.assertEqual(len(payloads), len(GOLDEN_PARTS))
        for payload, (offset, size, digest) in zip(payloads, GOLDEN_PARTS):
            self.assertEqual(frozenset(payload), PART_KEYS)
            self.assertEqual(
                (payload["state"], payload["offset"], payload["part_bytes"], payload["part_sha256"]),
                ("part", offset, size, digest))
            self.assertEqual(payload["total_bytes"], len(GOLDEN))
            self.assertEqual(payload["total_sha256"], GOLDEN_TOTAL_SHA)
            self.assertEqual(base64.b64decode(payload["part_b64"]), GOLDEN[offset:offset + size])
        self.assertEqual([p["eof"] for p in payloads], [False, False, True])

    def test_the_parts_rebuild_the_whole_to_the_last_byte(self):
        raw = ("가나다라마바사 오늘의 파일\n" * 4000).encode("utf-8")  # parts split inside a character
        self.assertNotEqual(len(raw) % TEXT_PART_BYTES, 0)
        payloads = list(_build(raw, max_bytes=None).part_payloads())
        self.assertGreater(len(payloads), 1)
        position = 0
        for payload in payloads:
            self.assertEqual(payload["offset"], position)
            self.assertLessEqual(payload["part_bytes"], TEXT_PART_BYTES)
            position += payload["part_bytes"]
        self.assertEqual(position, len(raw))
        whole = b"".join(base64.b64decode(p["part_b64"]) for p in payloads)
        self.assertEqual(whole, raw)
        self.assertEqual(whole[-1:], raw[-1:])
        self.assertEqual(hashlib.sha256(whole).hexdigest(), payloads[-1]["total_sha256"])
        self.assertEqual(whole.decode("utf-8"), raw.decode("utf-8"))

    def test_a_full_part_stays_well_inside_the_device_request_bound(self):
        from kagent.local_agent_control_plane_https import _MAX_HTTP_REQUEST_BYTES

        full = next(_build(GOLDEN, max_bytes=None).part_payloads())
        wire = {"binding_ref": "b" * 256, "credential_b64": base64.b64encode(b"c" * 512).decode(), **full}
        # Even encoded twice over (the device HTTP wrapper carries the body as base64).
        self.assertLess(len(json.dumps(wire).encode("utf-8")) * 2, _MAX_HTTP_REQUEST_BYTES)

    def test_a_resume_must_start_at_a_part_boundary_inside_the_text(self):
        result = _build(GOLDEN, max_bytes=None)
        self.assertEqual(next(result.part_payloads(TEXT_PART_BYTES))["offset"], TEXT_PART_BYTES)
        for bad in (1, TEXT_PART_BYTES + 5, -TEXT_PART_BYTES, len(GOLDEN), 10**9, True, "0"):
            with self.assertRaises(VerifiedTextResultRefused):
                next(result.part_payloads(bad))


class ContinuationDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.result = _build(GOLDEN, max_bytes=None)

    def _deliver(self, broker, **options):
        return _publisher(broker).deliver(
            binding_ref="binding-1", credential=CREDENTIAL, result=self.result, **options)

    def test_769_bytes_arrive_with_the_whole_digest_and_the_last_byte(self):
        raw = b"a" * 768 + b"Z"
        result = _build(raw, max_bytes=None)
        broker = ContractBroker()
        receipt = _publisher(broker).deliver(
            binding_ref="binding-1", credential=CREDENTIAL, result=result)
        self.assertTrue(receipt["content_present"])
        self.assertEqual(broker.assembled.encode("utf-8"), raw)
        self.assertTrue(broker.assembled.endswith("Z"))
        self.assertEqual(hashlib.sha256(broker.assembled.encode("utf-8")).hexdigest(), result.content_sha256)

    def test_every_part_goes_in_order_and_the_last_one_completes_the_result(self):
        broker = ContractBroker()
        receipt = self._deliver(broker)
        self.assertEqual([c["offset"] for c in broker.calls], [o for o, _, _ in GOLDEN_PARTS])
        self.assertEqual(broker.states, ["part"] * 3)
        self.assertEqual((receipt["state"], receipt["content_present"], receipt["eof"]), ("content", True, True))
        self.assertEqual(receipt["committed_bytes"], len(GOLDEN))
        self.assertEqual(broker.assembled.encode("utf-8"), GOLDEN)

    def test_a_failed_request_resumes_at_the_part_the_broker_reported(self):
        broker = ContractBroker(fail_on=1)  # the second part's request fails
        with self.assertRaises(OSError):
            self._deliver(broker)
        self.assertEqual(broker.committed(), TEXT_PART_BYTES)
        broker.fail_on = None
        receipt = self._deliver(broker, start_offset=broker.committed())
        self.assertTrue(receipt["content_present"])
        self.assertEqual(broker.assembled.encode("utf-8"), GOLDEN)

    def test_a_replay_from_the_start_is_inert_for_the_parts_already_stored(self):
        broker = ContractBroker()
        self._deliver(broker)
        stored = dict(broker.parts)
        again = _publisher(broker).replay(
            binding_ref="binding-1", credential=CREDENTIAL, result=self.result)
        self.assertTrue(again["content_present"])
        self.assertEqual(broker.parts, stored)

    def test_a_part_the_broker_refused_stops_the_delivery(self):
        broker = ContractBroker()
        with self.assertRaises(VerifiedTextResultRefused):
            self._deliver(broker, start_offset=TEXT_PART_BYTES)  # out of order for this broker
        self.assertEqual(len(broker.calls), 1)

    def test_a_broker_that_does_not_hold_the_last_byte_is_not_believed(self):
        for broker in (ContractBroker(forget_commit=True), ContractBroker(early_complete=True)):
            with self.assertRaises(VerifiedTextResultRefused):
                self._deliver(broker)

    def test_a_broker_that_under_commits_a_middle_part_is_not_believed(self):
        broker = ContractBroker(short_commit_call=0)
        with self.assertRaises(VerifiedTextResultRefused):
            self._deliver(broker)
        self.assertEqual(len(broker.calls), 1)

    def test_the_one_record_path_is_byte_for_byte_what_it_was(self):
        result = _build(b"small text\n")
        broker = ContractBroker()
        broker_calls = []

        class _OneRecord:
            def post(self, *, config, operation, payload, timeout_seconds):
                broker_calls.append(dict(payload))
                return {"ok": True, "text_result": {
                    "stored": True, "reused": False, "state": "content", "content_present": True}}

        _publisher(_OneRecord()).deliver(binding_ref="binding-1", credential=CREDENTIAL, result=result)
        self.assertEqual(broker_calls[0]["state"], "content")
        self.assertEqual(broker_calls[0]["content_bytes"], 11)
        self.assertEqual(broker.calls, [])
        with self.assertRaises(VerifiedTextResultRefused):  # a one-record result cannot resume
            _publisher(_OneRecord()).deliver(
                binding_ref="binding-1", credential=CREDENTIAL, result=result, start_offset=1)


class _MeshPort:
    def __init__(self, raw):
        self.raw = raw
        self.calls = []

    def read_bytes(self, *, node_ref, file_path, timeout_seconds, max_bytes=None):
        self.calls.append({"max_bytes": max_bytes})
        return self.raw


class _TrialMaterial:
    def __init__(self, source, port):
        self._source = source
        self._port = port

    def target_for_admitted_command(self, **kwargs):
        return self._source.target_for_admitted_command(**kwargs)

    def read_port(self):
        return self._port


class ReaderTests(unittest.TestCase):
    def _reader(self, raw, broker=None):
        self.broker = broker or ContractBroker()
        self.port = _MeshPort(raw)
        return MeshCentralVerifiedTextReader(publisher=_publisher(self.broker), port=self.port)

    def _read(self, reader, **options):
        return reader.read_verified_result(
            node_ref="node.9124", file_path=r"C:\Trial\big.txt", **CORRELATION, **options)

    def test_left_alone_a_text_above_one_record_is_still_refused(self):
        reader = self._reader(GOLDEN)
        with self.assertRaises(VerifiedTextResultRefused):
            self._read(reader)
        self.assertEqual(self.port.calls[0]["max_bytes"], MAX_READ_ENVELOPE_BYTES)

    def test_an_administrator_read_has_no_bound_and_a_member_read_has_the_grade_value(self):
        reader = self._reader(GOLDEN)
        admin = self._read(reader, max_bytes=ADMIN_LIMITS.read_max_bytes)
        self.assertIsInstance(admin, ContinuedTextResult)
        self.assertIsNone(self.port.calls[-1]["max_bytes"])
        member = self._read(reader, max_bytes=MEMBER_LIMITS.read_max_bytes)
        self.assertEqual(member.content_sha256, GOLDEN_TOTAL_SHA)
        self.assertEqual(self.port.calls[-1]["max_bytes"], MEMBER_LIMITS.read_max_bytes)
        with self.assertRaises(VerifiedTextResultRefused):
            self._read(reader, max_bytes=len(GOLDEN) - 1)

    def test_declare_then_read_then_deliver_the_parts(self):
        reader = self._reader(GOLDEN)
        stored, result = reader.execute_verified_read(
            binding_ref="binding-1", credential=CREDENTIAL, node_ref="node.9124",
            file_path=r"C:\Trial\big.txt", max_bytes=None, **CORRELATION)
        self.assertEqual(stored["state"], "pending")
        self.assertEqual(self.broker.states, ["pending"])
        reader.deliver(binding_ref="binding-1", credential=CREDENTIAL, result=result)
        self.assertEqual(self.broker.states, ["pending", "part", "part", "part"])
        self.assertEqual(self.broker.assembled.encode("utf-8"), GOLDEN)


NODE = "node.trial.com1"
FILE = r"C:\Trial\meshcentral-padiem-trial.txt"
ROOT_REF = "root.docs"
PATH_RELATIVE = r"notes\report.txt"


class LaneTests(unittest.TestCase):
    """The real lane over the modeled broker: a read bound given to the lane reaches the read."""

    def _lane(self, raw, *, verified_admin=None, **lane_options):
        self.broker = ContractBroker()
        self.port = _MeshPort(raw)
        proof = OwnerTxtApprovalProof(
            owner_id="owner-1", workspace_id="ws-1", device_id="device-1", binding_ref="binding-1",
            credential_generation=1, consent_id="consent-1", run_id="run-conversation-1")
        self.issued = mint_txt_read_receipt(
            approval=proof, root_ref=ROOT_REF, path_relative=PATH_RELATIVE, now=NOW,
            executable_path=r"C:\Program Files\Padiem\resident.exe")
        self.binding = DeviceBinding(
            device_id="device-1", binding_ref="binding-1", account_ref="acc-1",
            workspace_ref="ws-1", credential_ref="cred-1", credential_generation=1,
            issued_at=NOW - timedelta(hours=1), credential_expires_at=NOW + timedelta(hours=1),
            state=DeviceLifecycle.ONLINE)
        self.command = DeviceCommandEnvelope(
            command_id=self.issued["receipt"]["command_id"], run_id="run-conversation-1",
            tool_request_ref=self.issued["tool_request_ref"], binding_ref="binding-1",
            sequence=1, issued_at=NOW, expires_at=NOW + timedelta(minutes=5), revision_ref="revision-1")
        self.admitted = AdmittedTextReadContext(
            admission_ref="admission-1", evidence_ref=self.issued["receipt"]["evidence_ref"],
            request_id=self.issued["material"]["request_id"], command_fingerprint=FINGERPRINT,
            admitted_at=NOW + timedelta(seconds=5))
        source = SingleFileMeshCentralTrialTargetSource(target=MeshCentralTrialTextTarget(
            node_ref=NODE, file_path=FILE, root_ref=ROOT_REF, path_relative=PATH_RELATIVE))
        reader = MeshCentralVerifiedTextReader(
            publisher=_publisher(self.broker), port=self.port)
        if verified_admin is not None:
            return compose_meshcentral_verified_text_delivery(
                material=_TrialMaterial(source, self.port), config=_config(),
                transport=self.broker, verified_admin=verified_admin,
            )
        return MeshCentralResidentTextLane(
            source=source, reader=reader, **lane_options)

    def _run(self, lane):
        assert lane.declare_pending_for_admitted(
            binding=self.binding, command=self.command, admitted=self.admitted,
            credential=CREDENTIAL, receipt=self.issued["material"]["p01_approval_payload"]) is True
        execution = AdmittedLocalCommandExecutionReceipt(
            admission_ref="admission-1", command_id=self.command.command_id,
            tool_request_ref=self.issued["tool_request_ref"], sequence=1, session_id="session-1",
            binding_ref="binding-1", request_id=self.issued["material"]["request_id"],
            run_id="run-conversation-1", request_fingerprint=FINGERPRINT,
            assembly_ref="assembly-1", authorization_ref="authorization-1",
            termination=WindowsExecutionTermination.EXITED, revision_ref="revision-1", exit_code=0)
        read = lane.observe_approved_read(
            binding=self.binding, command=self.command, execution=execution)
        ack = ControlPlaneAdmittedExecutionReceipt(
            execution=execution, evidence_ref="evidence-ack-1",
            acknowledged_at=NOW + timedelta(seconds=10))
        return read, lane.on_acknowledged(
            binding=self.binding, command=self.command, receipt=ack, credential=CREDENTIAL)

    def _run_bounded(self, lane):
        outcome = {}

        def run():
            try:
                outcome["value"] = self._run(lane)
            except BaseException as exc:
                outcome["error"] = exc

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(2)
        self.assertFalse(thread.is_alive(), "verified text lane did not finish within 2 seconds")
        if "error" in outcome:
            raise outcome["error"]
        return outcome["value"]

    def test_the_lane_default_still_refuses_a_text_above_one_record(self):
        lane = self._lane(b"a" * 768 + b"Z")
        with self.assertRaises(VerifiedTextResultRefused):
            self._run(lane)
        self.assertEqual(self.broker.states, ["pending"])

    def test_a_lane_given_the_administrator_bound_delivers_a_large_text_part_by_part(self):
        lane = self._lane(GOLDEN, read_max_bytes=None)
        read, delivery = self._run(lane)
        self.assertEqual(self.broker.states, ["pending", "part", "part", "part"])
        self.assertEqual(self.port.calls[0]["max_bytes"], None)
        self.assertEqual(self.broker.assembled.encode("utf-8"), GOLDEN)
        safe = delivery.safe_dict()
        self.assertTrue(safe["content_present"])
        self.assertEqual(safe["content_sha256"], GOLDEN_TOTAL_SHA)
        self.assertEqual(safe["content_bytes"], len(GOLDEN))

    def test_the_composed_verified_admin_lane_delivers_every_byte_within_the_time_limit(self):
        lane = self._lane(GOLDEN, verified_admin=True)
        read, delivery = self._run_bounded(lane)
        self.assertIsInstance(read, ContinuedTextResult)
        self.assertIsNone(self.port.calls[0]["max_bytes"])
        self.assertEqual(self.broker.states, ["pending", "part", "part", "part"])
        self.assertEqual(self.broker.assembled.encode("utf-8"), GOLDEN)
        self.assertEqual(self.broker.assembled.encode("utf-8")[-1:], GOLDEN[-1:])
        self.assertEqual(delivery.safe_dict()["content_sha256"], GOLDEN_TOTAL_SHA)

    def test_the_composed_member_lane_keeps_the_current_grade_bound(self):
        lane = self._lane(GOLDEN, verified_admin=False)
        read, delivery = self._run_bounded(lane)
        self.assertIsInstance(read, ContinuedTextResult)
        self.assertEqual(self.port.calls[0]["max_bytes"], MEMBER_LIMITS.read_max_bytes)
        self.assertEqual(self.broker.assembled.encode("utf-8"), GOLDEN)
        self.assertEqual(delivery.safe_dict()["content_bytes"], len(GOLDEN))

    def test_a_large_pc_edit_account_report_reaches_verified_action_for_each_grade(self):
        after = b"after\n" + b"n" * 4096
        digest = hashlib.sha256(after).hexdigest()
        account = {
            "ok": True, "op": "edit", "target": "notes.txt",
            "backup": "backup/notes.txt", "bytes": len(after),
            "line_start": 1, "line_end": 1,
            "before_context": "b" * 2048, "after_context": "a" * 2048,
            "replacement_count": 1, "truncated": True, "newline_converted": False,
            "edit_expected_sha256": digest,
            "verification": {
                "version": 1, "status": "observed", "source_exists": True,
                "target_exists": True, "target_is_file": True,
                "target_bytes": len(after), "target_sha256": digest,
                "backup_exists": True, "backup_is_file": True, "edit_verified": True,
            },
        }
        encoded = base64.b64encode(json.dumps(
            account, ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")).decode("ascii")
        report = ("PADIEM_PC_ACCOUNT=" + encoded).encode("utf-8")
        self.assertGreater(len(report), MAX_VERIFIED_TEXT_RESULT_BYTES)

        for verified_admin, expected_bound in (
            (True, ADMIN_LIMITS.read_max_bytes),
            (False, MEMBER_LIMITS.read_max_bytes),
        ):
            with self.subTest(verified_admin=verified_admin):
                lane = self._lane(report, verified_admin=verified_admin)
                read, delivery = self._run_bounded(lane)
                self.assertIsInstance(read, ContinuedTextResult)
                self.assertEqual(self.port.calls[0]["max_bytes"], expected_bound)
                assembled = self.broker.assembled.encode("utf-8")
                self.assertEqual(assembled, report)
                self.assertEqual(assembled[-1:], report[-1:])
                self.assertEqual(delivery.safe_dict()["content_bytes"], len(report))

                prefix, payload = assembled.decode("utf-8").split("=", 1)
                self.assertEqual(prefix, "PADIEM_PC_ACCOUNT")
                decoded = json.loads(base64.b64decode(payload, validate=True))
                verification = verify_pc_action(
                    operation="edit", path="notes.txt",
                    extra={"old_text": "old", "new_text": "new", "replace_all": False},
                    account=decoded, state="done", termination="no_exit_code", exit_code=None,
                )
                self.assertEqual(verification["status"], "verified")
                self.assertEqual(verification["label"], "검증됨")
                observation = mutation_observation(
                    verification=verification, account=decoded,
                    final={"termination": "no_exit_code", "exit_code": None},
                )
                self.assertTrue(observation["execution_confirmed"])

    def test_a_lane_given_a_member_bound_refuses_beyond_it(self):
        lane = self._lane(GOLDEN, read_max_bytes=len(GOLDEN) - 1)
        with self.assertRaises(VerifiedTextResultRefused):
            self._run(lane)
        self.assertEqual(self.broker.states, ["pending"])


if __name__ == "__main__":
    unittest.main()
