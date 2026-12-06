"""#9124 step 7 - where helper 0.4 keeps its per-PC key, and how it reads it back.

#9480 seals one 32-byte Ed25519 seed to whoever redeems a fresh pairing with its own
wrap key. In the helper direct-connection design that is helper 0.4 itself, running as
the signed-in user (docs/architecture/PADIEM_PC_HELPER_DIRECT_9124.md). This module is
the file that seed lives in: written once per issue or rotation, read on helper start.

* One file per Windows user, ``%LOCALAPPDATA%\\Padiem\\device-key\\helper-device-key.json``.
  The helper runs as that user (ONLOGON, Limited), so that user and nobody else is
  named: the folder is ``O:<user>D:PAI(A;OICI;FA;;;<user>)`` - the per-user receipt
  folder rule of #7564 - and the file ``O:<user>D:PAI(A;;FA;;;<user>)``. SYSTEM,
  Administrators, Users and Everyone are not named.
* The seed is sealed again with DPAPI for this user (CurrentUser scope, fixed entropy),
  so a copy of the file is useless on another PC or under another account.
* Written whole or not at all: a new file created already carrying its descriptor,
  under a name nothing reads, then renamed into place, and the descriptor the disk
  holds afterwards is read back.
* Read only when the disk holds exactly that: neither the folder nor the file is a link,
  both are owned by this user and carry exactly their descriptor, the seed opens, and
  it gives the public key the file names. Anything else is a refusal with a short code:
  the key is not used and nothing is repaired on the way.
* Nothing from the file - seed, public key or node - is ever logged or put in an error.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
import secrets
import sys
from pathlib import Path
from typing import Any

KEY_FOLDER_NAME = "device-key"
KEY_FILE_NAME = "helper-device-key.json"
KEY_FILE_VERSION = 1
#: DPAPI entropy: binds the protected seed to this one use.
DPAPI_ENTROPY = b"padiem-pc-device-key-file:v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1

#: The PC identity grammar of ``padiem_ai_core.pc_device_identity``, copied: the user
#: helper EXE carries no Core package. A parity test holds the copies equal.
PC_DEVICE_ID_PATTERN = r"^[A-Za-z0-9_.$:@+-]{1,128}$"
PC_MESH_NODE_ID_PATTERN = r"^node/[A-Za-z0-9._-]{0,64}/[A-Za-z0-9_.$:@+-]{1,128}$"
_DEVICE_ID = re.compile(PC_DEVICE_ID_PATTERN)
_MESH_NODE = re.compile(PC_MESH_NODE_ID_PATTERN)
_HEX_PUBLIC = re.compile(r"[0-9a-f]{64}")
_FILE_KEYS = frozenset({"version", "node", "public", "protected_seed"})


class DeviceKeyRefused(Exception):
    """The key cannot be used. ``code`` is a short word; it never carries key material."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def valid_node(value: Any) -> bool:
    """Whether the value is one PC identity the door accepts in its body."""
    return isinstance(value, str) and bool(_DEVICE_ID.fullmatch(value) or _MESH_NODE.fullmatch(value))


class DeviceKey:
    """The per-PC signing key and the PC identity it was issued for (#9480)."""

    __slots__ = ("node", "public_hex", "_private")

    def __init__(self, *, node: str, seed: bytes) -> None:
        if not valid_node(node):
            raise DeviceKeyRefused("device_key_node_invalid")
        # An Ed25519 seed is exactly 32 bytes; nothing else is a key.
        if type(seed) is not bytes or len(seed) != 32:
            raise DeviceKeyRefused("device_key_unreadable")
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        except ImportError as missing:
            raise DeviceKeyRefused("device_key_crypto_unavailable") from missing
        self._private = Ed25519PrivateKey.from_private_bytes(seed)
        self.public_hex = self._private.public_key().public_bytes_raw().hex()
        self.node = node

    def sign(self, message: bytes) -> bytes:
        return self._private.sign(message)

    def __repr__(self) -> str:
        return "DeviceKey(<withheld>)"


def default_key_path() -> Path:
    """The signed-in user's key file. No LOCALAPPDATA means no key."""
    local = os.environ.get("LOCALAPPDATA", "")
    if not local:
        raise DeviceKeyRefused("device_key_missing")
    return Path(local) / "Padiem" / KEY_FOLDER_NAME / KEY_FILE_NAME


def key_file_sddl(user_sid: str) -> str:
    """The key file: this user owns it, inheritance is cut, nobody else is named."""
    from .user_helper_provisioning import _require_sid

    _require_sid(user_sid)
    return f"O:{user_sid}D:PAI(A;;FA;;;{user_sid})"


# ---------------------------------------------------------------------------
# DPAPI, CurrentUser scope only.
# ---------------------------------------------------------------------------
def _dpapi(data: bytes, *, protect: bool) -> bytes:
    if sys.platform != "win32":
        raise DeviceKeyRefused("device_key_windows_only")
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    crypt32 = ctypes.WinDLL("crypt32.dll", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
    call = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    call.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob), ctypes.c_void_p,
                     ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    call.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    source = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    entropy = (ctypes.c_ubyte * len(DPAPI_ENTROPY)).from_buffer_copy(DPAPI_ENTROPY)
    pointer = ctypes.POINTER(ctypes.c_ubyte)
    data_in = _Blob(len(data), ctypes.cast(source, pointer))
    entropy_in = _Blob(len(DPAPI_ENTROPY), ctypes.cast(entropy, pointer))
    data_out = _Blob()
    if not call(ctypes.byref(data_in), None, ctypes.byref(entropy_in), None, None,
                _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(data_out)):
        raise DeviceKeyRefused("device_key_unreadable")
    try:
        return ctypes.string_at(data_out.data, data_out.size)
    finally:
        if data_out.data:
            kernel32.LocalFree(ctypes.cast(data_out.data, ctypes.c_void_p))


