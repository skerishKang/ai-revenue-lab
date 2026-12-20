"""#9124 A2: the helper's half of the two-round direct handoff over the Mesh lane.

Round one (``--direct-handoff-key --ttl <seconds>``): make one X25519 pair, keep the private
half only in an administrator/SYSTEM-only file next to ``helper.secret`` with the printed
expiry, and print just this PC's device id and the public half.

Round two (``--direct-handoff-apply <envelope>``): open the sealed envelope with that private
half, write ``helper-direct.ticket`` and ``helper-direct.json`` (the settings file only when it
is absent) with their locked descriptors, delete the private half and print one fixed word.

With ``--result-name helper-direct-result-<32 hex>.txt`` a round answers in that file, next to the
key file, instead of on the console: the EXE has no window, so nothing printed would ever reach the
Mesh command that started it. The file is written whole under a temporary name and then renamed, is
readable by SYSTEM and the Administrators only, and holds only the marker lines (the PC's device id and
public half, the fixed done word, or one refusal word). The Mesh command waits for the process, reads
the file, deletes it and reports the exit code.

Rules kept on every path:

* An existing, unexpired key file is never overwritten and an untrusted (loose or foreign)
  file or folder is never written to: the command refuses with a short word instead.
* An expired key file is deleted first; a key file is deleted as soon as round two has used it.
* Nothing prints, logs or returns the private half, the handle or the ticket.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import helper_direct_settings as settings_mod
from .enrollment_http import _validate_origin
from .helper_direct_settings import SETTINGS_VERSION

KEY_NAME = "helper-direct.key"
TICKET_NAME = "helper-direct.ticket"
SETTINGS_NAME = settings_mod.SETTINGS_NAME
STATUS_NAME = "helper-status.json"
DEVICE_MARKER = "PADIEM-DIRECT-DEVICE="
KEY_MARKER = "PADIEM-DIRECT-KEY="
DONE_MARKER = "PADIEM-DIRECT-DONE=1"
#: WTS_INFO_CLASS values for the console session's account: the user name and the domain name.
_WTS_USER_NAME = 5
_WTS_DOMAIN_NAME = 7
REFUSED_MARKER = "PADIEM-DIRECT-REFUSED="
#: One result file per dispatch: the queue names it after the dispatch, the helper accepts no other name.
RESULT_NAME = re.compile(r"helper-direct-result-[0-9a-f]{32}\.txt")
WRAP_INFO = b"padiem-direct-handoff:v1"
_DEVICE = re.compile(r"pd-[0-9a-f]{8}")
_HEX_32 = re.compile(r"[0-9a-f]{64}")
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")
_USERS_SID = "S-1-5-32-545"


class HandoffRefused(Exception):
    """A refusal carries a short word only; it never carries a value."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _security(security: Any):
    if security is not None:
        return security
    if sys.platform != "win32":
        raise HandoffRefused("direct_handoff_windows_only")
    from .user_helper_provisioning import WindowsSecurity

    return WindowsSecurity()


def _sddls(user_sid: str) -> dict[str, str]:
    from .user_helper_provisioning import ADMINISTRATORS_SID, SYSTEM_SID, _require_sid

    _require_sid(user_sid)
    owner = SYSTEM_SID
    return {
        "key": f"O:{owner}D:PAI(A;;FA;;;{SYSTEM_SID})(A;;FA;;;{ADMINISTRATORS_SID})",
        "ticket": (f"O:{owner}D:PAI(A;;FA;;;{SYSTEM_SID})(A;;FA;;;{ADMINISTRATORS_SID})"
                   f"(A;;0x120089;;;{user_sid})"),
        "settings": (f"O:{owner}D:PAI(A;;FA;;;{SYSTEM_SID})(A;;FA;;;{ADMINISTRATORS_SID})"
                     f"(A;;0x1200a9;;;{_USERS_SID})"),
    }


def _trusted_folder(security: Any, folder: Path) -> None:
    """The installer's own folder: SYSTEM and the Administrators in full, the signed-in user read and execute."""
    from .user_helper_provisioning import _READ_EXECUTE

    if (security.is_link(str(folder))
            or not settings_mod._administrators_only(security, folder, allowed=_READ_EXECUTE)):
        raise HandoffRefused("folder_untrusted")


def _trusted_key_file(security: Any, path: Path) -> None:
    # The private half: held to plain read as before; it is made with SYSTEM and the Administrators only.
    if security.is_link(str(path)) or not settings_mod._administrators_only(security, path):
        raise HandoffRefused("key_untrusted")


def _write_locked(security: Any, path: Path, sddl: str, payload: bytes) -> None:
    pending = path.with_name(f"{path.name}.{os.getpid()}.new")
    try:
        security.create_file(str(pending), sddl, payload)
        os.replace(pending, path)
    finally:
        try:
            pending.unlink()
        except OSError:
            pass


