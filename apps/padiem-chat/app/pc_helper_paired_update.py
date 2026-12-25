"""#8953 3c PR2: fixed paired helper+parser transactional updater functions.

The approved updater embeds this PowerShell source as constant bytes. It does
not introduce another task, updater endpoint, command capability or URL.
"""
from __future__ import annotations

PAIRED_PS_BLOCK = r'''
$script:ParserExe=Join-Path $script:ProgramData 'Padiem\padiem-document-parser.exe'
$script:BundleManifest=Join-Path $script:ProgramData 'Padiem\pc-helper-manifest.json'
$script:ParserCandidate=Join-Path $script:Root 'candidate-parser.exe'
$script:ParserBackup=Join-Path $script:Root 'previous-parser.exe'
$script:ManifestCandidate=Join-Path $script:Root 'candidate-manifest.json'
$script:ManifestBackup=Join-Path $script:Root 'previous-manifest.json'

function Assert-PairNotLink($path) {
    $item=Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
    if($item -and (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw 'pair_link_refused'
    }
}
function Get-ParserVersion($path) {
    $found=@(& $path --version 2>$null)
    if($LASTEXITCODE -ne 0){ return @() }
    return $found
}
function Assert-PairedManifest($m) {
    $v=[string]$m.version
    $prefix="https://downloads.padiem.net/pc-helper/$v/"
    if(-not (Get-VersionParts $v) -or
       $m.download_url -cne ($prefix+'padiem-user-helper.exe') -or
       $m.parser_download_url -cne ($prefix+'padiem-document-parser.exe') -or
       $m.release_manifest_url -cne ($prefix+'pc-helper-manifest.json') -or
       $m.sha256 -cnotmatch '^[0-9a-f]{64}$' -or
       $m.parser_sha256 -cnotmatch '^[0-9a-f]{64}$' -or
       $m.release_manifest_sha256 -cnotmatch '^[0-9a-f]{64}$'){
        throw 'paired_manifest_invalid'
    }
}
function Test-ManifestCandidate($m,$path) {
    if(-not (Test-Path -LiteralPath $path -PathType Leaf) -or
       (Get-UpdateDigest $path) -cne $m.release_manifest_sha256){
        throw 'paired_manifest_hash_mismatch'
    }
    $payload=Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
    $parts=@($payload.artifacts)
    if($payload.schema -ne 1 -or $payload.version -cne $m.version -or
       $parts.Count -ne 2 -or
       $parts[0].filename -cne 'padiem-user-helper.exe' -or
       $parts[1].filename -cne 'padiem-document-parser.exe' -or
       $parts[0].sha256 -cne $m.sha256 -or
       $parts[1].sha256 -cne $m.parser_sha256 -or
       [int64]$parts[0].size_bytes -le 0 -or
       [int64]$parts[1].size_bytes -le 0){
        throw 'paired_manifest_invalid'
    }
    return $parts
}
function Test-PairedInstalled($j) {
    return ((Test-Path -LiteralPath $script:ParserExe -PathType Leaf) -and
        (Test-Path -LiteralPath $script:BundleManifest -PathType Leaf) -and
        (Get-UpdateDigest $script:Exe) -ceq $j.next.sha256 -and
        (Get-UpdateDigest $script:ParserExe) -ceq $j.next.parser_sha256 -and
        (Get-UpdateDigest $script:BundleManifest) -ceq $j.next.release_manifest_sha256)
}
function Remove-MatchingPairFile($target,$sha) {
    # Never delete a path whose current bytes are not ours.
    if(Test-Path -LiteralPath $target) {
        if((Get-UpdateDigest $target) -cne $sha){throw 'foreign_pair_file'}
        Remove-Item -LiteralPath $target -Force
    }
}
function Restore-PairedPrevious($journal) {
    foreach($p in @($script:Exe,$script:ParserExe,$script:BundleManifest,$script:Backup,$script:ParserBackup,$script:ManifestBackup)) { Assert-PairNotLink $p }
    if((Get-UpdateDigest $script:Backup) -cne $journal.old.sha256){
        throw 'rollback_helper_digest_mismatch'
    }
    if($journal.old.parser_sha256) {
        if(-not(Test-Path -LiteralPath $script:ParserBackup) -or
           (Get-UpdateDigest $script:ParserBackup) -cne $journal.old.parser_sha256){
            throw 'rollback_parser_digest_mismatch'
        }
    }
    if($journal.old.release_manifest_sha256) {
        if(-not(Test-Path -LiteralPath $script:ManifestBackup) -or
           (Get-UpdateDigest $script:ManifestBackup) -cne $journal.old.release_manifest_sha256){
            throw 'rollback_manifest_digest_mismatch'
        }
    }
    Replace-WithoutBackup $script:Backup $script:Exe
    if($journal.old.parser_sha256) {
        Replace-WithoutBackup $script:ParserBackup $script:ParserExe
    } else {
        Remove-MatchingPairFile $script:ParserExe $journal.next.parser_sha256
    }
    if($journal.old.release_manifest_sha256) {
        Replace-WithoutBackup $script:ManifestBackup $script:BundleManifest
    } else {
        Remove-MatchingPairFile $script:BundleManifest $journal.next.release_manifest_sha256
    }
    Set-Result $journal.old 'rollback'
    if(Test-Path -LiteralPath $script:Journal) {
        Remove-Item -LiteralPath $script:Journal -Force
    }
}
function Restore-InstallRecord($task,$failure) {
    # The install record is broken but the installed files may not be: a wrong record once stopped a PC's updates
    # for days while nothing was wrong with its helper. The record is written again only from what is proven here:
    # every file still passes the same lock check, the helper and the parser are exactly the ones the installed
    # release manifest names, and the logon task the installer registered names the device. Anything else, a refused
    # lock or a transaction that is still open keeps the refusal the run already had.
    $broken=@('invalid_install_record','install_record_empty','install_record_encoding','install_record_truncated','install_record_unreadable')
    if((Get-UpdateFailureCode $failure) -notin $broken -or (Test-Path -LiteralPath $script:Journal)){ throw $failure }
    try {
        $folder=Split-Path $script:Exe
        Assert-Locked $folder
        foreach($path in @($script:Exe,$script:ParserExe,$script:BundleManifest,$script:Status)) {
            Assert-PairNotLink $path
            Assert-Locked $path
        }
        $secret=Join-Path $folder 'helper.secret'
        if([string]$task.Actions[0].Arguments -cnotmatch '^--device-id "([A-Za-z0-9_.$:@+\-]{1,256})" --secret-file "([^"]+)"$'){ throw 'helper_task_unrecognized' }
        $device=$Matches[1]
        if($Matches[2] -ine $secret){ throw 'helper_task_unrecognized' }
        $payload=Get-Content -LiteralPath $script:BundleManifest -Raw -Encoding UTF8 | ConvertFrom-Json
        if(-not (Get-VersionParts $payload.version)){ throw 'paired_manifest_invalid' }
        $record=[PSCustomObject]@{status='installed';task=$script:HelperTask;device_id=$device;version=[string]$payload.version;
            sha256=(Get-UpdateDigest $script:Exe);parser_sha256=(Get-UpdateDigest $script:ParserExe);
            release_manifest_sha256=(Get-UpdateDigest $script:BundleManifest)}
        [void](Test-ManifestCandidate $record $script:BundleManifest)
        $oldAcl=Get-UpdateAcl $script:Status
        Write-AtomicJson $script:Status $record
        if(-not(Test-UpdateAcl $script:Status $oldAcl)){ throw 'status_acl_changed' }
        $restored=Read-UpdateStatus
    } catch {
        Write-UpdateLog 'record' (Get-UpdateFailureCode $_) ([string]$_.Exception.GetType().Name)
        throw $failure
    }
    Write-UpdateLog 'record' 'install_record_restored' 'none'
    return $restored
}
function Install-PairedCandidate($candidate,$target,$digest,$acl) {
    Assert-PairNotLink $target
    Assert-PairNotLink (Split-Path $target -Parent)
    if(Test-Path -LiteralPath $target) {
        Move-Atomic $candidate $target $digest
    } else {
        $destDir=Split-Path $target -Parent
        Assert-Locked $destDir
        Copy-Item -LiteralPath $candidate -Destination $target -ErrorAction Stop
        Set-UpdateAcl $target $acl
    }
    if((Get-UpdateDigest $target) -cne $digest -or
       -not(Test-UpdateAcl $target $acl)){ throw 'pair_replace_unverified' }
}
function Invoke-PairedUpdate($m,$status,$sid,$drain,$ready) {
    Assert-PairedManifest $m
    $repair=[bool]$script:Repair
    $old=$status
    if($repair){ $old=Get-DriftedRecord $status }
    $offered=$m
    if($script:Offered){ $offered=$script:Offered }
    $current=$false
    if(-not $repair -and $status.sha256 -ceq $m.sha256 -and
       $status.parser_sha256 -ceq $m.parser_sha256 -and
       $status.release_manifest_sha256 -ceq $m.release_manifest_sha256){
        $j=[PSCustomObject]@{next=$status}
        $current=Test-PairedInstalled $j
    }
    if($current) {
        $status.PSObject.Properties.Remove('update_available_version')
        Set-Result $status 'current'; return
    }
    if(-not $repair -and $status.version -and (Compare-Version $m.version $status.version) -lt 0){
        Set-Result $status 'deferred'; return
    }
    $choice=Read-UpdatePreference $sid
    if(-not $repair -and -not(Update-Permitted $choice $m.version)){
        $status | Add-Member -NotePropertyName update_available_version -NotePropertyValue $m.version -Force
        Set-Result $status 'available'
        return
    }
    if(-not $repair -and $status.update_target_sha256 -ceq $m.sha256 -and
       $status.update_result -in @('hash_mismatch','signature_mismatch','rollback')){
        # The same release is not tried again, and the run says which result still stands.
        Set-Result $status $status.update_result; return
    }
    $status.PSObject.Properties.Remove('update_available_version')
    $status | Add-Member -NotePropertyName update_target_sha256 -NotePropertyValue $m.sha256 -Force
    if($repair -and $Force){
        foreach($f in @($script:Candidate,$script:ParserCandidate,$script:ManifestCandidate,$script:Backup,$script:ParserBackup,$script:ManifestBackup)){
            if(Test-Path -LiteralPath $f){Remove-Item -LiteralPath $f -Force}
        }
    }
    foreach($f in @($script:Candidate,$script:ParserCandidate,$script:ManifestCandidate)){
        if(Test-Path -LiteralPath $f){throw 'unexpected_candidate'}
    }
    try {
        try {
            Receive-UpdateFile $m.download_url 'downloads.padiem.net' $script:Candidate 268435456  # tier-limit-keep: 4 download physical protection
            Receive-UpdateFile $m.parser_download_url 'downloads.padiem.net' $script:ParserCandidate 268435456  # tier-limit-keep: 4 download physical protection
            Receive-UpdateFile $m.release_manifest_url 'downloads.padiem.net' $script:ManifestCandidate 4096  # tier-limit-keep: 3 manifest receiver
        } catch { Set-Result $status 'download_failed'; return }
        if((Get-UpdateDigest $script:Candidate) -cne $m.sha256 -or
           (Get-UpdateDigest $script:ParserCandidate) -cne $m.parser_sha256){
            Set-Result $status 'hash_mismatch'; return
        }
        try { [void](Test-ManifestCandidate $m $script:ManifestCandidate) }
        catch { Set-Result $status 'manifest_rejected'; return }
        $version=@(Get-ParserVersion $script:ParserCandidate)
        if($version.Count -ne 1 -or $version[0] -cne $m.version){
            Set-Result $status 'manifest_rejected'; return
        }
        $oldSignature=Get-AuthenticodeSignature -LiteralPath $script:Exe
        $newSignature=Get-AuthenticodeSignature -LiteralPath $script:Candidate
        if($oldSignature.Status -ne 'NotSigned' -and
           ($oldSignature.Status -ne 'Valid' -or $newSignature.Status -ne 'Valid' -or
            $oldSignature.SignerCertificate.Thumbprint -ne $newSignature.SignerCertificate.Thumbprint)){
            Set-Result $status 'signature_mismatch'; return
        }
        # Off before the helper is asked to leave: its task would bring it back within a minute, in the middle of this.
        # Switching the task off leaves a running helper alone. A run that ends before the replacement only switches it
        # on again; whether a helper is to be started is then seen at the end of the run (Start-StoppedHelper).
        $replacing=$false
        Disable-OriginalHelper
        try {
            if(-not(Wait-HelperIdle $drain ((Get-UpdateNow).AddMinutes(10)))){  # tier-limit-keep: 4 helper drain and cleanup protection
                # #8961: a helper that will not drain holds the image, so a paired release never arrives
                # and the run says nothing. Give the same handoff the single-file path uses: end this
                # exact path's processes (task stop, stop request, grace, force, confirm) and only a
                # helper that will not end defers - saying so in the journal instead of silently.
                Write-UpdateLog 'helper' 'idle_wait_timeout' 'none' $null @{processes=@(Get-HelperProcesses).Count}
                $idle=$false
                try { $idle=Stop-HelperForReplace } catch { $idle=$false }
                if(-not $idle -and $Force){
                    # #9311: the forced stop ends the helper's children too (see Stop-HelperTree).
                    $idle=Stop-HelperTree
                }
                if(-not $idle){ Set-Result $status 'deferred'; return }
            }
            try { $fresh=Get-Manifest $status.device_id }
            catch { Set-Result $status 'deferred'; return }
            if($fresh.sha256 -cne $offered.sha256 -or
               $fresh.parser_sha256 -cne $offered.parser_sha256 -or
               $fresh.release_manifest_sha256 -cne $offered.release_manifest_sha256){
                Set-Result $status 'deferred'; return
            }
            # The owner may have turned automatic updates off while this run waited for the helper.
            $choice=Read-UpdatePreference $sid
            $status | Add-Member -NotePropertyName auto_update -NotePropertyValue $choice.auto -Force
            if(-not $repair -and -not(Update-Permitted $choice $m.version)){
                $status | Add-Member -NotePropertyName update_available_version -NotePropertyValue $m.version -Force
                Set-Result $status 'available'; return
            }
            $replacing=$true
            if(@(Get-HelperProcesses).Count -ne 0){Set-Result $status 'deferred';return}
            $next=$status | ConvertTo-Json -Depth 8 | ConvertFrom-Json
            $next.sha256=$m.sha256
            $next | Add-Member -NotePropertyName version -NotePropertyValue $m.version -Force
            $next | Add-Member -NotePropertyName parser_sha256 -NotePropertyValue $m.parser_sha256 -Force
            $next | Add-Member -NotePropertyName release_manifest_sha256 -NotePropertyValue $m.release_manifest_sha256 -Force
            if($repair -and $script:Repair.drifted){
                $next | Add-Member -NotePropertyName drift_old_sha256 -NotePropertyValue $script:Repair.from -Force
                $next | Add-Member -NotePropertyName drift_new_sha256 -NotePropertyValue $script:Repair.to -Force
            }
            if($repair){ Clear-StagingLeftover ($script:Status + '.new'); Clear-StagingLeftover ($script:Journal + '.new') }
            $acl=Get-UpdateAcl $script:Exe
            $journal=[PSCustomObject]@{paired=$true;old=$old;next=$next;acl=$acl;repair=$script:Repair}
            if(Test-Path $script:Backup){throw 'unexpected_backup'}
            Copy-Item $script:Exe $script:Backup -ErrorAction Stop
            Set-UpdateAcl $script:Backup $acl
            if((Get-UpdateDigest $script:Backup) -cne $old.sha256){throw 'backup_copy_mismatch'}
            foreach($record in @(
                @{path=$script:ParserExe;backup=$script:ParserBackup;sha=$old.parser_sha256},
                @{path=$script:BundleManifest;backup=$script:ManifestBackup;sha=$old.release_manifest_sha256})){
                if(Test-Path -LiteralPath $record.path){
                    if(-not $record.sha -or (Get-UpdateDigest $record.path) -cne $record.sha){
                        throw 'untrusted_existing_pair'
                    }
                    Copy-Item -LiteralPath $record.path -Destination $record.backup -ErrorAction Stop
                    Set-UpdateAcl $record.backup $acl
                } elseif($record.sha){throw 'installed_pair_missing'}
            }
            if($repair -and $script:Repair.drifted){ Save-DriftedExe }
            if($repair -and $script:Repair.drifted -and -not $Force){ Add-DriftRepairRecord }
            Write-AtomicJson $script:Journal $journal
            try {
                Install-PairedCandidate $script:Candidate $script:Exe $m.sha256 $acl
                Install-PairedCandidate $script:ParserCandidate $script:ParserExe $m.parser_sha256 $acl
                Install-PairedCandidate $script:ManifestCandidate $script:BundleManifest $m.release_manifest_sha256 $acl
                if(-not(Test-PairedInstalled $journal)){throw 'paired_install_unverified'}
                Set-Result $next 'pending'
                [void]$drain.Reset()
                Enable-OriginalHelper
                if((Get-CimInstance Win32_ComputerSystem).UserName){
                    Start-OriginalHelper
                    Complete-PendingUpdate $journal $drain $ready
                }
            } catch {
                # One invalid member never leaves a successful mixed release.
                if(Test-Path $script:Journal){Restore-PairedPrevious $journal}
                Set-Result $status 'rollback'
            }
        } finally {
            [void]$drain.Reset()
            Enable-OriginalHelper
            if($replacing -and (Get-HelperTask).State -ne 'Running' -and
               (Get-CimInstance Win32_ComputerSystem).UserName){Start-OriginalHelper}
        }
    } finally {
        foreach($p in @($script:Candidate,$script:ParserCandidate,$script:ManifestCandidate)){
            if(Test-Path $p){Remove-Item -LiteralPath $p -Force}
        }
    }
}
'''