def _security(security: Any):
    if security is not None:
        return security
    if sys.platform != "win32":
        raise DeviceKeyRefused("device_key_windows_only")
    from .user_helper_provisioning import WindowsSecurity

    return WindowsSecurity()


def _exactly(security: Any, path: Path, sddl: str, user_sid: str) -> bool:
    from .user_helper_provisioning import _matches

    return _matches(security, path, sddl, user_sid)


def _own_folder(security: Any, folder: Path, user_sid: str) -> bool:
    from .user_helper_provisioning import user_only_folder_sddl

    return _exactly(security, folder, user_only_folder_sddl(user_sid), user_sid)


# ---------------------------------------------------------------------------
# Write and read.
# ---------------------------------------------------------------------------
def store_device_key(path: str | os.PathLike[str] | None, *, node: str, seed: bytes,
                     security: Any = None, protect: Any = None) -> None:
    """Write the key file whole, locked from its first moment, and read the lock back.

    An existing folder is used only when this user owns it; its access list is then
    set to the per-user rule. A folder somebody else owns is refused, never adopted.
    """
    key = DeviceKey(node=node, seed=seed)
    target = Path(path) if path is not None else default_key_path()
    security = _security(security)
    seal = protect or (lambda raw: _dpapi(raw, protect=True))
    from .user_helper_provisioning import user_only_folder_sddl

    user_sid = security.current_user_sid()
    folder = target.parent
    wanted = user_only_folder_sddl(user_sid)
    try:
        if os.path.lexists(folder):
            if security.is_link(str(folder)) or not folder.is_dir():
                raise DeviceKeyRefused("device_key_folder_untrusted")
            if security.owner_sid(str(folder)) != user_sid:
                raise DeviceKeyRefused("device_key_folder_untrusted")
            security.set_access(str(folder), wanted)
        else:
            folder.parent.mkdir(parents=True, exist_ok=True)
            security.create_folder(str(folder), wanted)
    except OSError as failed:
        raise DeviceKeyRefused("device_key_folder_untrusted") from failed
    if not _own_folder(security, folder, user_sid):
        raise DeviceKeyRefused("device_key_folder_untrusted")
    payload = json.dumps({
        "version": KEY_FILE_VERSION,
        "node": key.node,
        "public": key.public_hex,
        "protected_seed": base64.b64encode(seal(seed)).decode("ascii"),
    }, ensure_ascii=True, sort_keys=True).encode("utf-8")
    pending = folder / f"{target.name}.{secrets.token_hex(8)}.new"
    try:
        security.create_file(str(pending), key_file_sddl(user_sid), payload)
        os.replace(pending, target)
    except OSError as failed:
        raise DeviceKeyRefused("device_key_write_failed") from failed
    finally:
        try:
            pending.unlink()
        except OSError:
            pass
    if not _exactly(security, target, key_file_sddl(user_sid), user_sid):
        raise DeviceKeyRefused("device_key_acl_unverified")


def load_device_key(path: str | os.PathLike[str] | None, *, security: Any = None,
                    unprotect: Any = None) -> DeviceKey:
    """The key, when the disk holds exactly what ``store_device_key`` wrote; else a refusal."""
    target = Path(path) if path is not None else default_key_path()
    if not os.path.lexists(target):
        raise DeviceKeyRefused("device_key_missing")
    security = _security(security)
    open_seal = unprotect or (lambda raw: _dpapi(raw, protect=False))
    try:
        user_sid = security.current_user_sid()
    except OSError as failed:
        raise DeviceKeyRefused("device_key_acl_unverified") from failed
    if not _own_folder(security, target.parent, user_sid):
        raise DeviceKeyRefused("device_key_folder_untrusted")
    if not _exactly(security, target, key_file_sddl(user_sid), user_sid):
        raise DeviceKeyRefused("device_key_acl_unverified")
    try:
        record = json.loads(target.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as failed:
        raise DeviceKeyRefused("device_key_unreadable") from failed
    if (not isinstance(record, dict) or set(record) != _FILE_KEYS
            or record["version"] != KEY_FILE_VERSION or not isinstance(record["public"], str)
            or _HEX_PUBLIC.fullmatch(record["public"]) is None
            or not isinstance(record["protected_seed"], str)):
        raise DeviceKeyRefused("device_key_unreadable")
    try:
        sealed = base64.b64decode(record["protected_seed"], validate=True)
    except (binascii.Error, ValueError) as failed:
        raise DeviceKeyRefused("device_key_unreadable") from failed
    if not sealed:
        raise DeviceKeyRefused("device_key_unreadable")
    key = DeviceKey(node=record["node"], seed=open_seal(sealed))
    if not secrets.compare_digest(key.public_hex, record["public"]):
        raise DeviceKeyRefused("device_key_mismatch")
    return key
