# #8953 3c PR2: one immutable helper/parser/manifest release; no extra updater.
# Build and assembly only by default. -Publish is an explicitly reviewed action.
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$OutRoot,[switch]$Publish,
      [string]$Bucket='padiem-pc-helper-releases',
      [string]$BaseUrl='https://downloads.padiem.net')
$ErrorActionPreference='Stop'
$Here=$PSScriptRoot
$OutRoot=[IO.Path]::GetFullPath($OutRoot)
New-Item -ItemType Directory -Force -Path $OutRoot | Out-Null
$HelperRoot=Join-Path $OutRoot 'helper'
$ParserRoot=Join-Path $OutRoot 'parser'
$ReleaseRoot=Join-Path $OutRoot 'release'
if(Test-Path (Join-Path $ReleaseRoot 'bundle')){throw 'paired_release_already_exists'}
$helperLines=@(& (Join-Path $Here 'build-windows-helper.ps1') -OutRoot $HelperRoot)
$helper=@($helperLines|ForEach-Object{try{$_|ConvertFrom-Json -ErrorAction Stop}catch{$null}}|Where-Object{$_.ok})[-1]
if(-not $helper){throw 'helper_build_failed'}
$parserLines=@(& (Join-Path $Here 'build-windows-document-parser.ps1') -OutRoot $ParserRoot)
$parser=@($parserLines|ForEach-Object{try{$_|ConvertFrom-Json -ErrorAction Stop}catch{$null}}|Where-Object{$_.ok})[-1]
if(-not $parser){throw 'parser_build_failed'}
if($helper.version -cne $parser.version){throw 'paired_release_version_mismatch'}
$helper.sha256=([string]$helper.sha256).ToLowerInvariant()
$ParserExe=Join-Path $ParserRoot 'dist\padiem-document-parser.exe'
if(-not(Test-Path -LiteralPath $ParserExe -PathType Leaf)){throw 'parser_executable_missing'}
$HelperReceipt=Join-Path $OutRoot 'helper-receipt.json'
[IO.File]::WriteAllText($HelperReceipt,($helper|ConvertTo-Json -Compress),[Text.UTF8Encoding]::new($false))
$assembly=@{
    HelperExe=$helper.exe
    ParserExe=$ParserExe
    HelperReceiptPath=$HelperReceipt
    OutRoot=$ReleaseRoot
}
$assembled=@(& (Join-Path $Here 'assemble-windows-pc-helper-release.ps1') @assembly)
$receipt=@($assembled|ForEach-Object{try{$_|ConvertFrom-Json}catch{$null}}|Where-Object{$_.ok})[-1]
if(-not $receipt){throw 'paired_manifest_build_failed'}
$Bundle=Join-Path $ReleaseRoot 'bundle'
$ManifestPath=Join-Path $Bundle 'pc-helper-manifest.json'
$Manifest=Get-Content -LiteralPath $ManifestPath -Raw -Encoding UTF8|ConvertFrom-Json
if($Manifest.version -cne $helper.version -or $Manifest.artifacts.Count -ne 2){throw 'paired_manifest_shape_invalid'}
$Artifacts=@('padiem-user-helper.exe','padiem-document-parser.exe','pc-helper-manifest.json')
$Version=$helper.version
$Prefix="pc-helper/$Version/"
$shaSet=@{}
foreach($Name in $Artifacts){
    $Path=Join-Path $Bundle $Name
    if(-not(Test-Path -LiteralPath $Path -PathType Leaf)){throw 'paired_member_missing'}
    $shaSet[$Name]=(Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}
if($shaSet['pc-helper-manifest.json'] -cne $receipt.manifest_sha256 -or
   $shaSet['padiem-user-helper.exe'] -cne $helper.sha256 -or
   $shaSet['padiem-document-parser.exe'] -cne $parser.sha256){throw 'paired_digest_mismatch'}
if($Publish){
    if($BaseUrl -cne 'https://downloads.padiem.net' -or
       $Bucket -cne 'padiem-pc-helper-releases'){throw 'unreviewed_release_target'}
    $wrangler=Get-Command wrangler.cmd -ErrorAction SilentlyContinue
    if(-not $wrangler){throw 'wrangler_unavailable'}
    foreach($Name in $Artifacts){
        $url="$BaseUrl/$Prefix$Name"
        $tmp=Join-Path $OutRoot ('served-'+$Name)
        $existing=$false
        try {
            $response=Invoke-WebRequest -Uri $url -UseBasicParsing -PassThru -OutFile $tmp -MaximumRedirection 0 -TimeoutSec 30
            $existing=$response.StatusCode -eq 200
        } catch {
            $status=$_.Exception.Response.StatusCode.value__
            if($status -ne 404){throw 'release_existing_digest_unavailable'}
        }
        if($existing){
            if((Get-FileHash $tmp -Algorithm SHA256).Hash.ToLowerInvariant() -cne $shaSet[$Name]){
                throw 'immutable_release_conflict'
            }
        } else {
            $fileArgs=@('r2','object','put',"$Bucket/$Prefix$Name",'--file',(Join-Path $Bundle $Name),
                        '--content-type','application/octet-stream','--remote')
            & $wrangler.Source @fileArgs
            if($LASTEXITCODE -ne 0){throw 'paired_publish_failed'}
            Invoke-WebRequest -Uri $url -UseBasicParsing -OutFile $tmp -MaximumRedirection 0 -TimeoutSec 30|Out-Null
            if((Get-FileHash $tmp -Algorithm SHA256).Hash.ToLowerInvariant() -cne $shaSet[$Name]){
                throw 'paired_served_digest_mismatch'
            }
        }
        if(Test-Path $tmp){Remove-Item -LiteralPath $tmp -Force}
    }
}
[ordered]@{
    ok=$true
    version=$Version
    published=[bool]$Publish
    helper_url="$BaseUrl/$Prefix"+'padiem-user-helper.exe'
    helper_sha256=$shaSet['padiem-user-helper.exe']
    parser_sha256=$shaSet['padiem-document-parser.exe']
    manifest_sha256=$shaSet['pc-helper-manifest.json']
    rollout='same-version-single-manifest'
    production_config_changed=$false
} | ConvertTo-Json -Compress
