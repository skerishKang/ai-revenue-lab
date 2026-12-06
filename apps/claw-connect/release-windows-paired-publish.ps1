# #7978: the -Publish half of release-windows-paired-helper.ps1.
# A byte-identical re-run skips what is already served; a fresh upload is then
# confirmed against the public URL, which can be briefly invisible (404).
$script:PairedServedRetryLimit=8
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
    for($attempt=1;$attempt -le $Limit;$attempt++){
        $status=Get-PairedServedStatus -Url $Url -OutFile $OutFile
        if($status -eq 200){
            if((Get-FileHash -LiteralPath $OutFile -Algorithm SHA256).Hash.ToLowerInvariant() -cne $Sha256){
                throw 'paired_served_digest_mismatch'
            }
            return
        }
        if(-not (Test-PairedServedRetryable -Status $status)){
            throw "paired_served_check_failed: HTTP $status from the public URL for $Name"
        }
        if($attempt -lt $Limit){Start-Sleep -Seconds $DelaySeconds}
    }
    throw "paired_served_uploaded_but_not_visible: $Name was uploaded, but the public URL still returned 404 after $Limit checks"
}

function Publish-PairedArtifacts {
    param([Parameter(Mandatory=$true)][string]$BaseUrl,[Parameter(Mandatory=$true)][string]$Bucket,
          [Parameter(Mandatory=$true)][string]$Prefix,[Parameter(Mandatory=$true)][string[]]$Artifacts,
          [Parameter(Mandatory=$true)][string]$Bundle,[Parameter(Mandatory=$true)][hashtable]$ShaSet,
          [Parameter(Mandatory=$true)]$Wrangler,[Parameter(Mandatory=$true)][string]$OutRoot)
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
            if((Get-FileHash $tmp -Algorithm SHA256).Hash.ToLowerInvariant() -cne $ShaSet[$Name]){
                throw 'immutable_release_conflict'
            }
        } else {
            $fileArgs=@('r2','object','put',"$Bucket/$Prefix$Name",'--file',(Join-Path $Bundle $Name),
                        '--content-type','application/octet-stream','--remote')
            & $Wrangler.Source @fileArgs
            if($LASTEXITCODE -ne 0){throw 'paired_publish_failed'}
            Wait-PairedServedDigest -Name $Name -Url $url -OutFile $tmp -Sha256 $ShaSet[$Name]
        }
        if(Test-Path $tmp){Remove-Item -LiteralPath $tmp -Force}
    }
}
