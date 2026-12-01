"""#8953 3c PR2: paired fresh-install stages only from server-pinned releases.

The helper's existing SYSTEM-only installation creates the locked ProgramData
folder. This fragment adds no separate updater or customer privilege grant.
"""
from __future__ import annotations

from .pc_helper_pair_release import has_pair, paired_or_legacy
from padiem_ai_core.powershell_literal import ps_literal

_PREPARE = r'''
  $pairRoot=Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'Padiem'
  $pairExe=Join-Path $pairRoot 'padiem-document-parser.exe'
  $pairManifest=Join-Path $pairRoot 'pc-helper-manifest.json'
  $pairInstalledCommitted=$false
  if((Test-Path $padiemExe) -or (Test-Path $padiemStatus) -or
     (Test-Path $pairExe) -or (Test-Path $pairManifest)){
    throw 'existing_release_requires_update'
  }
  $pairStage=Join-Path ([IO.Path]::GetTempPath()) ('padiem-pair-'+[guid]::NewGuid().ToString('N'))
  [void][IO.Directory]::CreateDirectory($pairStage)
  $pairParserSource=Join-Path $pairStage 'padiem-document-parser.exe'
  $pairManifestSource=Join-Path $pairStage 'pc-helper-manifest.json'
  function Receive-PairedInstall($url,$path,$expected,$maxBytes){
    $uri=[Uri]$url
    if($uri.Scheme -ne 'https' -or $uri.IdnHost -cne 'downloads.padiem.net' -or
       $uri.Port -ne 443 -or $uri.Query -or $uri.Fragment -or $uri.UserInfo){throw 'paired_url_invalid'}
    $request=[Net.HttpWebRequest]::Create($uri)
    $request.AllowAutoRedirect=$false
    $request.Timeout=30000  # tier-limit-keep: 4 download physical protection
    $request.ReadWriteTimeout=30000  # tier-limit-keep: 4 download physical protection
    $response=$request.GetResponse()
    try {
      if([int]$response.StatusCode -ne 200 -or
         $response.ResponseUri.AbsoluteUri -cne $url){throw 'paired_redirect_refused'}
      $inputStream=$response.GetResponseStream()
      $outputStream=[IO.File]::Open($path,'CreateNew','Write','None')
      try {
        $buffer=New-Object byte[] 65536
        $total=0L
        while(($n=$inputStream.Read($buffer,0,$buffer.Length)) -gt 0){
          $total+=$n
          if($total -gt $maxBytes){throw 'paired_payload_too_large'}
          $outputStream.Write($buffer,0,$n)
        }
      } finally {$outputStream.Dispose();$inputStream.Dispose()}
    } finally {$response.Dispose()}
    if((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant() -cne $expected){
      throw 'paired_digest_mismatch'
    }
  }
  Receive-PairedInstall $pairParserUrl $pairParserSource $pairParserSha 268435456  # tier-limit-keep: 4 download physical protection
  Receive-PairedInstall $pairManifestUrl $pairManifestSource $pairManifestSha 4096  # tier-limit-keep: 3 manifest receiver
  $pairedList=Get-Content $pairManifestSource -Raw -Encoding UTF8 | ConvertFrom-Json
  $pairFiles=@($pairedList.artifacts)
  if($pairedList.schema -ne 1 -or $pairedList.version -cne $pairVersion -or
     $pairFiles.Count -ne 2 -or
     $pairFiles[0].filename -cne 'padiem-user-helper.exe' -or
     $pairFiles[1].filename -cne 'padiem-document-parser.exe' -or
     $pairFiles[0].sha256 -cne $PadiemUserHelperSha256 -or
     $pairFiles[1].sha256 -cne $pairParserSha){throw 'paired_manifest_invalid'}
  $pairActualVersion=@(& $pairParserSource --version 2>$null)
  if($LASTEXITCODE -ne 0 -or $pairActualVersion.Count -ne 1 -or
     $pairActualVersion[0] -cne $pairVersion){throw 'paired_version_mismatch'}
'''

