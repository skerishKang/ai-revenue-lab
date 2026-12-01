"""#8953 PR2: build the paired parser once per Windows test module.

Only tmp_path_factory's owned test directory is touched. A fixed ProgramData
expression is rewritten ONLY in test-generated PowerShell, never in product
source or a real installed PC. No real helper/registered task is contacted.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[4]
_VERSION="0.3.0-rc1"


def make_bundle(owned: Path) -> Path:
    assert owned.exists() and owned.is_dir()
    parent = owned/"build"
    script = ROOT/"apps/claw-connect/build-windows-document-parser.ps1"
    powershell = shutil.which("powershell.exe")
    assert powershell
    built=subprocess.run(
        [powershell,"-NoProfile","-NonInteractive","-ExecutionPolicy","Bypass",
         "-File",str(script),"-Python",sys.executable,"-OutRoot",str(parent)],
        capture_output=True,text=True,timeout=200,
    )
    assert built.returncode==0,built.stdout[-1500:]+built.stderr[-1500:]
    source=parent/"dist/padiem-document-parser.exe"
    assert source.is_file(),built.stdout[-1000:]
    target=owned/"Padiem"
    target.mkdir()
    shutil.copyfile(source,target/"padiem-document-parser.exe")
    (target/"padiem-user-helper.exe").write_bytes(b"owned-test-fixture-helper")
    digest=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
    artifacts=[
        {"filename":name,"sha256":digest(target/name),
         "size_bytes":(target/name).stat().st_size}
        for name in ("padiem-user-helper.exe","padiem-document-parser.exe")
    ]
    manifest=target/"pc-helper-manifest.json"
    manifest.write_text(json.dumps(
        {"schema":1,"version":_VERSION,"artifacts":artifacts},
        separators=(",",":"),ensure_ascii=False)+"\n",encoding="utf-8")
    (target/"helper-status.json").write_text(json.dumps({
        "status":"installed","version":_VERSION,
        "sha256":artifacts[0]["sha256"],
        "parser_sha256":artifacts[1]["sha256"],
        "release_manifest_sha256":digest(manifest),
    },separators=(",",":")),encoding="utf-8")
    return target


def rewrite_test_script(script: str, install_dir: Path) -> str:
    original="Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'Padiem'"
    assert script.count(original)==1
    prefix=str(install_dir.parent).replace("'","''")
    return script.replace(original,"Join-Path '"+prefix+"' 'Padiem'")
