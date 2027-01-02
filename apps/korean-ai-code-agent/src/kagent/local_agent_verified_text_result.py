"""#4139 — the Windows device side of the canonical verified TXT result.

The broker half of this contract is LOCAL1's #4705 canonical store
(``local_agent_broker_text_results.BrokerTextResultStore``): exactly one device
route and two closed wire shapes. This module is the *producer/sender* half —
the call the Windows Resident makes to hand a real, already-authorized PC text
read back to the conversation. There is no second TXT upload path.

    ONE_DEVICE_ROUTE=/text-result · SECOND_TXT_UPLOAD_PATH=0
    GENERIC_STDOUT_TRUSTED=0 · TRUNCATION_AS_COMPLETENESS=0
    NEW_CREDENTIAL=0 · NEW_BROKER=0 · NEW_DEVICE_AUTH=0

Wire contract, byte-identical to #4705's ``record()`` schema:

* ``declared`` state — exactly ``contract_version``, ``command_id``, ``run_id``,
  ``request_fingerprint``, ``state="pending"``. It exists so the Claw reader can
  answer "this command *is* a text read, the body is still coming" instead of
  reconstructing a terminal-only message, so it is sent before the body.
* ``content`` state — the same five keys plus ``content_utf8``,
  ``content_sha256`` (lowercase SHA-256 of the *actual* UTF-8 bytes) and
  ``content_bytes`` (that byte count, at most 768).

Both states post to the same authenticated device route with the canonical
device credential, so the broker verifies the binding, the credential
generation and the successful acknowledged execution of this exact command
before any payload is treated as a result. The device asserts only the command
it is reporting, that command's admitted request fingerprint, and the bytes.

The 768-byte bound is the one-record bound: a body larger than the caller's bound is
**refused**, never truncated — a truncated body labelled complete would be a false
claim about a customer's file.

#9124 item 18: a body larger than one record, within the caller's bound (administrator:
none, member: the grade table), is sent as ``part`` records on the same route, in order,
each with its byte offset, its own digest and the digest and size of the whole. The
broker completes the result only when the parts cover every byte up to the last, the
whole digest matches and the whole is strict UTF-8; a retry replays the stored parts
inertly or resumes from the offset the broker reports. The one-record shape and the
default bound (768) are unchanged: nothing larger is ever sent unless the caller named
a bound that allows it.
"""

from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass
from typing import Any, Iterator

from .contracts import ContractError
from .local_agent_control_plane_https import (
    ControlPlaneHttpsOperation,
    PinnedHttpsJsonRequestPort,
)
from .local_agent_secure_transport import OutboundTransportConfig

#: The one canonical device route this lane may use. Mirrors
#: ``local_agent_broker_text_results.TEXT_RESULT_DEVICE_ROUTE`` in #4705.
TEXT_RESULT_DEVICE_ROUTE = "/text-result"
#: Mirrors ``local_agent_broker_text_results.TEXT_RESULT_WIRE_VERSION``.
TEXT_RESULT_CONTRACT_VERSION = "claw-local-agent-text-result.v1"
#: Mirrors #4705's ``MAX_TEXT_RESULT_BYTES`` and the merged consumer's bound.
MAX_VERIFIED_TEXT_RESULT_BYTES = 768  # tier-limit-keep: 4 one-record wire body; larger authorized text uses part/eof
#: The only control characters a staged body may carry.
_SAFE_CONTROL_CHARACTERS = "\n\r\t"

STATE_PENDING = "pending"
STATE_CONTENT = "content"
#: One piece of a body that does not fit one record (#9124 item 18).
STATE_PART = "part"
#: Mirrors ``local_agent_broker_text_results.TEXT_PART_BYTES``.
TEXT_PART_BYTES = 48 * 1024  # tier-limit-keep: 3 transport part size kept under the device HTTP request bound; the text size is not capped


