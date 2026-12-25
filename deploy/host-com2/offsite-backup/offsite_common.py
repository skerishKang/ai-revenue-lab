"""Shared contract for the offsite-backup modules.

Only names are kept here: every module imports the same constants and the same
two error types, so the entry point keeps re-exporting exactly the objects the
tests, the unit and the restore script have always used.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone

ENDPOINT_ENV = "OFFSITE_R2_ENDPOINT"
BUCKET_ENV = "OFFSITE_R2_BUCKET"
TOKEN_ID_FILE_ENV = "OFFSITE_R2_TOKEN_ID_FILE"
TOKEN_SECRET_FILE_ENV = "OFFSITE_R2_TOKEN_SECRET_FILE"
KEY_FILE_ENV = "COM2_OFFSITE_KEY_FILE"
KEY_ID_ENV = "COM2_OFFSITE_KEY_ID"
R2_DIR_ENV = "OFFSITE_R2_DIR"  # local double for rehearsal; never set on COM2
STATE_DIR_ENV = "OFFSITE_STATE_DIR"
GENERATIONS_DIR_ENV = "OFFSITE_D1_GENERATIONS_DIR"
MOUNT_ROOT_ENV = "OFFSITE_D1_MOUNT_ROOT"
RUNTIME_POINTER_ENV = "OFFSITE_D1_RUNTIME_POINTER"
GENERATION_OPS_ENV = "OFFSITE_GENERATION_OPS_PATH"
MESH_SWITCH_ENV = "OFFSITE_MESH_BACKUP"  # "on" adds the mesh target; anything else leaves it out
PREFIX = "offsite/v1"
MAX_AGE_HOURS = 26
RETRY_ATTEMPTS = 2

#: systemd only keeps units in these directories; their presence is what says
#: "this service is installed here", as opposed to absent on this host.
UNIT_DIRS = ("/etc/systemd/system", "/run/systemd/system", "/usr/lib/systemd/system")

#: The published D1 generation id, as `refresh_d1.py` names it.
GENERATION_ID_FORMATS = ("%Y%m%dT%H%M%S%fZ", "%Y%m%dT%H%M%SZ")

STATUS_OK = "OK"
STATUS_FAIL = "FAIL"
STATUS_NOT_INSTALLED = "NOT_INSTALLED"
STATUS_UNKNOWN = "UNKNOWN"

#: Where WSL sees the generation the 04:20 Windows task publishes. Read-only:
#: this tool never writes into a generation directory.
DEFAULT_GENERATIONS_DIR = (
    "/mnt/d/PADIEM-Servers/infrastructure/storage-migration/snapshots/generations"
)
#: Evidence that this host is the machine expected to hold the D1 pair: the Windows
#: drive is mounted. Absent drive is a NOT_INSTALLED report; a mounted drive with no
#: published generation is a FAIL, because that pair is the data we are protecting.
DEFAULT_D1_MOUNT_ROOT = "/mnt/d"

#: `pg_restore --list` reads the archive's table of contents only; it connects to nothing.
DUMP_LIST_TIMEOUT = 120


class OffsiteError(RuntimeError):
    pass


class SourceUnresolved(Exception):
    """One service's backupable file could not be named; carries its status."""

    def __init__(self, status: str, reason: str):
        super().__init__(reason)
        self.status = status
        self.reason = reason


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
