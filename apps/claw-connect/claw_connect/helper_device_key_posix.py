"""#9758 stage 1 - where a non-Windows (Termux/Linux) device keeps its key.

The Windows sibling (`helper_device_key`) seals the seed with DPAPI under a
per-user SID descriptor. There is no DPAPI off Windows, so this module is the
POSIX half of the same one-place contract (`device_key_storage` dispatches):

* One file per user, ``$XDG_DATA_HOME/padiem/device-key/helper-device-key.json``
  (``~/.local/share/padiem/device-key/...`` when XDG is unset; Termux sets
  ``HOME``, so the same path works there).
* The folder is created ``0700`` and the file ``0600``; neither may be a
  symlink, and on POSIX both must be owned by this uid with no group/other
  permission bits. Anything else is a refusal with a short code, never a
  repair attempt. (On a non-POSIX host the mode checks are best-effort only;
  production use of this module is Linux/Termux.)
* Written whole or not at all: a pending file created already ``0600`` under a
  name nothing reads, then renamed into place.
* The record carries the raw seed base64-encoded under key ``seed``. That is a
  deliberate stage-1 trade-off for Termux (the OS user is the only principal);
  the storage dispatch in `device_key_storage` is the one place a later
  Android-keystore backend replaces. Nothing from the file - seed, public key
  or node - is ever logged or put in an error.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
import secrets
import stat
from pathlib import Path
from typing import Any

from .helper_device_key import DeviceKey, DeviceKeyRefused, valid_node

KEY_FOLDER_NAME = "device-key"
KEY_FILE_NAME = "helper-device-key.json"
KEY_FILE_VERSION = 1
_FILE_KEYS = frozenset({"version", "node", "public", "seed"})
_HEX_PUBLIC = re.compile(r"[0-9a-f]{64}")


def default_key_path() -> Path:
    """The user's key file under the XDG data home (Termux: under ``$HOME``)."""
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "padiem" / KEY_FOLDER_NAME / KEY_FILE_NAME


def _uid() -> int | None:
    getuid = getattr(os, "getuid", None)
    return getuid() if getuid is not None else None


def _check_owner(path: Path) -> None:
    uid = _uid()
    if uid is None:
        return
    try:
        owner = path.stat().st_uid
    except OSError as failed:
        raise DeviceKeyRefused("device_key_unreadable") from failed
    if owner != uid:
        raise DeviceKeyRefused("device_key_folder_untrusted")


def _check_private(path: Path, *, directory: bool) -> None:
    if os.name != "posix":
        return
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError as failed:
        raise DeviceKeyRefused("device_key_unreadable") from failed
    if mode & 0o077:
        raise DeviceKeyRefused("device_key_acl_unverified")
    expected = 0o700 if directory else 0o600
    if mode != expected:
        raise DeviceKeyRefused("device_key_acl_unverified")


def _ensure_folder(folder: Path) -> None:
    if os.path.lexists(folder):
        if folder.is_symlink() or not folder.is_dir():
            raise DeviceKeyRefused("device_key_folder_untrusted")
        _check_owner(folder)
        return
    try:
        folder.parent.mkdir(parents=True, exist_ok=True)
        folder.mkdir(mode=0o700)
    except OSError as failed:
        raise DeviceKeyRefused("device_key_folder_untrusted") from failed
    if os.name == "posix":
        try:
            folder.chmod(0o700)
        except OSError as failed:
            raise DeviceKeyRefused("device_key_folder_untrusted") from failed
    _check_owner(folder)


def store_device_key_posix(path: str | os.PathLike[str] | None, *, node: str, seed: bytes) -> None:
    """Write the key file whole: ``0600`` pending file, renamed into place, read back."""
    key = DeviceKey(node=node, seed=seed)
    target = Path(path) if path is not None else default_key_path()
    folder = target.parent
    _ensure_folder(folder)
    payload = json.dumps({
        "version": KEY_FILE_VERSION,
        "node": key.node,
        "public": key.public_hex,
        "seed": base64.b64encode(seed).decode("ascii"),
    }, ensure_ascii=True, sort_keys=True).encode("utf-8")
    pending = folder / f"{target.name}.{secrets.token_hex(8)}.new"
    try:
        fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError:
            try:
                pending.unlink()
            except OSError:
                pass
            raise
        os.replace(pending, target)
    except OSError as failed:
        raise DeviceKeyRefused("device_key_write_failed") from failed
    if os.name == "posix":
        _check_private(target, directory=False)


def load_device_key_posix(path: str | os.PathLike[str] | None) -> DeviceKey:
    """The key, when the disk holds exactly what ``store_device_key_posix`` wrote."""
    target = Path(path) if path is not None else default_key_path()
    if not os.path.lexists(target):
        raise DeviceKeyRefused("device_key_missing")
    folder = target.parent
    if folder.is_symlink() or target.is_symlink():
        raise DeviceKeyRefused("device_key_folder_untrusted")
    _check_owner(folder)
    _check_owner(target)
    _check_private(folder, directory=True)
    _check_private(target, directory=False)
    try:
        record = json.loads(target.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as failed:
        raise DeviceKeyRefused("device_key_unreadable") from failed
    if (not isinstance(record, dict) or set(record) != _FILE_KEYS
            or record["version"] != KEY_FILE_VERSION or not isinstance(record["public"], str)
            or _HEX_PUBLIC.fullmatch(record["public"]) is None
            or not isinstance(record["seed"], str)
            or not valid_node(record.get("node"))):
        raise DeviceKeyRefused("device_key_unreadable")
    try:
        seed = base64.b64decode(record["seed"], validate=True)
    except (binascii.Error, ValueError) as failed:
        raise DeviceKeyRefused("device_key_unreadable") from failed
    if not seed:
        raise DeviceKeyRefused("device_key_unreadable")
    key = DeviceKey(node=record["node"], seed=seed)
    if not secrets.compare_digest(key.public_hex, record["public"]):
        raise DeviceKeyRefused("device_key_mismatch")
    return key
