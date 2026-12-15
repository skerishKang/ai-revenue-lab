# #9942: one command from a CI candidate build to reviewed env values.
# Downloads the pc-helper-paired-candidate artifact of a CI run, verifies the
# bundle against its manifest digests, optionally publishes through the
# existing paired publish half, re-downloads from the public URL to verify,
# and prints the four PC_USER_HELPER_* values for the server .env.
# Dry-run is the default: without -Publish nothing is uploaded.
[CmdletBinding()]
param([string]$RunId,[string]$ArtifactDir,[switch]$Publish,
      [string]$OutRoot='',
      [string]$BaseUrl='https://downloads.padiem.net',
      [string]$Bucket='padiem-pc-helper-releases',
      [string]$Repo='skerishKang/ai-revenue-lab')
$ErrorActionPreference='Stop'
$ProductionBaseUrl='https://downloads.padiem.net'
$ProductionBucket='padiem-pc-helper-releases'
$Artifacts=@('padiem-user-helper.exe','padiem-document-parser.exe','pc-helper-manifest.json')
$ExpectedMembers=@('padiem-user-helper.exe','padiem-document-parser.exe')
if([string]::IsNullOrWhiteSpace($RunId) -eq [string]::IsNullOrWhiteSpace($ArtifactDir)){
    throw 'helper_release_run_id_xor_artifact_dir_required'
}
if($Publish -and ($BaseUrl -cne $ProductionBaseUrl -or $Bucket -cne $ProductionBucket)){
    throw 'unreviewed_release_target'
}
$PublishScript=Join-Path $PSScriptRoot '..\apps\claw-connect\release-windows-paired-publish.ps1'
. ([IO.Path]::GetFullPath($PublishScript))
if(-not $OutRoot){
    $tag=if($RunId){$RunId}else{[Guid]::NewGuid().ToString('N').Substring(0,8)}
    $OutRoot=Join-Path ([IO.Path]::GetTempPath()) "helper-release-$tag"
}
New-Item -ItemType Directory -Force -Path $OutRoot | Out-Null
if($RunId){
    $gh=Get-Command gh -ErrorAction SilentlyContinue
    if(-not $gh){throw 'gh_unavailable'}
    $downloadDir=Join-Path $OutRoot 'artifact'
    & $gh.Source run download $RunId --repo $Repo --name 'pc-helper-paired-candidate' --dir $downloadDir
    if($LASTEXITCODE -ne 0){throw 'candidate_download_failed'}
    $ArtifactDir=$downloadDir
}
function Get-Digest([string]$Path){
    (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}
$bundleDir=$null
$memberPath=@{}
foreach($Name in $Artifacts){
    $found=@(Get-ChildItem -LiteralPath $ArtifactDir -Recurse -File -Filter $Name)
    if($found.Count -ne 1){throw "candidate_artifact_missing: $Name"}
    $memberPath[$Name]=$found[0].FullName
    $dir=[IO.Path]::GetDirectoryName($found[0].FullName)
    if($null -eq $bundleDir){$bundleDir=$dir}
    elseif($bundleDir -cne $dir){throw 'candidate_bundle_split'}
}
$manifest=Get-Content -LiteralPath $memberPath['pc-helper-manifest.json'] -Raw -Encoding UTF8 | ConvertFrom-Json
if($manifest.schema -ne 1 -or $manifest.artifacts.Count -ne 2){throw 'candidate_manifest_shape_invalid'}
$shaSet=@{}
for($i=0;$i -lt $ExpectedMembers.Count;$i++){
    $item=$manifest.artifacts[$i]
    $Name=$ExpectedMembers[$i]
    if($item.filename -cne $Name){throw "candidate_digest_mismatch: $Name manifest entry"}
    if((Get-Item -LiteralPath $memberPath[$Name]).Length -ne [long]$item.size_bytes -or
       (Get-Digest $memberPath[$Name]) -cne ([string]$item.sha256).ToLowerInvariant()){
        throw "candidate_digest_mismatch: $Name"
    }
    $shaSet[$Name]=Get-Digest $memberPath[$Name]
}
$shaSet['pc-helper-manifest.json']=Get-Digest $memberPath['pc-helper-manifest.json']
$Version=[string]$manifest.version
if(-not $Version){throw 'candidate_manifest_shape_invalid'}
$Prefix="pc-helper/$Version/"
function Test-ServedConflict {
    foreach($Name in $Artifacts){
        $tmp=Join-Path $OutRoot ('check-'+$Name)
        $status=Get-PairedServedStatus -Url "$BaseUrl/$Prefix$Name" -OutFile $tmp
        if($status -eq 200){
            if((Get-Digest $tmp) -cne $shaSet[$Name]){
                throw "immutable_release_conflict: $Name already served with different bytes"
            }
        } elseif($status -ne 404){
            throw "paired_served_check_failed: HTTP $status from the public URL for $Name"
        }
        if(Test-Path -LiteralPath $tmp){Remove-Item -LiteralPath $tmp -Force}
    }
}
Test-ServedConflict
if($Publish){
    $wrangler=Get-Command wrangler.cmd -ErrorAction SilentlyContinue
    if(-not $wrangler){throw 'wrangler_unavailable'}
    Publish-PairedArtifacts -BaseUrl $BaseUrl -Bucket $Bucket -Prefix $Prefix -Artifacts $Artifacts `
        -Bundle $bundleDir -ShaSet $shaSet -Wrangler $wrangler -OutRoot $OutRoot
    foreach($Name in $Artifacts){
        $tmp=Join-Path $OutRoot ('served-'+$Name)
        $status=Get-PairedServedStatus -Url "$BaseUrl/$Prefix$Name" -OutFile $tmp
        if($status -ne 200 -or (Get-Digest $tmp) -cne $shaSet[$Name]){
            throw "paired_served_digest_mismatch: $Name"
        }
        Remove-Item -LiteralPath $tmp -Force
    }
}
Write-Output "HELPER_RELEASE_VERSION=$Version"
Write-Output "HELPER_RELEASE_PUBLISHED=$([bool]$Publish)"
Write-Output "PC_USER_HELPER_INSTALL_URL=$BaseUrl/$Prefix$('padiem-user-helper.exe')"
Write-Output "PC_USER_HELPER_SHA256=$($shaSet['padiem-user-helper.exe'])"
Write-Output "PC_USER_HELPER_PARSER_SHA256=$($shaSet['padiem-document-parser.exe'])"
Write-Output "PC_USER_HELPER_MANIFEST_SHA256=$($shaSet['pc-helper-manifest.json'])"
