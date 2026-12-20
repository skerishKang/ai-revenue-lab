"""#7978: a fresh helper upload can be invisible for a while, and the publish step must not
be the one that makes it so.

A GET for an object that is not there yet makes the edge keep that 404 (max-age=14400), so
the publish step decides "already stored?" from the bucket, asks the public URL only after
the bytes are in the bucket, and checks the exact digest first through a throwaway query
string and then on the plain URL. A wrong served digest still fails at once.

The Windows cases run the shipped publish library with a fake network and a fake
wrangler; nothing is uploaded and no production file is read.
"""
from __future__ import annotations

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
PREFIX = "pc-helper/0.3.0-rc1/"
HELPER, PARSER, MANIFEST = (
    "padiem-user-helper.exe",
    "padiem-document-parser.exe",
    "pc-helper-manifest.json",
)
ARTIFACTS = (HELPER, PARSER, MANIFEST)

DRIVER = r"""
param([string]$Source,[string]$Case,[string]$Work)
$ErrorActionPreference='Stop'
. $Source
$script:PairedServedRetryDelaySeconds=0
$Bundle=Join-Path $Work 'bundle'
$Prefix='pc-helper/0.3.0-rc1/'
$Artifacts=@('padiem-user-helper.exe','padiem-document-parser.exe','pc-helper-manifest.json')
$digests=@{}
foreach($name in $Artifacts){
    $digests[$name]=(Get-FileHash -LiteralPath (Join-Path $Bundle $name) -Algorithm SHA256).Hash.ToLowerInvariant()
}
$script:events=New-Object System.Collections.ArrayList
$script:stored=@{}   # bucket key -> file holding the stored bytes
$script:lag=@{}      # bucket key -> throwaway-query answers still 404 after the upload
$script:stale=@{}    # bucket key -> plain-URL answers still served from a kept 404
$helperKey=$Prefix+$Artifacts[0]
if($Case -eq 'partial_rerun'){$script:stored[$helperKey]=Join-Path $Bundle $Artifacts[0]}
if($Case -eq 'bucket_conflict'){$script:stored[$helperKey]=Join-Path $Work 'wrong.bin'}
if($Case -eq 'lag'){foreach($name in $Artifacts){$script:lag[$Prefix+$name]=2}}
if($Case -eq 'stale_plain'){foreach($name in $Artifacts){$script:stale[$Prefix+$name]=2}}
function Invoke-FakeWrangler {
    $a=@($args)
    $key=$a[3].Substring($a[3].IndexOf('/')+1)
    if($a[2] -eq 'put'){
        $script:events.Add("PUT $key") | Out-Null
        $script:stored[$key]=$a[[array]::IndexOf($a,'--file')+1]
        $global:LASTEXITCODE=0
        return
    }
    $script:events.Add("BUCKET $key") | Out-Null
    $file=([string]($a | Where-Object {$_ -like '--file=*'})).Substring(7)
    # The real wrangler leaves an empty file behind when the key is absent.
    [IO.File]::WriteAllBytes($file,[byte[]]@())
    if($Case -eq 'bucket_error'){
        Write-Output 'fetch failed: network is unreachable'
        $global:LASTEXITCODE=1
        return
    }
    if($script:stored.ContainsKey($key)){
        Copy-Item -LiteralPath $script:stored[$key] -Destination $file -Force
        Write-Output 'Download complete.'
        $global:LASTEXITCODE=0
        return
    }
    Write-Output 'ERROR The specified key does not exist.'
    $global:LASTEXITCODE=1
}
function ThrowStatus([int]$code){
    $failure=[System.Exception]::new("fixture HTTP $code")
    $response=[pscustomobject]@{StatusCode=[System.Net.HttpStatusCode]$code}
    $failure | Add-Member -MemberType NoteProperty -Name Response -Value $response
    throw $failure
}
function Invoke-WebRequest {
    param([Parameter(Mandatory=$true)][string]$Uri,[switch]$UseBasicParsing,[switch]$PassThru,
          [string]$OutFile,[int]$MaximumRedirection,[int]$TimeoutSec)
    $fresh=$Uri.Contains('?pc_check=')
    $plain=($Uri -split '\?')[0]
    $key=$plain.Substring($plain.IndexOf('/pc-helper/')+1)
    $kind='plain'
    if($fresh){$kind='fresh'}
    $script:events.Add("WEB $kind $key") | Out-Null
    if(-not $script:stored.ContainsKey($key)){ThrowStatus 404}
    if($Case -eq 'always_404'){ThrowStatus 404}
    if($fresh -and $script:lag.ContainsKey($key) -and $script:lag[$key] -gt 0){$script:lag[$key]--; ThrowStatus 404}
    if(-not $fresh -and $script:stale.ContainsKey($key) -and $script:stale[$key] -gt 0){$script:stale[$key]--; ThrowStatus 404}
    $source=$script:stored[$key]
    if($Case -eq 'digest_mismatch'){$source=Join-Path $Work 'wrong.bin'}
    Copy-Item -LiteralPath $source -Destination $OutFile -Force
    return [pscustomobject]@{StatusCode=200}
}
$wrangler=[pscustomobject]@{Source='Invoke-FakeWrangler'}
$publish=@{BaseUrl='https://downloads.padiem.net';Bucket='padiem-pc-helper-releases';Prefix=$Prefix;
           Artifacts=$Artifacts;Bundle=$Bundle;ShaSet=$digests;Wrangler=$wrangler;OutRoot=$Work}
try {
    Publish-PairedArtifacts @publish
    Write-Output 'PAIRED_PUBLISH_RESULT=ok'
} catch {
    Write-Output ('PAIRED_PUBLISH_RESULT=fail ' + $_.Exception.Message)
}
Write-Output ('EVENTS=' + ($script:events -join ';'))
"""