_FINISH = r'''
  # The helper installer has created the locked ProgramData/Padiem directory.
  if(-not $padiemOk){throw 'helper_provision_failed'}
  $pairOldStatus=Get-Content -LiteralPath $padiemStatus -Raw -Encoding UTF8
  $pairStatusObject=ConvertFrom-Json $pairOldStatus
  if($pairStatusObject.sha256 -cne $PadiemUserHelperSha256){throw 'helper_digest_mismatch'}
  $pairAcl=Get-Acl -LiteralPath $padiemExe
  $pairFinished=$false
  try {
    Copy-Item -LiteralPath $pairParserSource -Destination $pairExe -ErrorAction Stop
    Set-Acl -LiteralPath $pairExe -AclObject $pairAcl
    Copy-Item -LiteralPath $pairManifestSource -Destination $pairManifest -ErrorAction Stop
    Set-Acl -LiteralPath $pairManifest -AclObject $pairAcl
    if((Get-FileHash $pairExe -Algorithm SHA256).Hash.ToLowerInvariant() -cne $pairParserSha -or
       (Get-FileHash $pairManifest -Algorithm SHA256).Hash.ToLowerInvariant() -cne $pairManifestSha){
      throw 'paired_installed_digest_mismatch'
    }
    $pairStatusObject | Add-Member -NotePropertyName parser_sha256 -NotePropertyValue $pairParserSha -Force
    $pairStatusObject | Add-Member -NotePropertyName release_manifest_sha256 -NotePropertyValue $pairManifestSha -Force
    $pairStatusObject | Add-Member -NotePropertyName version -NotePropertyValue $pairVersion -Force
    $pairStatusNew=($pairStatusObject | ConvertTo-Json -Depth 8 -Compress)
    [IO.File]::WriteAllText($padiemStatus,$pairStatusNew,[Text.UTF8Encoding]::new($false))
    if((Get-FileHash $pairExe -Algorithm SHA256).Hash.ToLowerInvariant() -cne $pairParserSha){
      throw 'parser_recheck_failed'
    }
    $pairFinished=$true
  } finally {
    if(-not $pairFinished){
      foreach($row in @(@{path=$pairExe;sha=$pairParserSha},
                         @{path=$pairManifest;sha=$pairManifestSha})){
        if(Test-Path $row.path){
          if((Get-FileHash $row.path -Algorithm SHA256).Hash.ToLowerInvariant() -ceq $row.sha){
            Remove-Item -LiteralPath $row.path -Force
          }
        }
      }
      [IO.File]::WriteAllText($padiemStatus,$pairOldStatus,[Text.UTF8Encoding]::new($false))
    }
  }
'''


def install_fragments(manifest: dict) -> tuple[str, str, str]:
    """One fixed staging source; an incomplete release refuses before rendering."""
    if not paired_or_legacy(manifest):
        raise ValueError("partial companion release")
    if not has_pair(manifest):
        return "", "", ""
    prefix = (
        "  $pairParserUrl=" + ps_literal(manifest["parser_download_url"]) + "\n"
        + "  $pairParserSha=" + ps_literal(manifest["parser_sha256"]) + "\n"
        + "  $pairManifestUrl=" + ps_literal(manifest["release_manifest_url"]) + "\n"
        + "  $pairManifestSha=" + ps_literal(manifest["release_manifest_sha256"]) + "\n"
        + "  $pairVersion=" + ps_literal(manifest["version"]) + "\n"
    )
    rollback = r'''  if($pairStage -and -not $pairInstalledCommitted -and $padiemOk){
    # A freshly installed helper is not a successful release until BOTH
    # companion files and the existing updater registration are verified.
    $task=Get-ScheduledTask -TaskPath '\Padiem\' -TaskName 'PadiemUserSessionHelper' -ErrorAction SilentlyContinue
    if($task){
      Stop-ScheduledTask -TaskPath '\Padiem\' -TaskName 'PadiemUserSessionHelper' -ErrorAction SilentlyContinue
      Unregister-ScheduledTask -TaskPath '\Padiem\' -TaskName 'PadiemUserSessionHelper' -Confirm:$false
    }
    foreach($item in @(@{p=$padiemExe;sha=$PadiemUserHelperSha256},
                        @{p=$pairExe;sha=$pairParserSha},
                        @{p=$pairManifest;sha=$pairManifestSha})){
      if(Test-Path -LiteralPath $item.p){
        if((Get-FileHash -LiteralPath $item.p -Algorithm SHA256).Hash.ToLowerInvariant() -cne $item.sha){
          throw 'rollback_untrusted_member'
        }
        Remove-Item -LiteralPath $item.p -Force
      }
    }
    foreach($name in @('helper-status.json','helper.secret')){
      $owned=Join-Path $pairRoot $name
      if(Test-Path $owned){Remove-Item -LiteralPath $owned -Force}
    }
  }
  if($pairStage -and (Test-Path $pairStage)){
    Remove-Item -LiteralPath $pairStage -Recurse -Force
  }
'''
    return prefix + _PREPARE, _FINISH, rollback
