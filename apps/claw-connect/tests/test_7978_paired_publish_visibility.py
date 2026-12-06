"""#7978: a fresh helper upload can be invisible for a few seconds, so the publish step
waits for the public URL while a wrong served digest still fails at once.

The Windows cases run the shipped publish library with a fake network and a fake
wrangler; nothing is uploaded and no production file is read.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
CONNECT = ROOT / "apps" / "claw-connect"
SCRIPT = CONNECT / "release-windows-paired-helper.ps1"
PUBLISH = CONNECT / "release-windows-paired-publish.ps1"
POWERSHELL = shutil.which("powershell.exe")
ARTIFACTS = (
    "padiem-user-helper.exe",
    "padiem-document-parser.exe",
    "pc-helper-manifest.json",
)

DRIVER = r"""
param([string]$Source,[string]$Case,[string]$Work,[string]$Sha)
$ErrorActionPreference='Stop'
. $Source
$script:PairedServedRetryDelaySeconds=0
$script:calls=0
$script:seen=@{}
$Bundle=Join-Path $Work 'bundle'
$Artifacts=@('padiem-user-helper.exe','padiem-document-parser.exe','pc-helper-manifest.json')
function ThrowStatus([int]$code){
    $failure=[System.Exception]::new("fixture HTTP $code")
    $failure | Add-Member -MemberType NoteProperty -Name Response -Value `
        ([pscustomobject]@{StatusCode=[System.Net.HttpStatusCode]$code})
    throw $failure
}
function Serve([string]$OutFile,[string]$Path){
    Copy-Item -LiteralPath $Path -Destination $OutFile -Force
    return [pscustomobject]@{StatusCode=200}
}
function Invoke-WebRequest {
    param([Parameter(Mandatory=$true)][string]$Uri,[switch]$UseBasicParsing,[switch]$PassThru,
          [string]$OutFile,[int]$MaximumRedirection,[int]$TimeoutSec)
    $script:calls++
    if(-not $script:seen.ContainsKey($Uri)){$script:seen[$Uri]=0}
    $script:seen[$Uri]++
    if($Case -eq 'always_404'){ThrowStatus 404}
    if($Case -eq 'digest_mismatch'){return (Serve $OutFile (Join-Path $Work 'wrong.bin'))}
    if($Case -eq 'first_404'){
        if($script:calls -eq 1){ThrowStatus 404}
        return (Serve $OutFile (Join-Path $Work 'good.bin'))
    }
    # partial_rerun: the first artifact is already served; the other two are not.
    if($script:seen.Count -eq 1 -and $script:seen[$Uri] -eq 1){
        return (Serve $OutFile (Join-Path $Bundle (($Uri -split '/')[-1])))
    }
    if($script:seen[$Uri] -eq 1){ThrowStatus 404}
    return (Serve $OutFile (Join-Path $Bundle (($Uri -split '/')[-1])))
}
try {
    if($Case -eq 'partial_rerun'){
        $digests=@{}
        foreach($name in $Artifacts){
            $digests[$name]=(Get-FileHash -LiteralPath (Join-Path $Bundle $name) -Algorithm SHA256).Hash.ToLowerInvariant()
        }
        Publish-PairedArtifacts -BaseUrl 'https://downloads.padiem.net' -Bucket 'padiem-pc-helper-releases' `
            -Prefix 'pc-helper/0.3.0-rc1/' -Artifacts $Artifacts -Bundle $Bundle -ShaSet $digests `
            -Wrangler ([pscustomobject]@{Source=(Join-Path $Work 'wrangler.cmd')}) -OutRoot $Work
    } else {
        Wait-PairedServedDigest -Name 'padiem-user-helper.exe' `
            -Url 'https://downloads.padiem.net/pc-helper/0.3.0-rc1/padiem-user-helper.exe' `
            -OutFile (Join-Path $Work 'served-helper') -Sha $Sha
    }
    Write-Output 'PAIRED_SERVED_RESULT=ok'
} catch {
    Write-Output ('PAIRED_SERVED_RESULT=fail ' + $_.Exception.Message)
}
Write-Output ('PAIRED_SERVED_CALLS=' + $script:calls)
"""


def _run(driver: Path, work: Path, case: str, sha: str = "") -> subprocess.CompletedProcess:
    assert POWERSHELL
    args = [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(driver), "-Source", str(PUBLISH), "-Case", case, "-Work", str(work)]
    if sha:
        args += ["-Sha", sha]
    env = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
    env["FAKE_WRANGLER_LOG"] = str(work / "wrangler.log")
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120, env=env)


def test_the_publish_step_retries_only_a_missing_or_transient_public_answer():
    helper = SCRIPT.read_text(encoding="utf-8")
    publish = PUBLISH.read_text(encoding="utf-8")
    assert "release-windows-paired-publish.ps1" in helper
    assert re.search(r"(?m)^\$script:PairedServedRetryLimit=8$", publish)
    assert re.search(r"(?m)^\$script:PairedServedRetryDelaySeconds=5$", publish)
    # An already served file keeps its own one-shot check, before any upload.
    assert publish.index("immutable_release_conflict") < publish.index("& $Wrangler.Source")
    # Only the freshly uploaded file goes through the waiting check.
    assert publish.index("& $Wrangler.Source") < publish.index("Wait-PairedServedDigest -Name")
    wait = publish[publish.index("function Wait-PairedServedDigest"):]
    assert wait.index("paired_served_digest_mismatch") < wait.index("Start-Sleep")
    assert "paired_served_uploaded_but_not_visible" in wait


@pytest.mark.skipif(POWERSHELL is None, reason="Windows PowerShell fixture")
@pytest.mark.parametrize("case,expected_calls", [
    ("first_404", 2),
    ("always_404", 8),
    ("digest_mismatch", 1),
])
def test_a_fresh_upload_waits_for_the_served_bytes_but_a_wrong_digest_fails_at_once(
        tmp_path, case, expected_calls):
    (tmp_path / "good.bin").write_bytes(b"padiem served fixture bytes\n")
    (tmp_path / "wrong.bin").write_bytes(b"other bytes\n")
    sha = hashlib.sha256((tmp_path / "good.bin").read_bytes()).hexdigest()
    driver = tmp_path / "driver.ps1"
    driver.write_text(DRIVER, encoding="utf-8")

    done = _run(driver, tmp_path, case, sha)
    assert done.returncode == 0, done.stdout + done.stderr
    out = done.stdout
    assert f"PAIRED_SERVED_CALLS={expected_calls}" in out
    if case == "first_404":
        assert "PAIRED_SERVED_RESULT=ok" in out
    elif case == "digest_mismatch":
        assert "paired_served_digest_mismatch" in out
    else:
        assert "PAIRED_SERVED_RESULT=fail" in out
        assert "paired_served_uploaded_but_not_visible" in out
        assert "uploaded" in out and "404" in out


@pytest.mark.skipif(POWERSHELL is None, reason="Windows PowerShell fixture")
def test_a_rerun_after_a_partial_publish_uploads_only_the_missing_files(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    for name in ARTIFACTS:
        (bundle / name).write_bytes(("padiem fixture " + name).encode("ascii"))
    (tmp_path / "wrangler.cmd").write_text(
        '@echo off\r\n>>"%FAKE_WRANGLER_LOG%" echo %*\r\nexit /b 0\r\n', encoding="ascii")
    driver = tmp_path / "driver.ps1"
    driver.write_text(DRIVER, encoding="utf-8")

    done = _run(driver, tmp_path, "partial_rerun")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "PAIRED_SERVED_RESULT=ok" in done.stdout
    log = (tmp_path / "wrangler.log").read_text(encoding="utf-8", errors="replace")
    uploads = [line for line in log.splitlines() if line.strip()]
    assert len(uploads) == 2, log
    assert not any("padiem-user-helper.exe" in line for line in uploads), log
    assert any("padiem-document-parser.exe" in line for line in uploads), log
    assert any("pc-helper-manifest.json" in line for line in uploads), log
    # 1 served helper + 2 checks for each of the two missing files.
    assert "PAIRED_SERVED_CALLS=5" in done.stdout