def _parse_stamp(text: object) -> datetime | None:
    if type(text) is not str or _STAMP.fullmatch(text) is None:
        return None
    return datetime.fromisoformat(text)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _device_id(folder: Path) -> str:
    try:
        record = json.loads((folder / STATUS_NAME).read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        raise HandoffRefused("no_device_id") from None
    device = record.get("device_id") if isinstance(record, dict) else None
    if not isinstance(device, dict) and isinstance(record, dict):
        inner = record.get("status")
        device = inner.get("device_id") if isinstance(inner, dict) else device
    if type(device) is not str or _DEVICE.fullmatch(device) is None:
        raise HandoffRefused("no_device_id")
    return device


def create_key(folder: str | os.PathLike[str], *, ttl_seconds: int, now: datetime | None = None,
               security: Any = None) -> tuple[str, str]:
    """Round one: (device_id, public_hex) after storing the private half, locked."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from .user_helper_provisioning import SYSTEM_SID

    security = _security(security)
    where = Path(folder)
    _trusted_folder(security, where)
    moment = now or _utc_now()
    if type(ttl_seconds) is not int or ttl_seconds <= 0:
        raise HandoffRefused("ttl_invalid")
    device = _device_id(where)
    key_path = where / KEY_NAME
    if os.path.lexists(key_path):
        _trusted_key_file(security, key_path)
        try:
            old = json.loads(key_path.read_bytes().decode("utf-8"))
            stamp = _parse_stamp(old.get("expires_at"))
        except (OSError, UnicodeDecodeError, ValueError, AttributeError):
            stamp = None
        if stamp is None:
            raise HandoffRefused("key_unreadable")
        if moment < stamp:
            raise HandoffRefused("key_exists")
        key_path.unlink()
    private = X25519PrivateKey.generate()
    expires = moment + __import__("datetime").timedelta(seconds=ttl_seconds)
    stamp_text = expires.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (expires.microsecond // 1000)
    record = {"v": 1, "device_id": device, "expires_at": stamp_text,
              "private": private.private_bytes_raw().hex(),
              "public": private.public_key().public_bytes_raw().hex()}
    _write_locked(security, key_path, _sddls(SYSTEM_SID)["key"],  # owner SYSTEM, SY+BA only
                  json.dumps(record, separators=(",", ":")).encode("ascii"))
    return device, record["public"]


def _console_user_sid() -> str | None:
    """The signed-in console user's SID: the helper reads the ticket as that user."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32")
        wtsapi32 = ctypes.WinDLL("wtsapi32")
        advapi32 = ctypes.WinDLL("advapi32")
        kernel32.WTSGetActiveConsoleSessionId.restype = wintypes.DWORD
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        wtsapi32.WTSQuerySessionInformationW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wintypes.DWORD)]
        wtsapi32.WTSQuerySessionInformationW.restype = wintypes.BOOL
        wtsapi32.WTSFreeMemory.argtypes = [ctypes.c_void_p]
        advapi32.LookupAccountNameW.argtypes = [
            wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD),
            wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD)]
        advapi32.LookupAccountNameW.restype = wintypes.BOOL
        advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
        advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL

        session = kernel32.WTSGetActiveConsoleSessionId()
        if session == 0xFFFFFFFF:  # no session is attached to the console
            return None

        def query(info_class: int) -> str:
            buffer = ctypes.c_void_p()
            count = wintypes.DWORD()
            # (server: this machine, session, information class, text out, length out)
            if not wtsapi32.WTSQuerySessionInformationW(
                    None, session, info_class, ctypes.byref(buffer), ctypes.byref(count)):
                return ""
            try:
                return ctypes.wstring_at(buffer.value) if buffer.value else ""
            finally:
                wtsapi32.WTSFreeMemory(buffer)

        user, domain = query(_WTS_USER_NAME), query(_WTS_DOMAIN_NAME)
        if not user:
            return None
        name = domain + "\\" + user if domain else user
        sid_size, domain_size, use = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
        advapi32.LookupAccountNameW(None, name, None, ctypes.byref(sid_size), None,
                                    ctypes.byref(domain_size), ctypes.byref(use))
        if not sid_size.value:
            return None
        sid = ctypes.create_string_buffer(sid_size.value)
        referenced = ctypes.create_unicode_buffer(max(domain_size.value, 1))
        if not advapi32.LookupAccountNameW(
                None, name, sid, ctypes.byref(sid_size), referenced, ctypes.byref(domain_size),
                ctypes.byref(use)):
            return None
        text = wintypes.LPWSTR()
        if not advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            return None
        try:
            return text.value
        finally:
            kernel32.LocalFree(text)
    except (OSError, AttributeError, ValueError):
        return None