class _SingleRecordBound:
    """The default bound: one record (768 bytes). Not a number, so an explicit
    caller bound is never mistaken for it."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "SINGLE_RECORD"


SINGLE_RECORD = _SingleRecordBound()

#: Byte-identical to the broker's own ``safe_ref`` pattern, so a reference this
#: sender accepts is never one the canonical route must refuse.
_SAFE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@+\-]{0,255}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

_NO_CONTENT_KEYS = frozenset(
    {"contract_version", "command_id", "run_id", "request_fingerprint", "state"}
)
_CONTENT_KEYS = _NO_CONTENT_KEYS | frozenset(
    {"content_utf8", "content_sha256", "content_bytes"}
)
_PART_KEYS = _NO_CONTENT_KEYS | frozenset({
    "offset", "part_b64", "part_bytes", "part_sha256", "eof",
    "total_bytes", "total_sha256",
})
#: The broker's own answer for one staged result (#4705 ``record()``).
_STORED_KEYS = frozenset({"stored", "reused", "state", "content_present"})
#: ...and for one part: where the contiguous stored prefix now ends.
_PART_STORED_KEYS = _STORED_KEYS | frozenset({"committed_bytes", "next_offset", "eof"})


class VerifiedTextResultRefused(ValueError):
    """Bounded local refusal. Never carries document content or credentials."""


def _ref(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or _SAFE_REF_RE.fullmatch(value) is None:
        raise VerifiedTextResultRefused(f"{field_name} must be a bounded safe reference")
    return value


def _digest(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise VerifiedTextResultRefused(f"{field_name} must be lowercase SHA-256")
    return value


def bounded_utf8_text(content: Any, max_bytes: int | None = MAX_VERIFIED_TEXT_RESULT_BYTES) -> str:
    """Validate one real text read against the caller's bound.

    Strict UTF-8, at most ``max_bytes`` bytes once encoded (default: the one-record
    bound, ``MAX_VERIFIED_TEXT_RESULT_BYTES``; ``None``: no bound), and no control
    characters besides newline, carriage return and tab. An oversized read is
    refused: nothing here truncates.
    """
    if not isinstance(content, str):
        raise VerifiedTextResultRefused("verified file text must be text")
    try:
        raw = content.encode("utf-8")
    except UnicodeEncodeError:
        raise VerifiedTextResultRefused("verified file text is not UTF-8 encodable") from None
    if max_bytes is not None and len(raw) > max_bytes:
        raise VerifiedTextResultRefused("verified file text exceeds the bounded size")
    if any(ord(character) < 32 and character not in _SAFE_CONTROL_CHARACTERS for character in content):
        raise VerifiedTextResultRefused("verified file text carries a control character")
    return content


def decode_bounded_utf8_content(
    content: Any, max_bytes: int | None = MAX_VERIFIED_TEXT_RESULT_BYTES,
) -> str:
    """Decode the *actual bytes* read from the authorized file, or refuse.

    The bytes are the authority: a file that is not UTF-8, or that is larger
    than the bound, is refused rather than repaired, transcoded or truncated.
    The bound is the caller's: the one-record 768 by default, the grade table's
    for a member, ``None`` for an administrator (#9124 item 18).
    """
    if not isinstance(content, (bytes, bytearray)):
        raise VerifiedTextResultRefused("verified file read must return bytes")
    raw = bytes(content)
    if max_bytes is not None and len(raw) > max_bytes:
        raise VerifiedTextResultRefused("verified file text exceeds the bounded size")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        # A Notepad file from the cp949 days is text too: read it as cp949 and
        # hand the model correct Korean. Real binary bytes keep the refusal.
        legacy = _cp949_text(raw)
        if legacy is None:
            raise VerifiedTextResultRefused("verified file text is not UTF-8") from None
        text = legacy
    return bounded_utf8_text(text, None)


def _cp949_text(raw: bytes) -> str | None:
    if not raw or b"\x00" in raw:
        return None
    try:
        text = raw.decode("cp949")
    except UnicodeDecodeError:
        return None
    if any(ord(ch) < 32 and ch not in "\n\r\t" for ch in text):
        return None
    return text


@dataclass(frozen=True, slots=True)
class VerifiedTextResult:
    """One bounded text read, correlated to the command that produced it."""

    command_id: str
    run_id: str
    request_fingerprint: str
    content_utf8: str
    content_sha256: str
    content_bytes: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "command_id", _ref(self.command_id, "command_id"))
        object.__setattr__(self, "run_id", _ref(self.run_id, "run_id"))
        object.__setattr__(
            self, "request_fingerprint",
            _digest(self.request_fingerprint, "request_fingerprint"),
        )
        object.__setattr__(self, "content_utf8", bounded_utf8_text(self.content_utf8))
        raw = self.content_utf8.encode("utf-8")
        if self.content_bytes != len(raw):
            raise VerifiedTextResultRefused("verified file text byte count mismatch")
        if self.content_sha256 != hashlib.sha256(raw).hexdigest():
            raise VerifiedTextResultRefused("verified file text digest mismatch")

    def pending_payload(self) -> dict[str, Any]:
        """The declaration the reader needs *before* the body arrives."""
        return {
            "contract_version": TEXT_RESULT_CONTRACT_VERSION,
            "command_id": self.command_id,
            "run_id": self.run_id,
            "request_fingerprint": self.request_fingerprint,
            "state": STATE_PENDING,
        }

    def content_payload(self) -> dict[str, Any]:
        """The body, with the digest and byte count of the actual bytes."""
        return {
            **self.pending_payload(),
            "state": STATE_CONTENT,
            "content_utf8": self.content_utf8,
            "content_sha256": self.content_sha256,
            "content_bytes": self.content_bytes,
        }

    def safe_dict(self) -> dict[str, Any]:
        """Operational projection. Never the document body."""
        return {
            "contract_version": TEXT_RESULT_CONTRACT_VERSION,
            "route": TEXT_RESULT_DEVICE_ROUTE,
            "command_id": self.command_id,
            "run_id": self.run_id,
            "request_fingerprint": self.request_fingerprint,
            "content_bytes": self.content_bytes,
            "content_sha256": self.content_sha256,
            "content_present": True,
            "generic_stdout_trusted": False,
            "truncated_as_complete": False,
        }


@dataclass(frozen=True, slots=True)
class ContinuedTextResult:
    """One text read larger than one record, to be sent as ordered parts (#9124 item 18).

    Same correlation and the same whole-body digest and byte count a
    :class:`VerifiedTextResult` carries; the body is simply too large for one
    record. The bound was applied by the caller when this was built, and nothing
    here truncates: the parts are exactly the bytes that were read, in order, each
    carrying the digest and size of the whole so the broker can refuse any part that
    does not belong to it.
    """

    command_id: str
    run_id: str
    request_fingerprint: str
    content_utf8: str
    content_sha256: str
    content_bytes: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "command_id", _ref(self.command_id, "command_id"))
        object.__setattr__(self, "run_id", _ref(self.run_id, "run_id"))
        object.__setattr__(
            self, "request_fingerprint",
            _digest(self.request_fingerprint, "request_fingerprint"),
        )
        object.__setattr__(self, "content_utf8", bounded_utf8_text(self.content_utf8, None))
        raw = self.content_utf8.encode("utf-8")
        if len(raw) <= MAX_VERIFIED_TEXT_RESULT_BYTES:
            raise VerifiedTextResultRefused("a text that fits one record is not continued")
        if self.content_bytes != len(raw):
            raise VerifiedTextResultRefused("verified file text byte count mismatch")
        if self.content_sha256 != hashlib.sha256(raw).hexdigest():
            raise VerifiedTextResultRefused("verified file text digest mismatch")

    @property
    def part_count(self) -> int:
        return -(-self.content_bytes // TEXT_PART_BYTES)

    def part_payloads(self, start_offset: int = 0) -> Iterator[dict[str, Any]]:
        """The ordered ``part`` wire records from ``start_offset`` (a part boundary)."""
        if (type(start_offset) is not int or start_offset < 0
                or start_offset >= self.content_bytes or start_offset % TEXT_PART_BYTES):
            raise VerifiedTextResultRefused("a text part can only resume at a part boundary")
        raw = self.content_utf8.encode("utf-8")
        for offset in range(start_offset, len(raw), TEXT_PART_BYTES):
            piece = raw[offset:offset + TEXT_PART_BYTES]
            yield {
                "contract_version": TEXT_RESULT_CONTRACT_VERSION,
                "command_id": self.command_id,
                "run_id": self.run_id,
                "request_fingerprint": self.request_fingerprint,
                "state": STATE_PART,
                "offset": offset,
                "part_b64": base64.b64encode(piece).decode("ascii"),
                "part_bytes": len(piece),
                "part_sha256": hashlib.sha256(piece).hexdigest(),
                "eof": offset + len(piece) == len(raw),
                "total_bytes": len(raw),
                "total_sha256": self.content_sha256,
            }

    def safe_dict(self) -> dict[str, Any]:
        """Operational projection. Never the document body."""
        return {
            "contract_version": TEXT_RESULT_CONTRACT_VERSION,
            "route": TEXT_RESULT_DEVICE_ROUTE,
            "command_id": self.command_id,
            "run_id": self.run_id,
            "request_fingerprint": self.request_fingerprint,
            "content_bytes": self.content_bytes,
            "content_sha256": self.content_sha256,
            "content_present": True,
            "continued_parts": self.part_count,
            "generic_stdout_trusted": False,
            "truncated_as_complete": False,
        }


def build_verified_text_result(
    *,
    command_id: str,
    run_id: str,
    request_fingerprint: str,
    content: Any,
    max_bytes: int | None = MAX_VERIFIED_TEXT_RESULT_BYTES,
) -> VerifiedTextResult | ContinuedTextResult:
    """Build the correlated result from the *bytes actually read*.

    ``max_bytes`` is the caller's bound: the one-record 768 by default, the grade
    table's for a member, ``None`` for an administrator. A text within one record
    stays a :class:`VerifiedTextResult`; a larger one within the bound is a
    :class:`ContinuedTextResult`. Beyond the bound it is refused, never truncated.
    """
    text = decode_bounded_utf8_content(content, max_bytes)
    raw = text.encode("utf-8")
    kind = (VerifiedTextResult if len(raw) <= MAX_VERIFIED_TEXT_RESULT_BYTES
            else ContinuedTextResult)
    return kind(
        command_id=command_id,
        run_id=run_id,
        request_fingerprint=request_fingerprint,
        content_utf8=text,
        content_sha256=hashlib.sha256(raw).hexdigest(),
        content_bytes=len(raw),
    )


class LocalAgentTextResultPublisher:
    """The one sender: existing pinned-TLS device transport, one route.

    A retry re-sends the *same* payload — the same correlation and the same
    bytes — through :meth:`deliver`/:meth:`replay`. Nothing here re-executes a
    task, re-reads a file, mints a command or invents a second route, and a
    refused or unanswered upload is never reported as content that reached Claw.
    """

    def __init__(
        self,
        *,
        transport: PinnedHttpsJsonRequestPort,
        config: OutboundTransportConfig,
    ) -> None:
        if not callable(getattr(transport, "post", None)):
            raise ContractError("trusted pinned HTTPS transport required")
        if not isinstance(config, OutboundTransportConfig):
            raise ContractError("canonical outbound transport config required")
        self._transport = transport
        self._config = config

    def _post(
        self,
        *,
        binding_ref: str,
        credential: bytes,
        payload: dict[str, Any],
        expected_state: str,
        timeout_seconds: int,
    ) -> dict[str, Any]:
        binding_ref = _ref(binding_ref, "binding_ref")
        if not isinstance(credential, bytes) or not credential:
            raise ContractError("canonical device credential required")
        if payload.get("state") != expected_state:
            raise VerifiedTextResultRefused("text result wire state mismatch")
        wire = {
            "binding_ref": binding_ref,
            "credential_b64": base64.b64encode(credential).decode("ascii"),
            **payload,
        }
        wire_keys = {STATE_CONTENT: _CONTENT_KEYS, STATE_PART: _PART_KEYS}.get(
            expected_state, _NO_CONTENT_KEYS)
        if frozenset(wire) - {"binding_ref", "credential_b64"} != wire_keys:
            raise VerifiedTextResultRefused("text result wire schema mismatch")
        response = self._transport.post(
            config=self._config,
            operation=ControlPlaneHttpsOperation.TEXT_RESULT,
            payload=wire,
            timeout_seconds=timeout_seconds,
        )
        if type(response) is not dict or response.get("ok") is not True:
            raise VerifiedTextResultRefused("broker refused the authenticated text result")
        stored = response.get("text_result")
        receipt_keys = _PART_STORED_KEYS if expected_state == STATE_PART else _STORED_KEYS
        if type(stored) is not dict or frozenset(stored) != receipt_keys:
            raise VerifiedTextResultRefused("broker text result receipt schema mismatch")
        if stored["stored"] is not True:
            raise VerifiedTextResultRefused("broker did not store the reported text state")
        if expected_state == STATE_PART:
            # A part is answered as a part, or as the finished content when it was the last.
            if stored["state"] not in (STATE_PART, STATE_CONTENT):
                raise VerifiedTextResultRefused("broker did not store the reported text state")
            return stored
        if stored["state"] != expected_state:
            raise VerifiedTextResultRefused("broker did not store the reported text state")
        if expected_state == STATE_CONTENT and stored["content_present"] is not True:
            raise VerifiedTextResultRefused("broker stored no text body")
        return stored

    def declare_pending(
        self,
        *,
        binding_ref: str,
        credential: bytes,
        command_id: str,
        run_id: str,
        request_fingerprint: str,
        timeout_seconds: int = 20,
    ) -> dict[str, Any]:
        """Declare the read before its body, so the conversation waits."""
        result = VerifiedTextResult(
            command_id=command_id,
            run_id=run_id,
            request_fingerprint=request_fingerprint,
            content_utf8="",
            content_sha256=hashlib.sha256(b"").hexdigest(),
            content_bytes=0,
        )
        return self._post(
            binding_ref=binding_ref,
            credential=credential,
            payload=result.pending_payload(),
            expected_state=STATE_PENDING,
            timeout_seconds=timeout_seconds,
        )

    def _deliver_parts(
        self,
        *,
        binding_ref: str,
        credential: bytes,
        result: ContinuedTextResult,
        start_offset: int,
        timeout_seconds: int,
    ) -> dict[str, Any]:
        """Send the parts in order; success only when the broker holds the last byte."""
        stored: dict[str, Any] = {}
        for payload in result.part_payloads(start_offset):
            stored = self._post(
                binding_ref=binding_ref, credential=credential, payload=payload,
                expected_state=STATE_PART, timeout_seconds=timeout_seconds,
            )
            end = payload["offset"] + payload["part_bytes"]
            counters = (stored["committed_bytes"], stored["next_offset"])
            if (any(type(number) is not int for number in counters)
                    or stored["committed_bytes"] != stored["next_offset"]
                    or not end <= stored["committed_bytes"] <= result.content_bytes):
                raise VerifiedTextResultRefused("broker did not commit the part's last byte")
            if stored["state"] == STATE_CONTENT:
                # The broker holds the whole body (this part may be a replay of an
                # earlier one): every byte, the last included, must be committed.
                if (stored["content_present"] is not True or stored["eof"] is not True
                        or stored["committed_bytes"] != result.content_bytes):
                    raise VerifiedTextResultRefused("broker did not complete the continued text")
            elif payload["eof"]:
                raise VerifiedTextResultRefused("broker did not complete the continued text")
            elif stored["content_present"] is not False or stored["eof"] is not False:
                raise VerifiedTextResultRefused("broker reported a continued text early")
        return stored

    def deliver(
        self,
        *,
        binding_ref: str,
        credential: bytes,
        result: VerifiedTextResult | ContinuedTextResult,
        timeout_seconds: int = 20,
        start_offset: int = 0,
    ) -> dict[str, Any]:
        """Upload the real body. Success means the broker stored it.

        A body larger than one record goes as ordered parts; ``start_offset`` resumes
        it at a part boundary the broker already holds (its receipts name it).
        """
        if isinstance(result, ContinuedTextResult):
            return self._deliver_parts(
                binding_ref=binding_ref, credential=credential, result=result,
                start_offset=start_offset, timeout_seconds=timeout_seconds,
            )
        if not isinstance(result, VerifiedTextResult) or start_offset:
            raise VerifiedTextResultRefused("canonical verified text result required")
        return self._post(
            binding_ref=binding_ref,
            credential=credential,
            payload=result.content_payload(),
            expected_state=STATE_CONTENT,
            timeout_seconds=timeout_seconds,
        )

    def replay(
        self,
        *,
        binding_ref: str,
        credential: bytes,
        result: VerifiedTextResult | ContinuedTextResult,
        timeout_seconds: int = 20,
        start_offset: int = 0,
    ) -> dict[str, Any]:
        """Retry the identical upload after a transport failure.

        Same correlation, same bytes, no re-read and no new command; the
        canonical broker treats an exact replay as inert rather than as a second
        result. A continued body resumes from ``start_offset`` (0: every stored part
        is replayed inertly and the rest is sent).
        """
        return self.deliver(
            binding_ref=binding_ref,
            credential=credential,
            result=result,
            timeout_seconds=timeout_seconds,
            start_offset=start_offset,
        )


__all__ = [
    "MAX_VERIFIED_TEXT_RESULT_BYTES",
    "SINGLE_RECORD",
    "STATE_CONTENT",
    "STATE_PART",
    "STATE_PENDING",
    "TEXT_PART_BYTES",
    "TEXT_RESULT_CONTRACT_VERSION",
    "TEXT_RESULT_DEVICE_ROUTE",
    "ContinuedTextResult",
    "LocalAgentTextResultPublisher",
    "VerifiedTextResult",
    "VerifiedTextResultRefused",
    "bounded_utf8_text",
    "build_verified_text_result",
    "decode_bounded_utf8_content",
]

SECOND_TXT_UPLOAD_PATH = False
GENERIC_STDOUT_TRUSTED = False
TRUNCATION_AS_COMPLETENESS = False
NEW_BROKER = False
NEW_DEVICE_AUTH = False
NEW_CREDENTIAL = False
