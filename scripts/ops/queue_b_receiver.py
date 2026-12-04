#!/usr/bin/env python3
"""#9422: standby receiver for encrypted, B-only queue recovery archives.

Future deployment only. This is NOT a queue database or a live restore path.
An existing SSH forced-command dispatcher must route the literal request
"queue-b-snapshot-v1" here; the heartbeat's existing request must stay intact.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

MAGIC = b"PADIEM-CBE1\n"
SCHEMA = "padiem_queue_b_snapshot/v1"
MAX_PACKET_BYTES = 64 * 1024 * 1024
_BACKUP_ID = re.compile(r"\d{8}T\d{6}Z\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_KEY_ID = re.compile(rb"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")


class ReceiverRefused(Exception):
    pass


def unpack_packet(packet: bytes) -> tuple[str, bytes, str]:
    if len(packet) > MAX_PACKET_BYTES or b"\n" not in packet:
        raise ReceiverRefused("invalid_packet")
    heading, encrypted = packet.split(b"\n", 1)
    try:
        header = json.loads(heading.decode("ascii"))
    except (ValueError, UnicodeError):
        raise ReceiverRefused("invalid_header") from None
    if not isinstance(header, dict) or set(header) != {
        "schema", "backup_id", "sha256",
    } or header["schema"] != SCHEMA:
        raise ReceiverRefused("invalid_schema")
    backup_id, digest = header["backup_id"], header["sha256"]
    if not isinstance(backup_id, str) or not _BACKUP_ID.fullmatch(backup_id):
        raise ReceiverRefused("invalid_backup_id")
    if not isinstance(digest, str) or not _HASH.fullmatch(digest):
        raise ReceiverRefused("invalid_checksum")
    # The receiver never handles the plaintext or encryption key.
    if not encrypted.startswith(MAGIC) or len(encrypted) <= len(MAGIC) + 1:
        raise ReceiverRefused("unencrypted_payload")
    length = encrypted[len(MAGIC)]
    start = len(MAGIC) + 1
    if not 1 <= length <= 64 or not _KEY_ID.fullmatch(encrypted[start:start + length]):
        raise ReceiverRefused("invalid_key_identifier")
    if len(encrypted) < start + length + 12 + 16:
        raise ReceiverRefused("invalid_ciphertext")
    if hashlib.sha256(encrypted).hexdigest() != digest:
        raise ReceiverRefused("transit_checksum_mismatch")
    return backup_id, encrypted, digest


def store_packet(packet: bytes, directory: Path) -> str:
    backup_id, ciphertext, digest = unpack_packet(packet)
    if directory.is_symlink():
        raise ReceiverRefused("destination_symlink")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(directory, 0o700)
    target = directory / ("queue-b-" + backup_id + ".cbe1")
    if target.exists():
        if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == digest:
            return "QUEUE_B_STORED " + digest
        raise ReceiverRefused("generation_conflict")
    temp = None
    try:
        handle, name = tempfile.mkstemp(prefix=".queue-b-", suffix=".tmp", dir=directory)
        temp = Path(name)
        with os.fdopen(handle, "wb") as writer:
            writer.write(ciphertext)
            writer.flush()
            os.fsync(writer.fileno())
        if hashlib.sha256(temp.read_bytes()).hexdigest() != digest:
            raise ReceiverRefused("stored_checksum_mismatch")
        # Link-without-replace prevents two senders from overwriting a generation.
        try:
            os.link(temp, target)
        except FileExistsError:
            raise ReceiverRefused("generation_conflict") from None
        # Unlink the writable temporary name *before* setting the ciphertext
        # read-only. Windows cannot unlink a 0400 temporary file.
        temp.unlink()
        temp = None
        os.chmod(target, 0o400)
        if os.name != "nt":
            fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        return "QUEUE_B_STORED " + digest
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def main() -> int:
    try:
        data = sys.stdin.buffer.read(MAX_PACKET_BYTES + 1)
        destination = Path(os.environ.get(
            "PADIEM_QUEUE_B_STANDBY_ARCHIVE_DIR",
            str(Path.home() / ".oracle-mesh" / "queue-b-snapshots"),
        ))
        print(store_packet(data, destination))
        return 0
    except ReceiverRefused as exc:
        print("QUEUE_B_RECEIVER=FAILED reason=" + str(exc), file=sys.stderr)
        return 1
    except Exception:
        print("QUEUE_B_RECEIVER=FAILED reason=unexpected", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