def apply_envelope(envelope: str, folder: str | os.PathLike[str], *, now: datetime | None = None,
                   security: Any = None, user_sid: str | None = None) -> str:
    """Round two: open the envelope, write the helper's files, delete the private half."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    security = _security(security)
    where = Path(folder)
    _trusted_folder(security, where)
    key_path = where / KEY_NAME
    if not os.path.lexists(key_path):
        raise HandoffRefused("no_key")
    _trusted_key_file(security, key_path)
    try:
        record = json.loads(key_path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        raise HandoffRefused("key_unreadable") from None
    moment = now or _utc_now()
    expires = _parse_stamp(record.get("expires_at"))
    if expires is None:
        key_path.unlink()
        raise HandoffRefused("key_unreadable")
    if moment >= expires:
        key_path.unlink()
        return "expired"
    try:
        private_hex = record.get("private")
        device = record.get("device_id")
        if type(private_hex) is not str or _HEX_32.fullmatch(private_hex) is None:
            raise ValueError("key")
        raw = json.loads(base64.b64decode(envelope, validate=True).decode("ascii"))
        if type(raw) is not dict or raw.get("v") != 1:
            raise ValueError("envelope")
        ephemeral = bytes.fromhex(raw["epk"])
        shared = X25519PrivateKey.from_private_bytes(bytes.fromhex(private_hex)).exchange(
            X25519PublicKey.from_public_bytes(ephemeral))
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=WRAP_INFO).derive(shared)
        opened = AESGCM(key).decrypt(bytes.fromhex(raw["nonce"]), bytes.fromhex(raw["ct"]),
                                     WRAP_INFO + ephemeral)
        payload = json.loads(opened.decode("ascii"))
        handle, expires_at = payload["handle"], payload["expires_at"]
        if (type(handle) is not str or _HEX_32.fullmatch(handle) is None
                or payload.get("device_id") != device or _parse_stamp(expires_at) is None
                or moment >= _parse_stamp(expires_at)):
            raise ValueError("payload")
        door, _ = _validate_origin(payload["door_origin"])
        report, _ = _validate_origin(payload["report_origin"])
    except Exception:
        key_path.unlink()
        raise HandoffRefused("envelope_refused") from None
    sid = user_sid or _console_user_sid()
    if type(sid) is not str or not sid:
        raise HandoffRefused("no_user_sid")
    sddls = _sddls(sid)
    settings_path = where / SETTINGS_NAME
    if not os.path.lexists(settings_path):
        body = json.dumps({"version": SETTINGS_VERSION, "door_origin": payload["door_origin"],
                           "report_origin": payload["report_origin"]},
                          separators=(",", ":")).encode("utf-8")
        _write_locked(security, settings_path, sddls["settings"], body)
    ticket = device + "\n" + handle + "." + expires_at
    _write_locked(security, where / TICKET_NAME, sddls["ticket"], ticket.encode("ascii"))
    key_path.unlink()
    return "done"


def _answer(args: Any, folder: str | os.PathLike[str]) -> tuple[int, list[str]]:
    """Run the chosen round: (exit code, the marker lines it answers with). Never a secret."""
    try:
        if args.direct_handoff_key:
            device, public = create_key(folder, ttl_seconds=args.ttl)
            return 0, [DEVICE_MARKER + device, KEY_MARKER + public]
        outcome = apply_envelope(args.direct_handoff_apply, folder)
    except HandoffRefused as refused:
        return 2, [REFUSED_MARKER + refused.code]
    except Exception:
        # No window, no console: a crash would otherwise be silent. The class name is enough.
        return 2, [REFUSED_MARKER + "internal_error"]
    if outcome != "done":
        return 2, [REFUSED_MARKER + outcome]
    return 0, [DONE_MARKER]


def write_result(folder: str | os.PathLike[str], name: str, lines: list[str], *,
                 security: Any = None) -> None:
    """Hand the marker lines to the Mesh command as one locked file, written whole then renamed."""
    from .user_helper_provisioning import SYSTEM_SID

    if RESULT_NAME.fullmatch(name) is None:
        raise HandoffRefused("result_name_invalid")
    security = _security(security)
    where = Path(folder)
    _trusted_folder(security, where)
    _write_locked(security, where / name, _sddls(SYSTEM_SID)["key"],  # owner SYSTEM, SY+BA only
                  "".join(line + "\n" for line in lines).encode("ascii"))


def run_cli(args: Any) -> int:
    """The two CLI modes: the marker lines go to the result file when one is named, else to the console."""
    from .user_helper_provisioning import SECRET_DIR

    name = getattr(args, "result_name", None)
    if name is not None and RESULT_NAME.fullmatch(name) is None:
        print("result_name_invalid", file=sys.stderr)
        return 2
    code, lines = _answer(args, SECRET_DIR)
    if name is None:
        for line in lines:
            if line.startswith(REFUSED_MARKER):
                print(line[len(REFUSED_MARKER):], file=sys.stderr)
            else:
                print(line)
        return code
    try:
        write_result(SECRET_DIR, name, lines)
    except (HandoffRefused, OSError):
        print("result_unwritable", file=sys.stderr)
        return 2
    return code
