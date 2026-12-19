"""#9758 stage 1 - the one place device-key storage chooses its backend.

Windows keeps the existing DPAPI + per-user descriptor store
(`helper_device_key`) byte for byte. Every other platform uses the POSIX
``0600`` file store (`helper_device_key_posix`). Callers import from here so
a later Android-keystore backend replaces exactly one dispatch, and nothing
else in the connector learns a platform branch.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from .helper_device_key import DeviceKey, DeviceKeyRefused, valid_node

__all__ = [
    "DeviceKey",
    "DeviceKeyRefused",
    "default_key_path",
    "load_device_key",
    "store_device_key",
    "valid_node",
]


def _is_windows() -> bool:
    return sys.platform == "win32"


def default_key_path() -> Path:
    if _is_windows():
        from .helper_device_key import default_key_path as windows_path

        return windows_path()
    from .helper_device_key_posix import default_key_path as posix_path

    return posix_path()


def store_device_key(path: str | os.PathLike[str] | None, *, node: str, seed: bytes,
                     security: Any = None, protect: Any = None) -> None:
    """Store the issued seed: DPAPI on Windows, the ``0600`` file elsewhere.

    ``security``/``protect`` are the Windows store's test seams; they are
    accepted here so existing Windows callers keep one call shape, and are
    unused on the POSIX backend.
    """
    if _is_windows():
        from .helper_device_key import store_device_key as windows_store

        windows_store(path, node=node, seed=seed, security=security, protect=protect)
        return
    from .helper_device_key_posix import store_device_key_posix

    store_device_key_posix(path, node=node, seed=seed)


def load_device_key(path: str | os.PathLike[str] | None, *, security: Any = None,
                    unprotect: Any = None) -> DeviceKey:
    """Load the stored seed through the platform backend; refusals carry codes only."""
    if _is_windows():
        from .helper_device_key import load_device_key as windows_load

        return windows_load(path, security=security, unprotect=unprotect)
    from .helper_device_key_posix import load_device_key_posix

    return load_device_key_posix(path)
