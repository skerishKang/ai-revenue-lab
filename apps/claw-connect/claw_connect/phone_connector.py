"""#9758 stage 1 - run the connector on a phone (Termux), while it stays on.

    python -m claw_connect.phone_connector --code <pairing code> --install-token <token>

No tray, no autostart, no shell jobs: the process runs in the foreground,
takes structured file jobs on the same direct door the Windows helper uses,
and is offline the moment it exits. The device key lives in the POSIX
``0600`` store (`device_key_storage`); the pairing claim is the existing
one-time-code flow (`helper_device_registration.claim_device_key`), reused
as-is. Nothing secret is printed: outcomes are short words only.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
from pathlib import Path
from typing import Any

SETTINGS_NAME = "helper-direct.json"
SECRET_NAME = "phone-secret"
CANDIDATE_LIMIT = 8  # tier-limit-keep: 3 받는 쪽 한계 - 휴대폰이 한 번에 보고하는 승인 후보 폴더 수 (서버 상한과 맞춤)


def phone_share_candidates(roots: list[Path]) -> list[str]:
    """Folders the phone reports as approval candidates at registration.

    Each allowed root itself and the usual shared-storage names beside or
    under it, restricted to folders that exist on this device. Paths are
    resolved the same way the executor resolves them, so an approved
    candidate is the exact string the device will be asked to open.
    """
    found: list[str] = []
    seen: set[str] = set()
    names = ("Download", "Documents", "DCIM", "Pictures")
    for root in roots:
        base = Path(root).expanduser()
        options = [base]
        options.extend(base / name for name in names)
        options.extend(base.parent / name for name in names)
        for option in options:
            resolved = option.resolve()
            if resolved.is_dir() and str(resolved) not in seen:
                seen.add(str(resolved))
                found.append(str(resolved))
    return found[:CANDIDATE_LIMIT]


def _state_dir(value: str | None) -> Path:
    if value:
        return Path(value).expanduser()
    env = os.environ.get("PADIEM_PHONE_STATE_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    return Path.home() / ".local" / "share" / "padiem" / "phone"


def _ensure_secret(path: Path) -> bytes:
    """The local pipe secret: generated once into a ``0600`` file, never shown."""
    if path.is_file() and not path.is_symlink():
        secret = path.read_bytes().strip()
        if secret:
            return secret
    path.parent.mkdir(parents=True, exist_ok=True)
    secret = secrets.token_hex(32).encode("ascii")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(secret + b"\n")
    return secret


def _read_phone_settings(state_dir: Path) -> Any:
    """The direct-path settings, owned by this user (the phone has no SYSTEM)."""
    from .enrollment_http import EnrollmentTransportError, _validate_origin
    from .helper_direct_settings import DirectSettings, DirectSettingsRefused

    path = state_dir / SETTINGS_NAME
    if path.is_symlink() or not path.is_file():
        raise DirectSettingsRefused("phone_settings_missing")
    try:
        record = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        raise DirectSettingsRefused("phone_settings_unreadable") from None
    if type(record) is not dict or set(record) != {"version", "door_origin", "report_origin"} \
            or record.get("version") != 1:
        raise DirectSettingsRefused("phone_settings_unreadable")
    try:
        door_host, _ = _validate_origin(record["door_origin"])
        report_host, _ = _validate_origin(record["report_origin"])
    except EnrollmentTransportError:
        raise DirectSettingsRefused("phone_settings_origin_invalid") from None
    return DirectSettings(door_host=door_host, report_host=report_host)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="padiem-phone-connector",
        description="PADIEM phone connector (Termux, stage 1): file search/list/read/move only.",
    )
    parser.add_argument("--code", default="", help="one-time pairing code (first run only)")
    parser.add_argument("--install-token", default="", help="pairing install token (first run only)")
    parser.add_argument("--state-dir", default=None, help="state folder (default: ~/.local/share/padiem/phone)")
    parser.add_argument("--allowed-dir", action="append", default=[],
                        help="allowed folder (repeatable; default: Termux shared Download/Pictures/Documents)")
    args = parser.parse_args(argv)

    from .device_key_storage import load_device_key, store_device_key
    from .helper_device_key import DeviceKeyRefused
    from .helper_direct_jobs import start_direct_helper
    from .helper_direct_settings import DirectSettingsRefused
    from .helper_door_client import https_post
    from .phone_files import PhoneFilesExecutor, default_allowed_roots, make_phone_execute

    state_dir = _state_dir(args.state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)

    try:
        settings = _read_phone_settings(state_dir)
    except DirectSettingsRefused as refused:
        print(f"phone_connector state=off reason={refused.code}")
        return 2

    key_path = state_dir / "device-key" / "helper-device-key.json"
    roots = [Path(p) for p in args.allowed_dir] if args.allowed_dir else default_allowed_roots()
    try:
        load_device_key(key_path)
    except DeviceKeyRefused:
        if not args.code or not args.install_token:
            print("phone_connector state=off reason=phone_key_missing")
            return 2
        from .helper_device_registration import claim_device_key

        outcome, _retry = claim_device_key(
            code=args.code, install_token=args.install_token,
            post=https_post(settings.report_host), key_file=key_path, store=store_device_key,
            device_kind="phone", shares=phone_share_candidates(roots))
        if outcome != "issued":
            print(f"phone_connector state=off reason=phone_claim_{outcome}")
            return 2
        print("phone_connector state=key_issued")

    secret = _ensure_secret(state_dir / SECRET_NAME)
    executor = PhoneFilesExecutor(roots, record_path=state_dir / "phone-move-record.jsonl")
    handle = start_direct_helper(
        secret_file=str(state_dir / SECRET_NAME),
        secret=secret,
        read_settings=lambda _folder: settings,
        load_key=lambda _path: load_device_key(key_path),
        phone_execute=make_phone_execute(executor),
    )
    if handle is None:
        print("phone_connector state=off reason=phone_helper_not_started")
        return 2
    print("phone_connector state=on")
    try:
        handle.thread.join()
    except KeyboardInterrupt:
        pass
    finally:
        handle.stop()
    print("phone_connector state=off")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
