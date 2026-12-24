# -*- mode: python ; coding: utf-8 -*-
"""Windowed Windows helper artifacts.

The user helper carries its archive in one file for the one-click installer.
The SYSTEM helper loads dependencies from a protected directory.
"""
import os

ROOT = os.path.abspath(SPECPATH)
SYSTEM_BUILD = os.environ.get("PADIEM_BUILD_SYSTEM_HELPER") == "1"
NAME = "padiem-system-helper" if SYSTEM_BUILD else "padiem-user-helper"
ENTRY = "claw_connect/helper_system_runner.py" if SYSTEM_BUILD else "user_helper_entry.py"
PATHS = [ROOT]
# #105: the user build also freezes the browser child, so the agent and core
# import roots are on every build's path, not only the SYSTEM build's.
PATHS.extend([
    os.path.join(ROOT, "..", "korean-ai-code-agent", "src"),
    os.path.join(ROOT, "..", "..", "packages", "padiem-ai-core"),
])

HIDDEN_IMPORTS = [] if SYSTEM_BUILD else [
    "kagent.pc_browser_child",
    "kagent.pc_browser_tools",
    "claw_connect.helper_browser_step",
    "claw_connect.helper_desktop_jobs",
    "claw_connect.helper_desktop_win32",
    "claw_connect.helper_direct_handoff",
    "claw_connect.user_helper_provisioning",
    "claw_connect.user_helper_service",
    "claw_connect.user_helper_share_candidates",
    "claw_connect.user_session_helper",
    "claw_connect.user_session_manager",
    "claw_connect.conpty_backend",
    "claw_connect.session_output_text",
]
a = Analysis(
    [os.path.join(ROOT, ENTRY)],
    pathex=PATHS,
    binaries=[],
    datas=[],
    hiddenimports=HIDDEN_IMPORTS,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
# Analysis may warn and continue when an explicitly requested module is absent.
# These are pure Python entry points; require all of them in the PYZ input.
missing = sorted(set(HIDDEN_IMPORTS) - {name for name, _, _ in a.pure})
if missing:
    raise SystemExit("Missing required hidden imports: " + ", ".join(missing))
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [] if SYSTEM_BUILD else a.binaries,
    [] if SYSTEM_BUILD else a.datas,
    [],
    name=NAME,
    exclude_binaries=SYSTEM_BUILD,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=True,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

if SYSTEM_BUILD:
    # The privileged image loads dependencies from an installed, protected
    # directory. It never extracts executable code into a temporary folder.
    bundle = COLLECT(exe, a.binaries, a.datas, name=NAME)