def _run(tmp_path: Path, case: str) -> tuple[str, list[str]]:
    assert POWERSHELL
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    for name in ARTIFACTS:
        (bundle / name).write_bytes(("padiem fixture " + name).encode("ascii"))
    (tmp_path / "wrong.bin").write_bytes(b"other bytes\n")
    driver = tmp_path / "driver.ps1"
    driver.write_text(DRIVER, encoding="utf-8")
    args = [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(driver), "-Source", str(PUBLISH), "-Case", case, "-Work", str(tmp_path)]
    env = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
    done = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120, env=env)
    assert done.returncode == 0, done.stdout + done.stderr
    match = re.search(r"(?m)^EVENTS=(.*)$", done.stdout)
    assert match, done.stdout
    events = [item for item in match.group(1).strip().split(";") if item]
    return done.stdout, events


def _fresh_upload(name: str, *, fresh: int = 1, plain: int = 1) -> list[str]:
    key = PREFIX + name
    return ([f"BUCKET {key}", f"PUT {key}"]
            + [f"WEB fresh {key}"] * fresh + [f"WEB plain {key}"] * plain)


def test_the_public_url_is_asked_only_after_the_bytes_are_in_the_bucket():
    helper = SCRIPT.read_text(encoding="utf-8")
    publish = PUBLISH.read_text(encoding="utf-8")
    assert "release-windows-paired-publish.ps1" in helper
    assert re.search(r"(?m)^\$script:PairedServedRetryLimit=36$", publish)
    assert re.search(r"(?m)^\$script:PairedServedRetryDelaySeconds=5$", publish)
    start = publish.index("function Publish-PairedArtifacts")
    body = publish[start:]
    # The publish loop never asks the public URL itself; only the wait after the upload does.
    assert "Invoke-WebRequest" not in body and "Get-PairedServedStatus" not in body
    assert body.index("Get-PairedBucketDigest -Wrangler") < body.index("immutable_release_conflict")
    assert body.index("immutable_release_conflict") < body.index("& $Wrangler.Source @fileArgs")
    assert body.index("& $Wrangler.Source @fileArgs") < body.index("Wait-PairedServedDigest -Name")
    # Only a "key does not exist" answer means absent; anything else stops before an upload.
    bucket = publish[publish.index("function Get-PairedBucketDigest"):start]
    assert "specified key does not exist" in bucket and "release_existing_digest_unavailable" in bucket
    # The wait asks with a throwaway query first, then the plain URL; a wrong digest never retries.
    wait = publish[publish.index("function Wait-PairedServedDigest"):publish.index("function Get-PairedBucketDigest")]
    assert "?pc_check=" in wait and "NewGuid" in wait
    assert wait.index("paired_served_digest_mismatch") < wait.index("Start-Sleep")
    assert "paired_served_uploaded_but_not_visible" in wait


