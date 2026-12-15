# #9942: one command from a CI candidate build to reviewed env values.
# Downloads the pc-helper-paired-candidate artifact of a CI run, verifies the
# bundle against its manifest digests, checks the release bucket directly
# (a public-URL 404 is never proof of absence), optionally publishes only
# what the bucket lacks through the existing paired publish half,
# re-downloads from the public URL to verify, and prints the four
# PC_USER_HELPER_* values for the server .env. With -ApplyEnv (requires
# -Publish) it also applies those values on the server over ssh through the
# COM2 WSL root shell (ssh $Com2Host wsl -u root -- bash -s): COM2's ssh lands
# in a Windows shell that has no sudo.
# Dry-run is the default: without -Publish nothing is uploaded.
[CmdletBinding()]
param([string]$RunId,[string]$ArtifactDir,[switch]$Publish,[switch]$ApplyEnv,
      [string]$OutRoot='',
      [string]$BaseUrl='https://downloads.padiem.net',
      [string]$Bucket='padiem-pc-helper-releases',
      [string]$Repo='skerishKang/ai-revenue-lab',
      [string]$R2ObjectDir='',
      [string]$Com2Host='comp2')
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
if($ApplyEnv -and -not $Publish){throw 'applyenv_requires_publish'}
$PublishScript=Join-Path $PSScriptRoot '..\apps\claw-connect\release-windows-paired-publish.ps1'
. ([IO.Path]::GetFullPath($PublishScript))
# A freshly uploaded R2 object can stay 404 on the public host for minutes
# (rc9 took minutes, not the library's 40 s). Wait longer here; a wrong served
# digest still fails at once, and a 404 that outlasts the wait is reported as
# a visibility delay instead of an upload or digest failure.
$script:PairedServedRetryLimit=36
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
    $stream = [IO.File]::OpenRead($Path)
    $sha256 = [Security.Cryptography.SHA256]::Create()
    try {
        return [BitConverter]::ToString($sha256.ComputeHash($stream)).Replace('-', '').ToLowerInvariant()
    } finally {
        $sha256.Dispose()
        $stream.Dispose()
    }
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
# Bucket-direct existence check (#9942 step 2): the public URL can lag the
# bucket (an uploaded parser still answered 404), so absence is proven only
# by the bucket itself. R2ObjectDir mirrors the bucket locally for tests.
function Get-BucketAbsent {
    $absent=@()
    foreach($Name in $Artifacts){
        $key="$Prefix$Name"
        $present=$false
        if($R2ObjectDir){
            $local=Join-Path $R2ObjectDir ($key -replace '/', [IO.Path]::DirectorySeparatorChar)
            if(Test-Path -LiteralPath $local -PathType Leaf){
                if((Get-Digest $local) -cne $shaSet[$Name]){
                    throw "immutable_release_conflict: $Name already stored with different bytes"
                }
                $present=$true
            }
        } else {
            $wrangler=Get-Command wrangler.cmd -ErrorAction SilentlyContinue
            if(-not $wrangler){throw 'wrangler_unavailable'}
            $tmp=Join-Path $OutRoot ('bucket-'+$Name)
            $previous=$ErrorActionPreference
            $ErrorActionPreference='Continue'
            try {
                & $wrangler.Source r2 object get "$Bucket/$key" --remote --file="$tmp" *> $null
                $rc=$LASTEXITCODE
            } finally {
                $ErrorActionPreference=$previous
            }
            if($rc -eq 0 -and (Test-Path -LiteralPath $tmp -PathType Leaf)){
                if((Get-Digest $tmp) -cne $shaSet[$Name]){
                    throw "immutable_release_conflict: $Name already stored with different bytes"
                }
                $present=$true
            }
            if(Test-Path -LiteralPath $tmp){Remove-Item -LiteralPath $tmp -Force}
        }
        if(-not $present){$absent+=$Name}
    }
    return $absent
}
$absent=@(Get-BucketAbsent)
if($Publish){
    try {
        if($absent.Count -gt 0){
            $wrangler=Get-Command wrangler.cmd -ErrorAction SilentlyContinue
            if(-not $wrangler){throw 'wrangler_unavailable'}
            Publish-PairedArtifacts -BaseUrl $BaseUrl -Bucket $Bucket -Prefix $Prefix -Artifacts $absent `
                -Bundle $bundleDir -ShaSet $shaSet -Wrangler $wrangler -OutRoot $OutRoot
        }
        foreach($Name in $Artifacts){
            $tmp=Join-Path $OutRoot ('served-'+$Name)
            Wait-PairedServedDigest -Name $Name -Url "$BaseUrl/$Prefix$Name" -OutFile $tmp -Sha256 $shaSet[$Name]
            Remove-Item -LiteralPath $tmp -Force
        }
    } catch {
        $message=$_.Exception.Message
        if($message -like 'paired_served_uploaded_but_not_visible:*'){
            throw "helper_release_public_url_delayed: $message; the upload is in the bucket and only the public answer lags. Re-run the same command: already-served files are skipped."
        }
        throw
    }
}
if($ApplyEnv){
    $installUrl="$BaseUrl/$Prefix"+'padiem-user-helper.exe'
    foreach($digest in @($shaSet['padiem-user-helper.exe'],$shaSet['padiem-document-parser.exe'],$shaSet['pc-helper-manifest.json'])){
        if($digest -notmatch '^[0-9a-f]{64}$'){throw 'helper_env_apply_failed'}
    }
    if($installUrl -notmatch '^https://[A-Za-z0-9._/-]+$'){throw 'helper_env_apply_failed'}
    $applyPath=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\deploy\host-com2\helper_env_apply.sh'))
    $applyText=([IO.File]::ReadAllText($applyPath) -replace "`r`n","`n")
    $stdinFile=Join-Path $OutRoot 'helper_env_apply.sh'
    [IO.File]::WriteAllText($stdinFile,$applyText,[Text.UTF8Encoding]::new($false))
    $stdoutFile=Join-Path $OutRoot 'helper-env-apply.stdout.txt'
    $stderrFile=Join-Path $OutRoot 'helper-env-apply.stderr.txt'
    $sshArgs=@('-o','BatchMode=yes',$Com2Host,
               'wsl','-u','root','--','bash','-s','--',
               $installUrl,$shaSet['padiem-user-helper.exe'],
               $shaSet['padiem-document-parser.exe'],$shaSet['pc-helper-manifest.json'],'--apply')
    $proc=Start-Process -FilePath 'ssh' -ArgumentList $sshArgs `
        -RedirectStandardInput $stdinFile -RedirectStandardOutput $stdoutFile `
        -RedirectStandardError $stderrFile -PassThru -Wait -NoNewWindow
    foreach($line in (Get-Content -LiteralPath $stdoutFile)){Write-Output $line}
    if($proc.ExitCode -ne 0){throw 'helper_env_apply_failed'}
}
Write-Output "HELPER_RELEASE_VERSION=$Version"
Write-Output "HELPER_RELEASE_PUBLISHED=$([bool]$Publish)"
Write-Output "PC_USER_HELPER_INSTALL_URL=$BaseUrl/$Prefix$('padiem-user-helper.exe')"
Write-Output "PC_USER_HELPER_SHA256=$($shaSet['padiem-user-helper.exe'])"
Write-Output "PC_USER_HELPER_PARSER_SHA256=$($shaSet['padiem-document-parser.exe'])"
Write-Output "PC_USER_HELPER_MANIFEST_SHA256=$($shaSet['pc-helper-manifest.json'])"
