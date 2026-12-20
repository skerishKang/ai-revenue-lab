# #7978: the -Publish half of release-windows-paired-helper.ps1.
# Whether a file is already stored is decided from the bucket itself, never from the
# public URL: a GET for an object that is not there yet makes the edge keep that 404
# (it carries max-age=14400) and the upload that follows stays hidden behind it.
# A fresh upload is then confirmed against the public URL in two steps, both with the
# exact digest: first with a throwaway query string (its own cache key, so it neither
# meets nor refreshes an old 404), then on the plain URL that PCs download.
$script:PairedServedRetryLimit=36
$script:PairedServedRetryDelaySeconds=5

function Get-PairedServedStatus {
    param([Parameter(Mandatory=$true)][string]$Url,[Parameter(Mandatory=$true)][string]$OutFile)
    try {
        $response=Invoke-WebRequest -Uri $Url -UseBasicParsing -PassThru -OutFile $OutFile -MaximumRedirection 0 -TimeoutSec 30
        return [int]$response.StatusCode
    } catch {
        $failed=$_.Exception.Response
        if($null -ne $failed -and $null -ne $failed.StatusCode){return [int]$failed.StatusCode}
        return -1
    }
}

function Test-PairedServedRetryable {
    param([int]$Status)
    # A fresh upload can stay invisible for a few seconds, and a transient
    # network/server answer says nothing about the bytes. A served digest is
    # never retried.
    if($Status -eq 404 -or $Status -eq -1){return $true}
    if($Status -eq 408 -or $Status -eq 429){return $true}
    if($Status -ge 500){return $true}
    return $false
}

function Wait-PairedServedDigest {
    param([Parameter(Mandatory=$true)][string]$Name,[Parameter(Mandatory=$true)][string]$Url,
          [Parameter(Mandatory=$true)][string]$OutFile,[Parameter(Mandatory=$true)][string]$Sha256,
          [int]$Limit=$script:PairedServedRetryLimit,
          [int]$DelaySeconds=$script:PairedServedRetryDelaySeconds)
    foreach($fresh in $true,$false){
        $served=$false
        for($attempt=1;$attempt -le $Limit -and -not $served;$attempt++){
            $request=$Url
            if($fresh){$request=$Url+'?pc_check='+[Guid]::NewGuid().ToString('N')}
            $status=Get-PairedServedStatus -Url $request -OutFile $OutFile
            if($status -eq 200){
                if((Get-FileHash -LiteralPath $OutFile -Algorithm SHA256).Hash.ToLowerInvariant() -cne $Sha256){
                    throw 'paired_served_digest_mismatch'
                }
                $served=$true
            } elseif(-not (Test-PairedServedRetryable -Status $status)){
                throw "paired_served_check_failed: HTTP $status from the public URL for $Name"
            } elseif($attempt -lt $Limit){
                Start-Sleep -Seconds $DelaySeconds
            }
        }
        if(-not $served){
            throw "paired_served_uploaded_but_not_visible: $Name was uploaded, but the public URL still returned 404 after $Limit checks"
        }
    }
}

function Get-PairedBucketDigest {
    # SHA-256 of what the bucket already stores under $Key, or $null when the key is absent.
    # Only wrangler's "key does not exist" answer means absent; any other failure stops the
    # release, because an unknown state must never lead to an upload.
    param([Parameter(Mandatory=$true)]$Wrangler,[Parameter(Mandatory=$true)][string]$Bucket,
          [Parameter(Mandatory=$true)][string]$Key,[Parameter(Mandatory=$true)][string]$OutFile)
    $log=$OutFile+'.log'
    foreach($stale in $OutFile,$log){if(Test-Path -LiteralPath $stale){Remove-Item -LiteralPath $stale -Force}}
    $previous=$ErrorActionPreference
    $ErrorActionPreference='Continue'
    try {
        & $Wrangler.Source r2 object get "$Bucket/$Key" --remote "--file=$OutFile" *> $log
        $exit=$LASTEXITCODE
    } finally {
        $ErrorActionPreference=$previous
    }
    $stored=$null
    if($exit -eq 0 -and (Test-Path -LiteralPath $OutFile -PathType Leaf)){
        $stored=(Get-FileHash -LiteralPath $OutFile -Algorithm SHA256).Hash.ToLowerInvariant()
    } elseif(-not ((Test-Path -LiteralPath $log) -and
                   (Select-String -LiteralPath $log -Pattern 'specified key does not exist' -Quiet))){
        throw 'release_existing_digest_unavailable'
    }
    foreach($leftover in $OutFile,$log){if(Test-Path -LiteralPath $leftover){Remove-Item -LiteralPath $leftover -Force}}
    return $stored
}

function Publish-PairedArtifacts {
    param([Parameter(Mandatory=$true)][string]$BaseUrl,[Parameter(Mandatory=$true)][string]$Bucket,
          [Parameter(Mandatory=$true)][string]$Prefix,[Parameter(Mandatory=$true)][string[]]$Artifacts,
          [Parameter(Mandatory=$true)][string]$Bundle,[Parameter(Mandatory=$true)][hashtable]$ShaSet,
          [Parameter(Mandatory=$true)]$Wrangler,[Parameter(Mandatory=$true)][string]$OutRoot)
    foreach($Name in $Artifacts){
        $url="$BaseUrl/$Prefix$Name"
        $tmp=Join-Path $OutRoot ('served-'+$Name)
        $stored=Get-PairedBucketDigest -Wrangler $Wrangler -Bucket $Bucket -Key "$Prefix$Name" `
            -OutFile (Join-Path $OutRoot ('stored-'+$Name))
        if($null -ne $stored){
            if($stored -cne $ShaSet[$Name]){
                throw 'immutable_release_conflict'
            }
        } else {
            $fileArgs=@('r2','object','put',"$Bucket/$Prefix$Name",'--file',(Join-Path $Bundle $Name),
                        '--content-type','application/octet-stream','--remote')
            & $Wrangler.Source @fileArgs
            if($LASTEXITCODE -ne 0){throw 'paired_publish_failed'}
        }
        Wait-PairedServedDigest -Name $Name -Url $url -OutFile $tmp -Sha256 $ShaSet[$Name]
        if(Test-Path $tmp){Remove-Item -LiteralPath $tmp -Force}
    }
}