@pytest.mark.skipif(POWERSHELL is None, reason="Windows PowerShell fixture")
def test_a_fresh_release_checks_the_bucket_then_uploads_then_asks_the_public_url(tmp_path):
    out, events = _run(tmp_path, "fresh")
    assert "PAIRED_PUBLISH_RESULT=ok" in out
    assert events == [e for name in ARTIFACTS for e in _fresh_upload(name)]


@pytest.mark.skipif(POWERSHELL is None, reason="Windows PowerShell fixture")
def test_a_rerun_after_a_partial_publish_uploads_only_the_missing_files(tmp_path):
    out, events = _run(tmp_path, "partial_rerun")
    assert "PAIRED_PUBLISH_RESULT=ok" in out
    helper = PREFIX + HELPER
    assert events == ([f"BUCKET {helper}", f"WEB fresh {helper}", f"WEB plain {helper}"]
                      + _fresh_upload(PARSER) + _fresh_upload(MANIFEST))
    assert f"PUT {helper}" not in events


@pytest.mark.skipif(POWERSHELL is None, reason="Windows PowerShell fixture")
def test_a_throwaway_query_keeps_waiting_through_a_lagging_404(tmp_path):
    out, events = _run(tmp_path, "lag")
    assert "PAIRED_PUBLISH_RESULT=ok" in out
    assert events == [e for name in ARTIFACTS for e in _fresh_upload(name, fresh=3)]


@pytest.mark.skipif(POWERSHELL is None, reason="Windows PowerShell fixture")
def test_a_kept_404_on_the_plain_url_is_waited_out_after_the_origin_served_the_bytes(tmp_path):
    out, events = _run(tmp_path, "stale_plain")
    assert "PAIRED_PUBLISH_RESULT=ok" in out
    assert events == [e for name in ARTIFACTS for e in _fresh_upload(name, plain=3)]


@pytest.mark.skipif(POWERSHELL is None, reason="Windows PowerShell fixture")
def test_an_upload_that_never_shows_is_named_apart_after_the_full_wait(tmp_path):
    out, events = _run(tmp_path, "always_404")
    assert "PAIRED_PUBLISH_RESULT=fail" in out
    assert "paired_served_uploaded_but_not_visible" in out and "404" in out
    key = PREFIX + HELPER
    assert events == [f"BUCKET {key}", f"PUT {key}"] + [f"WEB fresh {key}"] * 36


@pytest.mark.skipif(POWERSHELL is None, reason="Windows PowerShell fixture")
def test_a_wrong_served_digest_fails_at_once_without_retry(tmp_path):
    out, events = _run(tmp_path, "digest_mismatch")
    assert "paired_served_digest_mismatch" in out
    assert events == _fresh_upload(HELPER, plain=0)


@pytest.mark.skipif(POWERSHELL is None, reason="Windows PowerShell fixture")
def test_different_bytes_already_in_the_bucket_stop_before_any_upload_or_public_request(tmp_path):
    out, events = _run(tmp_path, "bucket_conflict")
    assert "immutable_release_conflict" in out
    assert events == [f"BUCKET {PREFIX + HELPER}"]


@pytest.mark.skipif(POWERSHELL is None, reason="Windows PowerShell fixture")
def test_a_bucket_answer_that_is_not_key_missing_stops_instead_of_uploading(tmp_path):
    out, events = _run(tmp_path, "bucket_error")
    assert "release_existing_digest_unavailable" in out
    assert events == [f"BUCKET {PREFIX + HELPER}"]
