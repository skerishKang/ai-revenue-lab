"""#8953 PR2: paired rollback and integrity tests, fixture-only Windows files."""
from __future__ import annotations
from pathlib import Path
import subprocess
import sys
import runpy
import hashlib
import json
import os
import shutil

import pytest

ROOT = Path(__file__).resolve().parents[3]
UPDATER = runpy.run_path(str(ROOT/"apps/padiem-chat/app/pc_helper_update.py"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))

from install_sandbox import sandboxed_updater  # noqa: E402
POWERSHELL = shutil.which("powershell.exe")
PS = r"""
param([string]$Source,[string]$TestRoot,[string]$Case)
$ErrorActionPreference='Stop'
. $Source -LibraryOnly
$script:Root=$TestRoot
$script:LogPath=Join-Path $TestRoot 'updater.log'
$script:Exe=Join-Path $TestRoot 'helper.exe'
$script:ParserExe=Join-Path $TestRoot 'padiem-document-parser.exe'
$script:BundleManifest=Join-Path $TestRoot 'pc-helper-manifest.json'
$script:Backup=Join-Path $TestRoot 'previous.exe'
$script:ParserBackup=Join-Path $TestRoot 'previous-parser.exe'
$script:ManifestBackup=Join-Path $TestRoot 'previous-manifest.json'
$script:Journal=Join-Path $TestRoot 'pending.json'
$script:Status=Join-Path $TestRoot 'helper-status.json'
function Put($p,$text){[IO.File]::WriteAllText($p,$text,[Text.UTF8Encoding]::new($false))}
function Get-UpdateDigest($p){(Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant()}
function Move-Atomic($src,$target,$sha) {
    Copy-Item -LiteralPath $src -Destination $target -Force
    if((Get-UpdateDigest $target) -cne $sha){throw 'wrong_move'}
}
function Replace-WithoutBackup($source,$target){
    Copy-Item -LiteralPath $source -Destination $target -Force
    Remove-Item -LiteralPath $source -Force
}
function Set-UpdateAcl($path,$sddl){}
function Test-UpdateAcl($path,$sddl){$true}
function Get-UpdateAcl($path){'test-only'}
function Set-Result($status,$result) {
    $status | Add-Member -NotePropertyName update_result -NotePropertyValue $result -Force
    Put $script:Status ($status|ConvertTo-Json -Compress -Depth 6)
}
function Assert($ok,$label){if(-not $ok){throw $label}}
$oldFiles=@('old-helper','old-parser','old-manifest')
$newFiles=@('new-helper','new-parser','new-manifest')
$targets=@($script:Exe,$script:ParserExe,$script:BundleManifest)
$backs=@($script:Backup,$script:ParserBackup,$script:ManifestBackup)
$oldHash=@()
$newHash=@()
for($n=0;$n -lt 3;$n++){
  Put $backs[$n] $oldFiles[$n]
  Put $targets[$n] $oldFiles[$n]
  $oldHash+=Get-UpdateDigest $backs[$n]
  $tmp=Join-Path $TestRoot ('new'+$n)
  Put $tmp $newFiles[$n]
  $newHash+=Get-UpdateDigest $tmp
}
$old=[PSCustomObject]@{status='installed';version='0.3.0-rc1';sha256=$oldHash[0];
    parser_sha256=$oldHash[1];release_manifest_sha256=$oldHash[2]}
$next=[PSCustomObject]@{status='installed';version='0.3.1';sha256=$newHash[0];
    parser_sha256=$newHash[1];release_manifest_sha256=$newHash[2]}
$j=[PSCustomObject]@{paired=$true;old=$old;next=$next;acl='test-only'}
Put $script:Journal ($j|ConvertTo-Json -Depth 8)
for($n=0;$n -lt 2;$n++){Put $targets[$n] $newFiles[$n]}
if($Case -eq 'backup_tamper'){Put $script:ParserBackup 'untrusted';}
if($Case -eq 'backup_tamper'){
  try{Restore-PairedPrevious $j;throw 'unexpected_restore_success'}
  catch {
    Assert ($_.Exception.Message -eq 'rollback_parser_digest_mismatch') 'incorrect refusal'
    Assert (Test-Path $script:Journal) 'journal lost after verification failed'
  }
}else{
  Restore-PairedPrevious $j
  for($n=0;$n -lt 3;$n++){
    Assert ((Get-UpdateDigest $targets[$n]) -ceq $oldHash[$n]) 'mixed release after rollback'
  }
  Assert (-not(Test-Path $script:Journal)) 'journal not cleared'
  $record=Get-Content $script:Status -Raw|ConvertFrom-Json
  Assert ($record.version -eq $old.version) 'old version not restored'
  Assert ($record.update_result -eq 'rollback') 'rollback not recorded'
}
Write-Output ('PAIRED_ROLLBACK_'+$Case.ToUpper()+'=PASS')
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell fixture")
@pytest.mark.parametrize("case", ("partial_failure", "backup_tamper"))
def test_real_paired_rollback_in_owned_sandbox(tmp_path, case):
    assert POWERSHELL
    source = tmp_path/"updater.ps1"
    driver = tmp_path/"driver.ps1"
    source.write_text(sandboxed_updater(UPDATER["helper_update_script"]()),encoding="utf-8")
    driver.write_text(PS,encoding="utf-8")
    response = subprocess.run(
        [POWERSHELL,"-NoProfile","-NonInteractive","-ExecutionPolicy","Bypass",
         "-File",str(driver),"-Source",str(source),"-TestRoot",str(tmp_path),"-Case",case],
        capture_output=True,text=True,timeout=45,
        # An inherited PowerShell 7 module path hides Windows PowerShell 5.1
        # built-ins on hosted runners; use the host's native module discovery.
        env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"},
    )
    assert response.returncode == 0,response.stdout+response.stderr
    assert "PAIRED_ROLLBACK_"+case.upper()+"=PASS" in response.stdout


def test_pair_manifest_is_one_versioned_unit():
    pair_source = runpy.run_path(str(ROOT / "apps/padiem-chat/app/pc_helper_pair_release.py"))
    release_pair_from_helper = pair_source["release_pair_from_helper"]
    paired_or_legacy = pair_source["paired_or_legacy"]
    url="https://downloads.padiem.net/pc-helper/0.3.0-rc1/padiem-user-helper.exe"
    pair=release_pair_from_helper(url,"a"*64,"b"*64)
    assert pair is not None
    source={"download_url":url,"version":"0.3.0-rc1","sha256":"c"*64,**pair}
    assert paired_or_legacy(source)
    for missing in pair:
        altered=dict(source)
        del altered[missing]
        assert not paired_or_legacy(altered)
    assert release_pair_from_helper("https://attacker.test/pc-helper/0.3.0-rc1/padiem-user-helper.exe",
                                    "a"*64,"b"*64) is None
