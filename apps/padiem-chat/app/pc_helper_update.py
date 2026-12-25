"""Fixed SYSTEM helper updater script and offline Mesh registration command."""
from __future__ import annotations

import base64
import hashlib
import re
import sys

_UPDATE_SCRIPT = r'''param([switch]$Register, [switch]$Unregister, [switch]$LibraryOnly, [switch]$Force, [string]$SourceText)
$ErrorActionPreference = 'Stop'
$script:UpdateTask = 'PadiemUserHelperUpdater'
$script:HelperTask = 'PadiemUserSessionHelper'
$script:TaskFolder = '\Padiem\'
$script:AgentService = 'Mesh Agent'
$script:Manifest = 'https://chat.padiem.net/api/pc/helper-version'
$script:ProgramData = [Environment]::GetFolderPath('CommonApplicationData')
$script:Root = Join-Path $script:ProgramData 'PadiemHelperUpdater'
$script:Exe = Join-Path $script:ProgramData 'Padiem\padiem-user-helper.exe'
$script:Status = Join-Path $script:ProgramData 'Padiem\helper-status.json'
$script:ScriptFile = Join-Path $script:Root 'update.ps1'
$script:Journal = Join-Path $script:Root 'pending.json'
$script:Backup = Join-Path $script:Root 'previous.exe'
$script:Candidate = Join-Path $script:Root 'candidate.exe'
$script:Trusted = @('S-1-5-18','S-1-5-32-544')
$script:DrainName = 'Global\PadiemHelperUpdateDrain'
$script:ReadyName = 'Global\PadiemHelperUpdateReady'
$script:LogPath = Join-Path $script:Root 'updater.log'
$script:LogMaxBytes = 262144  # tier-limit-keep: 4 물리 보호 (로그 디스크 사용 상한, 넘으면 한 번 옮긴다)
$script:DriftLog = Join-Path $script:Root 'drift-repairs.json'
$script:DriftBackup = Join-Path $script:Root 'drifted.exe'
$script:DriftWindowHours = 24  # tier-limit-keep: 4 어긋남 복구 반복 감시 창(시간)
$script:DriftLimit = 3  # tier-limit-keep: 4 같은 창 안에서 복구를 허용하는 최대 횟수
$script:ForceActive = $false
$script:Repair = $null
$script:LogFailed = $false
$script:Step = 'run'
$script:TargetSha = $null
$script:ResultWord = $null
$script:HelperStarted = $false
$script:Offered = $null
$script:RootSddl = 'O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)'  # tier-limit-keep: 4 읽기·실행·동기화 비트(Users 읽기 전용)
$script:FileSddl = 'O:BAG:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;0x1200a9;;;BU)'  # tier-limit-keep: 4 같은 읽기 전용 비트(파일)

function Get-UpdateNow { [DateTime]::UtcNow }
function Wait-UpdateTick { Start-Sleep -Seconds 2 }
function Get-UpdateDigest($path) { (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant() }
function Get-OwnerSid($acl) { $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value }
function Get-UpdateAcl($path) {
    $acl = Get-Acl -LiteralPath $path
    $acl.GetSecurityDescriptorSddlForm([Security.AccessControl.AccessControlSections]'Owner,Group,Access')
}
function Get-AclFacts($acl) {
    $sid = [Security.Principal.SecurityIdentifier]
    $rules = @($acl.GetAccessRules($true,$true,$sid) | ForEach-Object {
        "$($_.IdentityReference.Value)|$($_.AccessControlType)|$([int64]$_.FileSystemRights)|$($_.InheritanceFlags)|$($_.PropagationFlags)|$($_.IsInherited)"
    } | Sort-Object)
    return (@((Get-OwnerSid $acl),$acl.GetGroup($sid).Value,[string]$acl.AreAccessRulesProtected) + $rules) -join ';'
}
function Test-UpdateAcl($path,$sddl) {
    $expected = New-Object Security.AccessControl.FileSecurity
    $expected.SetSecurityDescriptorSddlForm($sddl,[Security.AccessControl.AccessControlSections]'Owner,Group,Access')
    return ((Get-AclFacts (Get-Acl -LiteralPath $path)) -eq (Get-AclFacts $expected))
}
function Assert-Locked($path, [switch]$Private) {
    $item = Get-Item -LiteralPath $path -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'reparse_point' }
    $acl = Get-Acl -LiteralPath $path
    if (-not $acl.AreAccessRulesProtected -or $script:Trusted -notcontains (Get-OwnerSid $acl)) { throw 'unsafe_owner_or_inheritance' }
    foreach ($rule in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -ne 'Allow') { continue }
        if ($script:Trusted -contains $rule.IdentityReference.Value) { continue }
        # Only read/execute/synchronize can be granted to an interactive user. #9299: this holds for the private
        # updater folder too, so an ordinary administrator-less window can list and read it; write bits are never allowed.
        if ([int64]$rule.FileSystemRights -band (-bnot 0x1200a9)) { throw 'unsafe_write_access' }
    }
}
function New-PrivateRoot {
    if (-not (Test-Path -LiteralPath $script:Root)) {
        $security = New-Object Security.AccessControl.DirectorySecurity
        $security.SetSecurityDescriptorSddlForm($script:RootSddl)
        [void][IO.Directory]::CreateDirectory($script:Root,$security)
    } else {
        # An existing folder gets the same read-only access for Users, so what the updater leaves there can be read.
        Set-UpdateAcl $script:Root $script:RootSddl
        if (-not (Test-RootInherits)) { throw 'root_acl_unverified' }
        Repair-RootChildren
    }
    Assert-Locked $script:Root -Private
}
function Test-RootInherits {
    # SYSTEM and Administrators must hold full control on the folder AND pass it down to what is created or already inside.
    $acl = Get-Acl -LiteralPath $script:Root
    foreach ($sid in $script:Trusted) {
        $found = $false
        foreach ($rule in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
            if ($rule.IdentityReference.Value -eq $sid -and $rule.AccessControlType -eq 'Allow' -and
                ([int64]$rule.FileSystemRights -band 0x1f01ff) -eq 0x1f01ff -and
                ([int]$rule.InheritanceFlags -band 3) -eq 3) { $found = $true }
        }
        if (-not $found) { return $false }
    }
    return $true
}
function Repair-RootChildren {
    # A file that does not inherit from the folder and does not give SYSTEM and Administrators full control (an empty
    # list left by an earlier registration) gets the private file descriptor. Files that inherit are fixed by the folder.
    foreach ($item in @(Get-ChildItem -LiteralPath $script:Root -Force -File)) {
        try {
            $acl = Get-Acl -LiteralPath $item.FullName
            if (-not $acl.AreAccessRulesProtected) { continue }
            $full = @($acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]) | Where-Object {
                $_.AccessControlType -eq 'Allow' -and ([int64]$_.FileSystemRights -band 0x1f01ff) -eq 0x1f01ff -and $script:Trusted -contains $_.IdentityReference.Value })
            if ($full.Count -lt 2) { Set-UpdateAcl $item.FullName $script:FileSddl }
        } catch { Write-UpdateLog 'acl' 'child_acl_repair_failed' ([string]$_.Exception.GetType().Name) }
    }
}
function Set-UpdateAcl($path,$sddl) {
    # A folder takes a DirectorySecurity: a FileSecurity drops the inherit flags of its entries, and every file below
    # the folder then inherits an empty list (#9309: SYSTEM could no longer open the updater's own files).
    $security = if (Test-Path -LiteralPath $path -PathType Container) { New-Object Security.AccessControl.DirectorySecurity } else { New-Object Security.AccessControl.FileSecurity }
    $security.SetSecurityDescriptorSddlForm($sddl,[Security.AccessControl.AccessControlSections]'Owner,Group,Access')
    Set-Acl -LiteralPath $path -AclObject $security
}
function Move-Atomic($source,$target,$expectedHash) {
    # #8359 후속3: [IO.File]::Replace는 대상 옆에 백업 파일을 만들어야 하고
    # 대상·백업 경로가 잠기거나 읽기 전용이면 MethodInvocationException으로
    # 실패한다. 대상과 같은 폴더에 임시 파일을 쓰고 ACL을 물려받고 해시를
    # 확인한 뒤 같은 볼륨에서 Move-Item으로 덮어쓴다. 임시 파일은 finally에서
    # 정리하고, 검증 전에는 원본을 건드리지 않는다. Test-UpdateAcl은 그대로
    # 교체 뒤에 실행한다.
    $acl = Get-UpdateAcl $target
    $staged = "$target.stage"
    # A run that was cut off here leaves its copy behind. It is cleared by the same rule as any other staging file: only
    # one that nobody but SYSTEM and Administrators can have written. Refusing it would stop every later run.
    Clear-StagingLeftover $staged
    try {
        Copy-Item -LiteralPath $source -Destination $staged -Force
        Set-UpdateAcl $staged $acl
        $digest = Get-UpdateDigest $staged
        if ($digest -ne $expectedHash -or $digest -ne (Get-UpdateDigest $source)) {
            throw 'staged_digest_mismatch'
        }
        # #8359 배포 후 관찰: 대상이 실행 중이거나 다른 프로세스에 잠기면
        # Move-Item이 IOException으로 실패한다(update.new가 남고 update.ps1은
        # 옛 날짜). 이름 변경이 거절되면 같은 볼륨에서 내용만 덮어쓴 뒤 아래에서
        # 해시와 ACL을 다시 확인한다.
        # #8772: a reader that holds the file for a moment refuses the rename and the copy alike. Retry the
        # replacement with growing waits. #9293: the Mesh bridge may hold update.ps1 open for up to 15 s while it
        # reads it back, so the waits add up to 19.5 s (0.5, 1, 2, then 4 s each); a refusal that lasts longer still fails.
        $waits = @(500,1000,2000,4000,4000,4000,4000)  # tier-limit-keep: 4 교체 재시도 대기(ms), 합계 19.5초
        for ($attempt = 1; $attempt -le ($waits.Count + 1); $attempt++) {
            try {
                try {
                    Move-Item -LiteralPath $staged -Destination $target -Force
                } catch {
                    Copy-Item -LiteralPath $staged -Destination $target -Force
                }
                break
            } catch {
                if ($attempt -gt $waits.Count) { Write-UpdateLog 'replace' 'failed' $_.Exception.GetType().Name $_.Exception.HResult; throw }
                Start-Sleep -Milliseconds $waits[$attempt - 1]
            }
        }
        if ((Get-UpdateDigest $target) -ne $expectedHash) { throw 'replacement_digest_mismatch' }
        if (-not (Test-UpdateAcl $target $acl)) { throw 'replacement_acl_changed' }
    } finally {
        if (Test-Path -LiteralPath $staged) { Remove-Item -LiteralPath $staged -Force }
    }
}
function Replace-WithoutBackup($source,$target) {
    Move-Atomic $source $target (Get-UpdateDigest $source)
    # .NET Replace는 원본을 소비한다. Move-Item은 복사본만 옮기므로 남은
    # 스테이징 원본을 여기서 지워야 다음 쓰기가 같은 이름으로 막히지 않는다.
    if (Test-Path -LiteralPath $source) { Remove-Item -LiteralPath $source -Force }
}
function Test-LockedLeftover($path) {
    # #8772: a leftover staging file is removed only when (1) its folder passes Assert-Locked, (2) its owner is
    # SYSTEM or Administrators, and (3) no ordinary user has a write, modify or full-control Allow on it.
    # The file itself does not have to be protected.
    try {
        Assert-Locked (Split-Path -Parent $path)
        $acl = Get-Acl -LiteralPath $path
        if ($script:Trusted -notcontains (Get-OwnerSid $acl)) { return $false }
        foreach ($rule in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
            if ($rule.AccessControlType -ne 'Allow') { continue }
            if ($script:Trusted -contains $rule.IdentityReference.Value) { continue }
            # write data, append, write EA, write attributes, delete, WRITE_DAC, WRITE_OWNER, GENERIC_ALL, GENERIC_WRITE
            if ([int64]$rule.FileSystemRights -band 0x500D0116) { return $false }
        }
        return $true
    } catch { return $false }
}
function Get-PrincipalKind {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    if ($identity.User.Value -eq 'S-1-5-18') { return 'system' }
    if ((New-Object Security.Principal.WindowsPrincipal($identity)).IsInRole([Security.Principal.SecurityIdentifier]'S-1-5-32-544')) { return 'administrator' }
    return 'user'
}
function Test-ForceLeftover($path) {
    if (-not $script:ForceActive) { return $false }
    try { Assert-Locked (Split-Path -Parent $path); return $true } catch { return $false }
}
function Clear-StagingLeftover($tmp) {
    if (Test-Path -LiteralPath $tmp) {
        if (-not (Test-LockedLeftover $tmp) -and -not (Test-ForceLeftover $tmp)) { throw 'unexpected_staging_file' }
        Remove-Item -LiteralPath $tmp -Force
    }
}
function Write-AtomicJson($path,$value) {
    try {
        $tmp = "$path.new"
        # #8772: a failed earlier write leaves its staging file and blocks every later write. Clear it only when Test-LockedLeftover allows.
        Clear-StagingLeftover $tmp
        $payload = ($value | ConvertTo-Json -Compress -Depth 8)
        [IO.File]::WriteAllText($tmp,$payload,[Text.UTF8Encoding]::new($false))
        if (Test-Path -LiteralPath $path) {
            Replace-WithoutBackup $tmp $path
        } else { [IO.File]::Move($tmp,$path) }
    } catch {
        # #9280: a failed state write leaves one fixed line: the exception type and its HResult, nothing else.
        Write-UpdateLog 'state' 'failed' $_.Exception.GetType().Name $_.Exception.HResult
        throw
    }
}
function Get-LogToken($value,$fallback) {
    $text = [string]$value
    if ($text -cmatch '^[a-z_]{1,60}$') { return $text }
    return $fallback
}
function Get-LogName($value,$fallback) {
    $text = [string]$value
    if ($text -cmatch '^[A-Za-z_]{1,60}$') { return $text }
    return $fallback
}
function Test-LogTarget($path) {
    # A log name that is a link, or whose data is shared with another name, is never written to.
    if (-not (Test-Path -LiteralPath $path)) { return $true }
    $item = Get-Item -LiteralPath $path -Force
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return $false }
    $names = @(& fsutil hardlink list $path 2>$null | Where-Object { $_.Trim() })
    return (($LASTEXITCODE -eq 0) -and ($names.Count -le 1))
}
function Invoke-LogRotate {
    # The previous name gets a fresh copy and the log is emptied in place. Nothing is renamed,
    # so a link sitting at either name is never moved or followed.
    $previous = $script:LogPath + '.1'
    if (-not (Test-LogTarget $previous)) { return $false }
    [IO.File]::WriteAllBytes($previous, [IO.File]::ReadAllBytes($script:LogPath))
    [IO.File]::WriteAllBytes($script:LogPath, [byte[]]@())
    return $true
}
function Write-UpdateLog($step,$code,$exception,$hresult,$facts) {
    # Best effort: a log that cannot be written must never change what the updater does.
    # Invoke-UpdateRun checks the locked root before the first call, so the log only lives there.
    try {
        $stamp = (Get-UpdateNow).ToString('yyyy-MM-ddTHH:mm:ss') + 'Z'
        $line = $stamp + ' step=' + (Get-LogToken $step 'unexpected') + ' result=' + (Get-LogToken $code 'unexpected') + ' exception=' + (Get-LogName $exception 'none')
        # #9280: an optional HResult, written as 8 hex digits; callers pass only the exception type name and this code.
        if ($hresult -is [int]) { $line += ' hresult=0x{0:X8}' -f $hresult }
        # Optional fixed facts: lowercase keys and values made of [0-9a-z_] only (hashes, true/false, principal kind).
        if ($facts -is [hashtable]) {
            foreach ($key in @($facts.Keys | Sort-Object)) {
                $value = [string]$facts[$key]
                if ($key -cmatch '^[a-z_]{1,20}$' -and $value -cmatch '^[0-9a-z_]{1,64}$') { $line += ' ' + $key + '=' + $value }
            }
        }
        if (-not (Test-LogTarget $script:LogPath)) { $script:LogFailed = $true; return }
        if ((Test-Path -LiteralPath $script:LogPath) -and (Get-Item -LiteralPath $script:LogPath).Length -gt $script:LogMaxBytes) {
            if (-not (Invoke-LogRotate)) { $script:LogFailed = $true; return }
        }
        Add-Content -LiteralPath $script:LogPath -Value $line
    } catch { $script:LogFailed = $true }
}
function Read-UpdateRecord($path, $name) {
    # #9496: the install record and the pending journal are UTF-8 without a mark. Windows PowerShell 5.1 reads a file
    # without a mark in the ANSI code page (cp949 on a Korean PC), which breaks Korean text in it (an account or share name)
    # into a string that is no longer JSON, so the read names UTF-8. A record that cannot be read is told by one fixed word
    # that says why: empty, not UTF-8 text, cut off, or not JSON.
    $text = Get-Content -LiteralPath $path -Raw -Encoding UTF8
    if ([string]::IsNullOrWhiteSpace($text)) { throw ($name + '_empty') }
    if ($text.Contains([string][char]0xFFFD) -or $text.Contains([string][char]0)) { throw ($name + '_encoding') }
    try { return ($text | ConvertFrom-Json) } catch { }
    if ($text.TrimEnd().EndsWith('}')) { throw ($name + '_unreadable') }
    throw ($name + '_truncated')
}
function Set-RunNote($code) {
    # A run that could not leave its log still leaves one fixed word in the install record, so the cause is not silent.
    try {
        if (-not (Test-Path -LiteralPath $script:Status)) { return }
        $word = if ([string]$code -cmatch '^[a-z_]{1,60}$') { [string]$code } else { 'unexpected' }
        $record = Read-UpdateRecord $script:Status 'install_record'
        $record | Add-Member -NotePropertyName update_run_note -NotePropertyValue $word -Force
        Write-AtomicJson $script:Status $record
    } catch { }
}
function Set-RunFailure($step,$code) {
    # #8961: a failed run left only exit code 1 and a log line, so the server's rollout count stayed at zero. Record the
    # stage and one fixed error word in the install record, together with the release the run was installing, and give
    # it the result word the server maps to a failed rollout outcome.
    # A path that settled on a more specific result word of its own (drift_repair_limited and the like) keeps that
    # word: the server already knows that outcome, and overwriting it with run_failed would lose the narrower cause.
    if ($script:ResultWord) { return }
    if (-not (Test-Path -LiteralPath $script:Status)) { return }
    $stage = if ([string]$step -cmatch '^[a-z_]{1,24}$') { [string]$step } else { 'run' }
    $word = if ([string]$code -cmatch '^[a-z_]{1,60}$') { [string]$code } else { 'unexpected' }
    $record = Read-UpdateRecord $script:Status 'install_record'
    $record | Add-Member -NotePropertyName update_result -NotePropertyValue 'run_failed' -Force
    $record | Add-Member -NotePropertyName update_failed_step -NotePropertyValue $stage -Force
    $record | Add-Member -NotePropertyName update_failed_error -NotePropertyValue $word -Force
    if ([string]$script:TargetSha -cmatch '^[0-9a-f]{64}$') { $record | Add-Member -NotePropertyName update_target_sha256 -NotePropertyValue $script:TargetSha -Force }
    Write-AtomicJson $script:Status $record
}
function Get-UpdateFailureCode($failure) {
    # Only the fixed refusal words in the thrown message are kept; any other message may carry a path or a value.
    $message = [string]$failure.Exception.Message
    if ($message -cmatch '^[a-z_]{1,60}$') { return $message }
    return 'unexpected'
}
function Get-SelfPath { $PSCommandPath }
function Update-SelfScript {
    # #9309: when the server names a pinned updater script, replace this installed copy by it. The file is checked
    # against the pinned SHA-256 before anything is replaced; any refusal leaves this script as it is and the run goes on.
    $m = Get-Manifest $null
    if (-not $m.PSObject.Properties['updater_sha256'] -and -not $m.PSObject.Properties['updater_url']) { return }
    $sha = [string]$m.updater_sha256
    $url = [string]$m.updater_url
    if ($sha -cnotmatch '^[0-9a-f]{64}$' -or $url -cne ('https://downloads.padiem.net/pc-helper-updater/' + $sha + '/update.ps1')) { throw 'invalid_updater_pin' }
    $self = Get-SelfPath
    # Only the installed copy replaces itself; a copy run from anywhere else (a person's -Force run) never does.
    if (-not $self -or [IO.Path]::GetFullPath($self) -ine [IO.Path]::GetFullPath($script:ScriptFile)) { return }
    Assert-Locked $script:ScriptFile
    $current = Get-UpdateDigest $script:ScriptFile
    if ($current -eq $sha) { return }
    $new = Join-Path $script:Root 'update.refresh'
    if (Test-Path -LiteralPath $new) { Remove-Item -LiteralPath $new -Force }
    try {
        Receive-UpdateFile $url 'downloads.padiem.net' $new 524288  # tier-limit-keep: 4 업데이터 스크립트 내려받기 크기 상한
        if ((Get-UpdateDigest $new) -ne $sha) { throw 'updater_sha_mismatch' }
        Replace-WithoutBackup $new $script:ScriptFile
        Write-UpdateLog 'self' 'updater_refreshed' 'none' $null @{old=$current;new=$sha}
    } finally { if (Test-Path -LiteralPath $new) { Remove-Item -LiteralPath $new -Force } }
}
function Invoke-UpdateRun {
    # -Force is a local administrator key: only SYSTEM or Administrators may use it, and it is refused before anything is read or written.
    $kind = 'system'
    if ($Force) {
        $kind = Get-PrincipalKind
        if ($kind -eq 'user') { throw 'force_not_permitted' }
        $script:ForceActive = $true
    }
    # The lock check comes first. The log lives in this root, so nothing is written to an unlocked root; a refusal is
    # still recorded as one fixed word in the install record, because the log cannot say it.
    try { Assert-Locked $script:Root -Private } catch { Set-RunNote (Get-UpdateFailureCode $_); throw }
    try {
        $script:ResultWord = $null
        Write-UpdateLog 'run' 'started' 'none'
        if ($Force) { Write-UpdateLog 'force' 'forced_run' 'none' $null @{forced='true';principal=$kind} }
        try { Update-SelfScript } catch { Write-UpdateLog 'self' (Get-UpdateFailureCode $_) ([string]$_.Exception.GetType().Name) }
        try {
            Invoke-HelperUpdate
            Start-StoppedHelper
            Write-UpdateLog 'run' 'finished' 'none'
        } catch {
            Write-UpdateLog 'run' (Get-UpdateFailureCode $_) ([string]$_.Exception.GetType().Name)
            try { Set-RunFailure $script:Step (Get-UpdateFailureCode $_) } catch { }
            throw
        }
    } finally {
        # A run whose log could not be written says so in the install record (and, when the run itself went well, by exit code 3).
        if ($script:LogFailed) { Set-RunNote 'log_unwritable' }
    }
}
function Read-UpdateStatus([switch]$Recover) {
    Assert-Locked (Split-Path $script:Exe)
    Assert-Locked $script:Exe
    Assert-Locked $script:Status
    $s = Read-UpdateRecord $script:Status 'install_record'
    if ($s.status -ne 'installed' -or $s.sha256 -notmatch '^[a-fA-F0-9]{64}$' -or
        $s.device_id -notmatch '^[A-Za-z0-9_.$:@+\-]{1,256}$') { throw 'invalid_install_record' }
    if (-not $Recover -and (Get-UpdateDigest $script:Exe) -ne $s.sha256) { throw 'installed_digest_mismatch' }
    return $s
}
function Set-Result($status,$result) {
    Write-UpdateLog 'result' $result 'none'
    $script:ResultWord = $result
    $status | Add-Member -NotePropertyName update_result -NotePropertyValue $result -Force
    $status.PSObject.Properties.Remove('update_run_note')
    # #8961: the stage of an earlier failed run is not kept once a run reaches a result of its own.
    foreach ($name in @('update_failed_step','update_failed_error')) { $status.PSObject.Properties.Remove($name) }
    if ($result -notin @('pending','drift_repaired')) {
        foreach ($name in @('drift_old_sha256','drift_new_sha256')) { $status.PSObject.Properties.Remove($name) }
    }
    # A running updater supersedes an earlier registration failure.
    $status.PSObject.Properties.Remove('update_registration_error')
    if ($status.PSObject.Properties['reason']) {
        $reason = ([string]$status.reason) -replace '(^|;)update_registration_failed:[a-z_]+$', ''
        if ($reason) { $status.reason = $reason }
        else { $status.PSObject.Properties.Remove('reason') }
    }
    $oldAcl = Get-UpdateAcl $script:Status
    Write-AtomicJson $script:Status $status
    if (-not (Test-UpdateAcl $script:Status $oldAcl)) { throw 'status_acl_changed' }
}
function Test-AllowedUri($uri,$hostName) {
    $u = $null
    if (-not [Uri]::TryCreate([string]$uri,[UriKind]::Absolute,[ref]$u)) { return $false }
    return ($u.Scheme -eq 'https' -and $u.IdnHost -eq $hostName -and $u.Port -eq 443 -and
        -not $u.UserInfo -and -not $u.Fragment -and -not $u.Query)
}
function New-UpdateRequest($url) { [Net.HttpWebRequest]::Create([Uri]$url) }
function Get-CheckedResponse($url,$hostName,$deviceId) {
    if (-not (Test-AllowedUri $url $hostName)) { throw 'invalid_update_url' }
    $request = New-UpdateRequest $url
    # The device identifier goes only to the fixed manifest origin, never to
    # the artifact download host or to a redirected request.
    if ($url -ceq $script:Manifest -and $deviceId -match '^[A-Za-z0-9_.$:@+\-]{1,256}$') {
        $request.Headers['X-Padiem-Device-Id'] = $deviceId
    }
    $request.AllowAutoRedirect = $false
    $request.Timeout = 30000
    $request.ReadWriteTimeout = 30000
    $response = $request.GetResponse()
    if ([int]$response.StatusCode -ne 200 -or -not (Test-AllowedUri $response.ResponseUri.AbsoluteUri $hostName)) {
        $response.Dispose()
        throw 'update_redirect_or_response'
    }
    return $response
}
function Receive-UpdateFile($url,$hostName,$path,$maxBytes,$deviceId) {
    $response = Get-CheckedResponse $url $hostName $deviceId
    try {
        $stream = $response.GetResponseStream()
        $file = [IO.File]::Open($path,'CreateNew','Write','None')
        try {
            $buffer = New-Object byte[] 65536
            $total = 0L
            $deadline = (Get-UpdateNow).AddMinutes(5)
            while (($n = $stream.Read($buffer,0,$buffer.Length)) -gt 0) {
                $total += $n
                if ((Get-UpdateNow) -gt $deadline) { throw 'update_download_timeout' }
                if ($total -gt $maxBytes) { throw 'update_too_large' }
                $file.Write($buffer,0,$n)
            }
        } finally { $file.Dispose(); $stream.Dispose() }
    } finally { $response.Dispose() }
}
function Get-Manifest($deviceId) {
    $path = Join-Path $script:Root 'manifest.json'
    try {
        Receive-UpdateFile $script:Manifest 'chat.padiem.net' $path 16384 $deviceId
        $m = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($m.sha256 -notmatch '^[0-9a-f]{64}$' -or -not (Test-AllowedUri $m.download_url 'downloads.padiem.net') -or
            -not (Get-VersionParts $m.version) -or -not (Get-VersionParts $m.min_supported_version)) { throw 'invalid_manifest' }
        if ((Compare-Version $m.version $m.min_supported_version) -lt 0) { throw 'inconsistent_minimum' }
        if (([Uri]$m.download_url).AbsolutePath -ne "/pc-helper/$($m.version)/padiem-user-helper.exe") { throw 'invalid_manifest_path' }
        $paired=@('parser_sha256','parser_download_url','release_manifest_sha256','release_manifest_url')
        $present=@($paired | Where-Object { $m.PSObject.Properties[$_] })
        if($present.Count -ne 0 -and $present.Count -ne 4){throw 'partial_paired_manifest'}
        if($present.Count -eq 4){Assert-PairedManifest $m}
        return $m
    } finally { if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force } }
}
function Get-VersionParts($value) {
    if ([string]$value -notmatch '^([0-9]{1,5})\.([0-9]{1,5})\.([0-9]{1,5})(?:-rc([0-9]{1,5}))?$') { return $null }
    $rank = if ($Matches[4]) { [int]$Matches[4] } else { 100000 }
    return @([int]$Matches[1],[int]$Matches[2],[int]$Matches[3],$rank)
}
function Compare-Version($left,$right) {
    $a = Get-VersionParts $left; $b = Get-VersionParts $right
    if (-not $a -or -not $b) { throw 'unknown_version' }
    for ($i=0;$i -lt 4;$i++) {
        if ($a[$i] -lt $b[$i]) { return -1 }
        if ($a[$i] -gt $b[$i]) { return 1 }
    }
    return 0
}
function Get-HelperTask {
    $task = Get-ScheduledTask -TaskName $script:HelperTask -TaskPath $script:TaskFolder
    if (@($task.Actions).Count -ne 1 -or $task.Actions[0].Execute -ne $script:Exe -or
        [string]$task.Principal.RunLevel -ne 'Limited' -or [string]$task.Principal.LogonType -ne 'Interactive') { throw 'unexpected_helper_task' }
    return $task
}
function Add-HelperComeBack {
    # A helper task made by an earlier installer starts the helper only at logon, and some stop it after three days.
    # Give it the trigger that asks every minute and the two settings that make that safe: a second helper is never
    # started beside a running one, and a running one is never stopped for its age. Nothing else of the task changes.
    # An earlier removal program leaves the helper's task behind. On a PC the product was removed from, the task
    # is not given the trigger: it would bring the helper back every minute for someone who removed the product.
    if (-not (Get-Service -Name $script:AgentService -ErrorAction SilentlyContinue)) { return $false }
    $task = Get-HelperTask
    $again = @($task.Triggers | Where-Object { $_.Repetition -and $_.Repetition.Interval -eq 'PT1M' })
    if ($again.Count -ne 0 -and [string]$task.Settings.MultipleInstances -eq 'IgnoreNew' -and
        [string]$task.Settings.ExecutionTimeLimit -eq 'PT0S') { return $false }
    $settings = $task.Settings
    $settings.MultipleInstances = 'IgnoreNew'
    $settings.ExecutionTimeLimit = 'PT0S'
    $triggers = @($task.Triggers)
    if ($again.Count -eq 0) {
        $triggers += New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval ([TimeSpan]::FromMinutes(1))
    }
    Set-ScheduledTask -TaskName $script:HelperTask -TaskPath $script:TaskFolder -Trigger $triggers -Settings $settings | Out-Null
    return $true
}
function Get-HelperProcesses {
    $all = @(Get-CimInstance Win32_Process -Filter "Name='padiem-user-helper.exe'")
    foreach ($p in $all) {
        if (-not $p.ExecutablePath) { throw 'process_path_unknown' }
        if ($p.ExecutablePath -eq $script:Exe) { $p }
    }
}
function Stop-HelperTree {
    # #9311: Stop-ScheduledTask ends only the process the task started. The helper is a single-file EXE, so that process is
    # its bootloader, and the program runs as a child with the same path that keeps the pipe open. Stop every helper process
    # of this program (the bootloader and its children) and report whether none is left.
    Stop-ScheduledTask -TaskName $script:HelperTask -TaskPath $script:TaskFolder
    foreach ($p in @(Get-HelperProcesses)) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
    $deadline = (Get-UpdateNow).AddSeconds(30)  # tier-limit-keep: 4 프로세스 종료 확인 상한(물리 보호)
    do {
        if (@(Get-HelperProcesses).Count -eq 0) { return $true }
        if ((Get-UpdateNow) -ge $deadline) { return $false }
        Wait-UpdateTick
    } while ($true)
}
function Stop-HelperForReplace {
    # #8961: a running image keeps the executable open, so a replacement either fails or is deferred forever. End every
    # process of this exact path before the name changes: end the task, ask each process to stop, wait a grace period,
    # then force what is left. True only when none is left.
    if (@(Get-HelperProcesses).Count -eq 0) { return $true }
    Stop-ScheduledTask -TaskName $script:HelperTask -TaskPath $script:TaskFolder -ErrorAction SilentlyContinue
    foreach ($p in @(Get-HelperProcesses)) { Stop-Process -Id $p.ProcessId -ErrorAction SilentlyContinue }
    $grace = (Get-UpdateNow).AddSeconds(20)  # tier-limit-keep: 4 정상 종료 대기 상한(물리 보호)
    do {
        if (@(Get-HelperProcesses).Count -eq 0) { Write-UpdateLog 'helper' 'stopped' 'none'; return $true }
        if ((Get-UpdateNow) -ge $grace) { break }
        Wait-UpdateTick
    } while ($true)
    foreach ($p in @(Get-HelperProcesses)) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
    $deadline = (Get-UpdateNow).AddSeconds(30)  # tier-limit-keep: 4 강제 종료 확인 상한(물리 보호)
    do {
        if (@(Get-HelperProcesses).Count -eq 0) { Write-UpdateLog 'helper' 'killed' 'none'; return $true }
        if ((Get-UpdateNow) -ge $deadline) { Write-UpdateLog 'helper' 'still_running' 'none'; return $false }
        Wait-UpdateTick
    } while ($true)
}
function Swap-InByRename($newPath,$target,$expectedHash,$acl) {
    # #8961: two names change, no copy over a live image: current -> .old, new -> current. A refusal at the second
    # rename, or a bad result after it, puts .old back before the run reports the failure, so the PC never keeps a
    # half-replaced helper.
    if (Test-Path -LiteralPath $script:Backup) {
        if (-not (Test-LockedLeftover $script:Backup) -and -not (Test-ForceLeftover $script:Backup)) { throw 'unexpected_backup' }
        Remove-Item -LiteralPath $script:Backup -Force
    }
    Move-Item -LiteralPath $target -Destination $script:Backup -Force
    try { Move-Item -LiteralPath $newPath -Destination $target -Force }
    catch {
        Move-Item -LiteralPath $script:Backup -Destination $target -Force
        Write-UpdateLog 'replace' 'restored' 'none'
        throw 'replace_failed'
    }
    if ((Get-UpdateDigest $target) -ne $expectedHash -or -not (Test-UpdateAcl $target $acl)) {
        Remove-Item -LiteralPath $target -Force
        Move-Item -LiteralPath $script:Backup -Destination $target -Force
        Write-UpdateLog 'replace' 'restored' 'none'
        throw 'replace_failed'
    }
}
function Test-HelperPipe($status) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $hash = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($status.device_id))).Replace('-','').ToLowerInvariant() }
    finally { $sha.Dispose() }
    $pipe = "\\.\pipe\padiem-user-helper-dev_$($hash.Substring(0,32))"
    return (@([IO.Directory]::GetFiles('\\.\pipe\')) -contains $pipe)
}
function Test-HelperReady($status) {
    return ((Get-HelperTask).State -eq 'Running' -and (Test-HelperPipe $status))
}
function New-UpdateEvent($name,$userSid,[switch]$SignalByUser) {
    $rights = if ($SignalByUser) { 'Modify,Synchronize' } else { 'Synchronize' }
    $security = New-Object Security.AccessControl.EventWaitHandleSecurity
    $security.SetAccessRuleProtection($true,$false)
    foreach ($sid in $script:Trusted) {
        $security.AddAccessRule([Security.AccessControl.EventWaitHandleAccessRule]::new(
            [Security.Principal.SecurityIdentifier]::new($sid),'FullControl','Allow'))
    }
    $security.AddAccessRule([Security.AccessControl.EventWaitHandleAccessRule]::new($userSid,$rights,'Allow'))
    $created = $false
    $handle = [Threading.EventWaitHandle]::new($false,'ManualReset',$name,[ref]$created,$security)
    if (-not $created) { $handle.Dispose(); throw 'event_already_exists' }
    return $handle
}
function Get-TaskSid($task) {
    $id = [string]$task.Principal.UserId
    if ($id -match '^S-1-') { return [Security.Principal.SecurityIdentifier]::new($id) }
    return ([Security.Principal.NTAccount]::new($id)).Translate([Security.Principal.SecurityIdentifier])
}
function Wait-HelperIdle($drain,$deadline) {
    [void]$drain.Set()
    do {
        if (@(Get-HelperProcesses).Count -eq 0 -and (Get-HelperTask).State -ne 'Running') { return $true }
        if ((Get-UpdateNow) -ge $deadline) { return $false }
        Wait-UpdateTick
    } while ($true)
}
function Wait-HelperReady($status,$ready,$deadline) {
    do {
        if ($ready.WaitOne(0) -and (Test-HelperReady $status)) { return $true }
        if ((Get-UpdateNow) -ge $deadline) { return $false }
        Wait-UpdateTick
    } while ($true)
}
function Start-OriginalHelper {
    # #8961: one start per update. A helper that is already running (the task says Running, or a process of this path
    # exists) is left alone, so a second run cannot stack a second helper beside it.
    if ($script:HelperStarted) { return }
    $running = $false
    try { $running = ((Get-HelperTask).State -eq 'Running') } catch { $running = $true }
    if (-not $running) { try { $running = (@(Get-HelperProcesses).Count -ne 0) } catch { $running = $true } }
    if ($running) { Write-UpdateLog 'restart' 'already_running' 'none'; return }
    Start-ScheduledTask -TaskName $script:HelperTask -TaskPath $script:TaskFolder
    $script:HelperStarted = $true
    Write-UpdateLog 'restart' 'started' 'none'
}
function Get-OffMark { Join-Path $script:Root 'helper-off' }
function Disable-OriginalHelper {
    # The task is off from here until the run switches it on again, and before a replacement that takes as long as the
    # helper needs to finish its work. A run that is cut off meanwhile (the power, the updater task's time limit) cannot
    # do that, and would leave no trace before its journal is written. So it leaves this name first; the next run finds it.
    try { [IO.File]::WriteAllText((Get-OffMark), '') } catch { Write-UpdateLog 'task' 'off_mark_failed' $_.Exception.GetType().Name }
    Disable-ScheduledTask -TaskName $script:HelperTask -TaskPath $script:TaskFolder | Out-Null
}
function Enable-OriginalHelper {
    Enable-ScheduledTask -TaskName $script:HelperTask -TaskPath $script:TaskFolder | Out-Null
    if (Test-Path -LiteralPath (Get-OffMark)) { Remove-Item -LiteralPath (Get-OffMark) -Force }
}
function Restore-Previous($journal) {
    if($journal.paired){ Restore-PairedPrevious $journal; return }
    if (-not (Test-Path -LiteralPath $script:Backup)) { throw 'rollback_backup_missing' }
    if ((Get-UpdateDigest $script:Backup) -ne $journal.old.sha256) { throw 'rollback_digest_mismatch' }
    Set-UpdateAcl $script:Exe $journal.acl
    Replace-WithoutBackup $script:Backup $script:Exe
    if (-not (Test-UpdateAcl $script:Exe $journal.acl)) { throw 'rollback_acl_changed' }
    Set-Result $journal.old 'rollback'
    Remove-Item -LiteralPath $script:Journal -Force
}
function Complete-PendingUpdate($journal,$drain,$ready) {
    if ((Wait-HelperReady $journal.next $ready ((Get-UpdateNow).AddMinutes(2))) -and
        (-not $journal.paired -or (Test-PairedInstalled $journal))) {
        $done = 'success'
        if ($journal.repair -and $journal.repair.drifted) { $done = 'drift_repaired' }
        Set-Result $journal.next $done
        if ($journal.repair) {
            # One fixed line: both hashes, whether -Force was used and the kind of principal that ran the update.
            $logStep = if ($journal.repair.drifted) { 'drift' } else { 'force' }
            $logCode = if ($journal.repair.drifted) { 'drift_repaired' } else { 'forced_replaced' }
            Write-UpdateLog $logStep $logCode 'none' $null @{old=[string]$journal.repair.from;new=[string]$journal.repair.to;forced=([string][bool]$journal.repair.forced).ToLowerInvariant();principal=[string]$journal.repair.principal}
        }
        Remove-Item -LiteralPath $script:Journal -Force
        Remove-Item -LiteralPath $script:Backup -Force
        if($journal.paired){
            foreach($p in @($script:ParserBackup,$script:ManifestBackup)){
                if(Test-Path $p){Remove-Item -LiteralPath $p -Force}
            }
        }
        return
    }
    Disable-OriginalHelper
    try {
        if (-not (Wait-HelperIdle $drain ((Get-UpdateNow).AddMinutes(2)))) {
            # With the drain asserted a compatible helper cannot start new
            # requests. If it never announced ready, it may be stuck at boot.
            if (-not $ready.WaitOne(0)) {
                # #9311: the new helper never announced itself ready, so it is stuck or never started. Stop every helper
                # process of this program (the task's and the child it starts), then roll back. A helper that is ready and
                # busy is still left alone.
                if (-not (Stop-HelperTree)) { throw 'rollback_waiting' }
            } else { throw 'rollback_waiting' }
        }
        Restore-Previous $journal
    } finally {
        [void]$drain.Reset()
        Enable-OriginalHelper
        if ((Get-HelperTask).State -ne 'Running') { Start-OriginalHelper }
    }
}
function Read-UpdatePreference($sid) {
    # The user can select only a boolean and a version label. This does not
    # authorize any path, command, URL or task argument. Cache only the boolean
    # in the SYSTEM-owned directory, so logoff does not reset an opt-out.
    $file = Join-Path $script:Root 'policy.json'
    $auto = $true
    if (Test-Path -LiteralPath $file) {
        Assert-Locked $file -Private
        $saved = Get-Content -LiteralPath $file -Raw | ConvertFrom-Json
        if ($saved.auto -is [bool]) { $auto = $saved.auto }
    }
    $manual = $null
    $key = 'Registry::HKEY_USERS\' + $sid.Value + '\Software\PADIEM\PCConnect'
    $choice = $null
    try { $choice = Get-ItemProperty -LiteralPath $key -ErrorAction Stop } catch { }
    if ($choice -and $choice.AutoUpdate -is [int] -and $choice.AutoUpdate -in @(0,1)) {
        $auto = $choice.AutoUpdate -eq 1
        $exists = Test-Path -LiteralPath $file
        Write-AtomicJson $file ([PSCustomObject]@{auto=$auto})
        if (-not $exists) { Set-UpdateAcl $file 'O:SYG:SYD:P(A;;FA;;;SY)(A;;FA;;;BA)' }
        Assert-Locked $file -Private
    }
    if ($choice -and (Get-VersionParts $choice.ManualVersion)) { $manual = [string]$choice.ManualVersion }
    [PSCustomObject]@{auto=$auto;manual=$manual}
}
function Update-Permitted($choice,$version) { return ($choice.auto -eq $true -or $choice.manual -ceq $version) }
function Get-UpdateTaskSddl($sid) {
    # Only the actual helper's console account may read/run the fixed task.
    # No task write, delete, DACL or owner rights; SYSTEM/admin retain full access.
    return ('D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FRFX;;;' + $sid.Value + ')')
}
function Grant-UpdateTaskRun($sid) {
    $service = New-Object -ComObject 'Schedule.Service'
    $service.Connect()
    $folder = $service.GetFolder($script:TaskFolder.TrimEnd('\'))
    $task = $folder.GetTask($script:UpdateTask)
    $sddl = Get-UpdateTaskSddl $sid
    $task.SetSecurityDescriptor($sddl, 16)
    $wanted = [Security.AccessControl.RawSecurityDescriptor]::new($sddl)
    $actual = [Security.AccessControl.RawSecurityDescriptor]::new($task.GetSecurityDescriptor(4))
    $w = @($wanted.DiscretionaryAcl | ForEach-Object { $_.SecurityIdentifier.Value + ':' + $_.AccessMask + ':' + $_.AceType + ':' + $_.AceFlags } | Sort-Object)
    $a = @($actual.DiscretionaryAcl | ForEach-Object { $_.SecurityIdentifier.Value + ':' + $_.AccessMask + ':' + $_.AceType + ':' + $_.AceFlags } | Sort-Object)
    if (($w -join ',') -ne ($a -join ',') -or -not ($actual.ControlFlags -band [Security.AccessControl.ControlFlags]::DiscretionaryAclProtected)) { throw 'task_registration_failed' }
}
function Get-DriftRepairCount {
    if (-not (Test-Path -LiteralPath $script:DriftLog)) { return 0 }
    Assert-Locked $script:DriftLog -Private
    $saved = Get-Content -LiteralPath $script:DriftLog -Raw | ConvertFrom-Json
    $since = (Get-UpdateNow).AddHours(-$script:DriftWindowHours)
    return @(@($saved.times) | Where-Object { $_ -and (([DateTime]$_).ToUniversalTime() -gt $since) }).Count
}
function Add-DriftRepairRecord {
    $since = (Get-UpdateNow).AddHours(-$script:DriftWindowHours)
    $times = @()
    if (Test-Path -LiteralPath $script:DriftLog) {
        Assert-Locked $script:DriftLog -Private
        $saved = Get-Content -LiteralPath $script:DriftLog -Raw | ConvertFrom-Json
        $times = @(@($saved.times) | Where-Object { $_ -and (([DateTime]$_).ToUniversalTime() -gt $since) } | ForEach-Object { ([DateTime]$_).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ss') + 'Z' })
    }
    $times += ((Get-UpdateNow).ToString('yyyy-MM-ddTHH:mm:ss') + 'Z')
    $exists = Test-Path -LiteralPath $script:DriftLog
    Write-AtomicJson $script:DriftLog ([PSCustomObject]@{times=@($times)})
    if (-not $exists) { Set-UpdateAcl $script:DriftLog 'O:BAG:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)' }
    Assert-Locked $script:DriftLog -Private
}
function Save-DriftedExe {
    # The executable that does not match the record is kept (one copy, SYSTEM/Administrators only) before it is replaced.
    if (Test-Path -LiteralPath $script:DriftBackup) { Remove-Item -LiteralPath $script:DriftBackup -Force }
    Copy-Item -LiteralPath $script:Exe -Destination $script:DriftBackup -Force
    Set-UpdateAcl $script:DriftBackup 'O:BAG:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)'
    if ((Get-UpdateDigest $script:DriftBackup) -ne $script:Repair.from) { throw 'drift_backup_mismatch' }
}
function Get-OfficialSha($url) {
    # The release script publishes <helper>.sha256 as "<sha256>  padiem-user-helper.exe" next to the helper.
    $path = Join-Path $script:Root 'official.sha256'
    if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force }
    try {
        try { Receive-UpdateFile ($url + '.sha256') 'downloads.padiem.net' $path 1024 } catch { throw 'official_sha_unavailable' }
        $word = ([IO.File]::ReadAllText($path).Trim() -split '\s+')[0].ToLowerInvariant()
        if ($word -cnotmatch '^[0-9a-f]{64}$') { throw 'official_sha_unavailable' }
        return $word
    } finally { if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force } }
}
function Get-PairedRepairTarget($status,$m) {
    # The recorded release manifest hash is the anchor: the manifest of the recorded version is fetched again and
    # must hash to exactly that value; the helper and parser hashes come from inside it.
    if ([string]$status.release_manifest_sha256 -cnotmatch '^[0-9a-f]{64}$') { throw 'drift_repair_unavailable' }
    $version = [string]$status.version
    $prefix = 'https://downloads.padiem.net/pc-helper/' + $version + '/'
    $path = Join-Path $script:Root 'recorded-manifest.json'
    if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force }
    try {
        try { Receive-UpdateFile ($prefix + 'pc-helper-manifest.json') 'downloads.padiem.net' $path 4096 } catch { throw 'official_sha_unavailable' }
        if ((Get-UpdateDigest $path) -cne $status.release_manifest_sha256) { throw 'official_sha_unavailable' }
        $payload = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
        $parts = @($payload.artifacts)
        if ($payload.schema -ne 1 -or $payload.version -cne $version -or $parts.Count -ne 2 -or
            $parts[0].filename -cne 'padiem-user-helper.exe' -or $parts[1].filename -cne 'padiem-document-parser.exe' -or
            [string]$parts[0].sha256 -cnotmatch '^[0-9a-f]{64}$' -or [string]$parts[1].sha256 -cnotmatch '^[0-9a-f]{64}$') { throw 'official_sha_unavailable' }
        return [PSCustomObject]@{version=$version;sha256=[string]$parts[0].sha256;download_url=($prefix + 'padiem-user-helper.exe');
            parser_sha256=[string]$parts[1].sha256;parser_download_url=($prefix + 'padiem-document-parser.exe');
            release_manifest_sha256=[string]$status.release_manifest_sha256;release_manifest_url=($prefix + 'pc-helper-manifest.json');
            min_supported_version=$m.min_supported_version}
    } finally { if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force } }
}
function Get-DriftedRecord($status) {
    # The install record as the files on disk really are: the helper, and the parser and release manifest when present.
    $record = $status | ConvertTo-Json -Depth 8 | ConvertFrom-Json
    $record.sha256 = Get-UpdateDigest $script:Exe
    foreach ($pair in @(@('parser_sha256',$script:ParserExe),@('release_manifest_sha256',$script:BundleManifest))) {
        if ($script:ParserExe -and (Test-Path -LiteralPath $pair[1])) { $record | Add-Member -NotePropertyName $pair[0] -NotePropertyValue (Get-UpdateDigest $pair[1]) -Force }
        else { $record.PSObject.Properties.Remove($pair[0]) }
    }
    return $record
}
function Initialize-Repair($status,$m,$sid,$drifted) {
    $choice = Read-UpdatePreference $sid
    $target = Get-RepairTarget $status $m $choice
    $script:Repair = [PSCustomObject]@{drifted=[bool]$drifted;forced=[bool]$Force;principal=(Get-PrincipalKind);from=[string](Get-UpdateDigest $script:Exe);to=[string]$target.sha256}
    if ($drifted -and -not $Force -and (Get-DriftRepairCount) -ge $script:DriftLimit) {
        # Repeated drift on one device inside the window: stop repairing and report a failure.
        Write-UpdateLog 'drift' 'drift_repair_limited' 'none' $null @{old=$script:Repair.from;new=$script:Repair.to}
        Set-Result $status 'drift_repair_limited'
        throw 'drift_repair_limited'
    }
    return $target
}
function Get-RepairTarget($status,$m,$choice) {
    # The version this device is offered (managed PC: target, others: stable), unless automatic updates are off:
    # then only the version written in the install record is fetched again, never a newer one.
    # Neither is a release older than the recorded one ever installed: a repair then brings the recorded version back.
    $known = [bool](Get-VersionParts $status.version)
    $older = $known -and (Compare-Version $m.version $status.version) -lt 0
    if (-not $older -and (Update-Permitted $choice $m.version)) { return $m }
    if (-not $known) { throw 'drift_version_unknown' }
    if ($status.version -ceq $m.version) { return $m }
    if ($m.parser_sha256 -or $status.parser_sha256) { return Get-PairedRepairTarget $status $m }
    $url = 'https://downloads.padiem.net/pc-helper/' + $status.version + '/padiem-user-helper.exe'
    return [PSCustomObject]@{version=[string]$status.version;sha256=(Get-OfficialSha $url);download_url=$url;min_supported_version=$m.min_supported_version}
}
function Set-UpToDate($status,$m) {
    # Nothing to install. A run that ends here says so, and drops an offer that is no longer one.
    $status.PSObject.Properties.Remove('update_available_version')
    # Retain a failed candidate receipt while that release is held or paused.
    $result = if ($status.update_target_sha256 -ne $m.sha256 -and
        $status.update_result -in @('hash_mismatch','signature_mismatch','download_failed','rollback')) { $status.update_result } else { 'current' }
    Set-Result $status $result
}
function Test-HelperUserLoggedOn($sid) {
    # Windows makes this key in the user's own hive when a desktop session starts, and it is gone after the logoff.
    # It is about the helper's own account: somebody else at the console is not a reason to start this helper.
    return (Test-Path -LiteralPath ('Registry::HKEY_USERS\' + $sid.Value + '\Volatile Environment'))
}
function Start-StoppedHelper {
    # A task the updater could not change (Add-HelperComeBack) starts the helper only at logon, so a helper that ended
    # would stay away until the next one. A run that ended well starts it once. Not started: a task somebody disabled, a
    # helper that is running, an open transaction, and a program that is not the recorded one.
    try {
        $task = Get-HelperTask
        if ([string]$task.State -in @('Running','Disabled') -or -not (Test-HelperUserLoggedOn (Get-TaskSid $task))) { return }
        if ((Test-Path -LiteralPath $script:Journal) -or @(Get-HelperProcesses).Count -ne 0) { return }
        [void](Read-UpdateStatus)
        Start-OriginalHelper
    } catch { Write-UpdateLog 'restart' (Get-UpdateFailureCode $_) ([string]$_.Exception.GetType().Name) }
}
function Invoke-HelperUpdate {
    $task = Get-HelperTask
    try { [void](Add-HelperComeBack) } catch { Write-UpdateLog 'task' 'come_back_failed' $_.Exception.GetType().Name }
    $journaled = Test-Path -LiteralPath $script:Journal
    $script:Step = 'status'
    # A run cut off between the two renames of Swap-InByRename left no helper at all. The old one goes back to its name
    # first; what the journal says about it is checked and settled below, as after any other cut.
    if ($journaled -and -not (Test-Path -LiteralPath $script:Exe) -and (Test-Path -LiteralPath $script:Backup)) {
        Move-Item -LiteralPath $script:Backup -Destination $script:Exe
    }
    # A record that is broken while the installed files are whole is written again from them; anything else still stops here.
    try { $status = Read-UpdateStatus -Recover } catch { $status = Restore-InstallRecord $task $_ }
    # A recorded hash that is not the installed file is repaired from the official release, not refused. -Force repairs without it.
    $drifted = (-not $journaled) -and ((Get-UpdateDigest $script:Exe) -ne $status.sha256)
    $repair = (-not $journaled) -and ($drifted -or $Force)
    $sid = Get-TaskSid $task
    $drain = New-UpdateEvent $script:DrainName $sid
    $ready = $null
    try {
        $ready = New-UpdateEvent $script:ReadyName $sid -SignalByUser
        # An earlier run switched the helper's task off and was cut off before it changed a file. No other run is under
        # way: the two names above are this run's. A run cut off after its journal was written is settled just below.
        if (-not $journaled -and (Test-Path -LiteralPath (Get-OffMark))) { Enable-OriginalHelper }
        if (Test-Path -LiteralPath $script:Journal) {
            $j = Read-UpdateRecord $script:Journal 'update_journal'
            if($j.paired){
                if(Test-PairedInstalled $j){
                    Set-Result $j.next 'pending'
                    Enable-OriginalHelper
                    if((Get-CimInstance Win32_ComputerSystem).UserName){
                        if((Get-HelperTask).State -ne 'Running'){Start-OriginalHelper}
                        Complete-PendingUpdate $j $drain $ready
                    }
                } else {
                    # The run that was cut off had switched the helper's task off. The files are the old ones again, so it is
                    # switched on again; without this the helper stayed away until the next release.
                    Restore-Previous $j
                    Enable-OriginalHelper
                }
                return
            }
            $actual = Get-UpdateDigest $script:Exe
            if ($actual -eq $j.old.sha256 -and -not (Test-Path -LiteralPath $script:Backup)) {
                # The old bytes survived or a rollback finished before its receipt.
                if ($status.sha256 -ne $j.old.sha256) { Set-Result $j.old 'rollback' }
                Remove-Item -LiteralPath $script:Journal -Force
                Enable-OriginalHelper
                if ((Get-CimInstance Win32_ComputerSystem).UserName) { Start-OriginalHelper }
                return
            }
            if ($actual -ne $j.next.sha256 -or -not (Test-UpdateAcl $script:Exe $j.acl)) {
                throw 'unverified_transaction'
            }
            Set-Result $j.next 'pending'
            Enable-OriginalHelper
            if ((Get-CimInstance Win32_ComputerSystem).UserName) {
                if ((Get-HelperTask).State -ne 'Running') { Start-OriginalHelper }
                Complete-PendingUpdate $j $drain $ready
            }
            return
        }
        # The owner's choice is read before anything can end this run, for a paired release too: it is kept in the SYSTEM
        # folder, so a run before logon knows an opt-out, and the record says what this PC goes by.
        $choice = Read-UpdatePreference $sid
        $status | Add-Member -NotePropertyName auto_update -NotePropertyValue $choice.auto -Force
        $script:Step = 'manifest'
        try { $m = Get-Manifest $status.device_id } catch { Set-Result $status 'manifest_rejected'; return }
        $offered = $m
        $script:Offered = $m
        if($status.parser_sha256 -and -not $m.parser_sha256){
            Set-Result $status 'manifest_rejected'; return
        }
        if($m.parser_sha256){
            if ($repair) { $m = Initialize-Repair $status $m $sid $drifted }
            Invoke-PairedUpdate $m $status $sid $drain $ready
            return
        }
        $oldRecord = $status
        if ($repair) {
            $m = Initialize-Repair $status $m $sid $drifted
            $oldRecord = Get-DriftedRecord $status
        }
        if (-not $repair -and $status.sha256 -eq $m.sha256) {
            if ($status.version -ne $m.version) { $status | Add-Member -NotePropertyName version -NotePropertyValue $m.version -Force }
            Set-UpToDate $status $m
            return
        }
        # Existing installs acquire a release label when their exact digest
        # matches the manifest. Never infer an upgrade from an unknown digest.
        if (-not $repair -and -not $status.version) { Set-Result $status 'deferred'; return }
        if (-not $repair -and (Compare-Version $m.version $status.version) -le 0) { Set-UpToDate $status $m; return }
        if ((Compare-Version $m.version $m.min_supported_version) -lt 0) { Set-Result $status 'manifest_rejected'; return }
        if (-not $repair -and -not (Update-Permitted $choice $m.version)) {
            $status | Add-Member -NotePropertyName update_available_version -NotePropertyValue $m.version -Force
            Set-Result $status 'available'
            return
        }
        $status.PSObject.Properties.Remove('update_available_version')
        if (-not $repair -and $status.update_target_sha256 -eq $m.sha256 -and $status.update_result -in @('hash_mismatch','signature_mismatch','rollback')) { Set-Result $status $status.update_result; return }
        $script:TargetSha = $m.sha256
        $status | Add-Member -NotePropertyName update_target_sha256 -NotePropertyValue $m.sha256 -Force
        if ($repair -and $Force) {
            foreach ($leftover in @($script:Candidate,$script:Backup)) { if (Test-Path -LiteralPath $leftover) { Remove-Item -LiteralPath $leftover -Force } }
        }
        $script:Step = 'download'
        try {
            # #8961: a candidate an earlier run left behind is used when it already is the target; otherwise it is
            # removed and fetched again.
            $downloaded = $false
            if (Test-Path -LiteralPath $script:Candidate) {
                if ((Get-UpdateDigest $script:Candidate) -eq $m.sha256) {
                    $downloaded = $true
                    Write-UpdateLog 'download' 'reused' 'none' $null @{target=$m.sha256}
                } else {
                    if (-not (Test-LockedLeftover $script:Candidate)) { throw 'unexpected_candidate' }
                    Remove-Item -LiteralPath $script:Candidate -Force
                    Write-UpdateLog 'download' 'discarded' 'none'
                }
            }
            if (-not $downloaded) {
                Write-UpdateLog 'download' 'started' 'none'
                try { Receive-UpdateFile $m.download_url 'downloads.padiem.net' $script:Candidate 268435456 }
                catch { Set-Result $status 'download_failed'; return }
                Write-UpdateLog 'download' 'finished' 'none'
            }
            $script:Step = 'hash'
            if ((Get-UpdateDigest $script:Candidate) -ne $m.sha256) { Set-Result $status 'hash_mismatch'; return }
            # When the current helper has a valid signer, the candidate must
            # also be valid and carry exactly the same certificate.
            $oldSignature = Get-AuthenticodeSignature -LiteralPath $script:Exe
            $newSignature = Get-AuthenticodeSignature -LiteralPath $script:Candidate
            if ($oldSignature.Status -ne 'NotSigned' -and
                ($oldSignature.Status -ne 'Valid' -or $newSignature.Status -ne 'Valid' -or
                 $oldSignature.SignerCertificate.Thumbprint -ne $newSignature.SignerCertificate.Thumbprint)) {
                Set-Result $status 'signature_mismatch'; return
            }
            # Off before the helper is asked to leave: its task would bring it back within a minute, in the middle of this.
            # Switching the task off leaves a running helper alone. A run that ends before the replacement only switches it
            # on again; whether a helper is to be started is then seen at the end of the run (Start-StoppedHelper).
            $replacing = $false
            Disable-OriginalHelper
            try {
                # Old binaries do not understand the event. Wait for logoff/boot
                # rather than forcing termination. An idle PC may stage an update
                # offline; the logon trigger verifies the pending transaction.
                $waitMinutes = if ($status.version -and (Compare-Version $status.version $m.min_supported_version) -lt 0) { 345 } else { 10 }
                if (-not (Wait-HelperIdle $drain ((Get-UpdateNow).AddMinutes($waitMinutes)))) {
                    # #8961: a helper that is still running holds the image, so the run ended as "deferred" and the release
                    # never arrived. End every process of this exact path and wait; only a helper that will not end defers.
                    $idle = $false
                    try { $idle = Stop-HelperForReplace } catch { $idle = $false }
                    if (-not $idle -and $Force) { $idle = Stop-HelperTree }
                    if (-not $idle) { Set-Result $status 'deferred'; return }
                }
                # A pause or changed cohort while waiting for idle must prevent
                # a previously downloaded candidate from being installed.
                try { $fresh = Get-Manifest $status.device_id } catch { Set-Result $status 'deferred'; return }
                if ($fresh.sha256 -ne $offered.sha256 -or $fresh.version -ne $offered.version) {
                    $status.PSObject.Properties.Remove('update_available_version')
                    Set-Result $status 'deferred'
                    return
                }
                $replacing = $true
                if (@(Get-HelperProcesses).Count -ne 0) { Set-Result $status 'deferred'; return }
                $choice = Read-UpdatePreference $sid
                $status | Add-Member -NotePropertyName auto_update -NotePropertyValue $choice.auto -Force
                if (-not $repair -and -not (Update-Permitted $choice $m.version)) {
                    $status | Add-Member -NotePropertyName update_available_version -NotePropertyValue $m.version -Force
                    Set-Result $status 'available'
                    return
                }
                # A repair settles its state files' leftovers before it touches the executable.
                if ($repair) { Clear-StagingLeftover ($script:Status + '.new'); Clear-StagingLeftover ($script:Journal + '.new') }
                $acl = Get-UpdateAcl $script:Exe
                $next = $status | ConvertTo-Json -Depth 8 | ConvertFrom-Json
                $next.sha256 = $m.sha256
                if ($repair -and $drifted) {
                    $next | Add-Member -NotePropertyName drift_old_sha256 -NotePropertyValue $script:Repair.from -Force
                    $next | Add-Member -NotePropertyName drift_new_sha256 -NotePropertyValue $script:Repair.to -Force
                }
                $next | Add-Member -NotePropertyName version -NotePropertyValue $m.version -Force
                $journal = [PSCustomObject]@{old=$oldRecord;next=$next;acl=$acl;repair=$script:Repair}
                if ($repair -and $drifted) { Save-DriftedExe }
                if ($drifted -and -not $Force) { Add-DriftRepairRecord }
                # #8961: stop every process of this path and wait first; a stop that cannot finish leaves no journal, so
                # the next run starts clean instead of reading an unverified transaction.
                $script:Step = 'replace'
                Write-UpdateLog 'replace' 'started' 'none'
                $stopped = $false
                try { $stopped = Stop-HelperForReplace } catch { $stopped = $false }
                if (-not $stopped) { Set-Result $status 'deferred'; return }
                Write-AtomicJson $script:Journal $journal
                Set-UpdateAcl $script:Candidate $acl
                if ((Get-UpdateDigest $script:Candidate) -ne $m.sha256) { throw 'candidate_digest_mismatch' }
                # 이름 바꾸기로 교체한다(현재 -> .old, 새 파일 -> 현재). 되돌리기는 .old가 맡는다.
                Swap-InByRename $script:Candidate $script:Exe $m.sha256 $acl
                Write-UpdateLog 'replace' 'replaced' 'none' $null @{new=$m.sha256}
                Set-Result $next 'pending'
                [void]$drain.Reset()
                Enable-OriginalHelper
                if ((Get-CimInstance Win32_ComputerSystem).UserName) {
                    Start-OriginalHelper
                    Complete-PendingUpdate $journal $drain $ready
                }
            } finally {
                [void]$drain.Reset()
                Enable-OriginalHelper
                if ($replacing -and (Get-HelperTask).State -ne 'Running' -and (Get-CimInstance Win32_ComputerSystem).UserName) { Start-OriginalHelper }
            }
        } finally {
            if (Test-Path -LiteralPath $script:Candidate) { Remove-Item -LiteralPath $script:Candidate -Force }
        }
    } finally {
        $drain.Dispose()
        if ($ready) { $ready.Dispose() }
    }
}

function Register-HelperUpdater($text) {
    $existing = Get-ScheduledTask -TaskPath $script:TaskFolder -TaskName $script:UpdateTask -ErrorAction SilentlyContinue
    if ($existing -and $existing.State -eq 'Running') { throw 'updater_running' }
    # A recorded hash that is not the installed file must not stop the registration: the repair itself runs from this
    # updater, so refusing here would keep a drifted PC from ever receiving it.
    [void](Get-HelperTask); [void](Read-UpdateStatus -Recover)
    New-PrivateRoot
    if (-not $text) { throw 'missing_fixed_source' }
    if (Test-Path -LiteralPath $script:ScriptFile) { Assert-Locked $script:ScriptFile -Private }
    $tmp = Join-Path $script:Root 'update.new'
    [IO.File]::WriteAllText($tmp,$text,[Text.UTF8Encoding]::new($false))
    if (Test-Path -LiteralPath $script:ScriptFile) { Replace-WithoutBackup $tmp $script:ScriptFile }
    else { [IO.File]::Move($tmp,$script:ScriptFile) }
    # Inherited private DACL is already effective; no user may write the script.
    # Owner Administrators; SYSTEM and Administrators full control; Users read-only (#9299).
    Set-UpdateAcl $script:ScriptFile $script:FileSddl
    Assert-Locked $script:ScriptFile -Private
    $ps = Join-Path ([Environment]::GetFolderPath('System')) 'WindowsPowerShell\v1.0\powershell.exe'
    $action = New-ScheduledTaskAction -Execute $ps -Argument ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $script:ScriptFile + '"')
    $boot = New-ScheduledTaskTrigger -AtStartup
    $login = New-ScheduledTaskTrigger -AtLogOn
    $interval = New-ScheduledTaskTrigger -Once -At (Get-UpdateNow).ToLocalTime().AddMinutes(1) -RepetitionInterval ([TimeSpan]::FromHours(6))
    $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::FromHours(6))
    Register-ScheduledTask -TaskPath $script:TaskFolder -TaskName $script:UpdateTask -Action $action -Trigger @($boot,$login,$interval) -Principal $principal -Settings $settings -Force | Out-Null
    Grant-UpdateTaskRun (Get-TaskSid (Get-HelperTask))
}
function Unregister-HelperUpdater {
    if (Test-Path -LiteralPath $script:Root) {
        Assert-Locked $script:Root -Private
        if (Test-Path -LiteralPath $script:Journal) { throw 'pending_rollback' }
    }
    $task = Get-ScheduledTask -TaskPath $script:TaskFolder -TaskName $script:UpdateTask -ErrorAction SilentlyContinue
    if ($task -and $task.State -eq 'Running') { throw 'updater_running' }
    if ($task) { Unregister-ScheduledTask -TaskPath $script:TaskFolder -TaskName $script:UpdateTask -Confirm:$false }
    if (Test-Path -LiteralPath $script:ScriptFile) { Assert-Locked $script:ScriptFile -Private; Remove-Item -LiteralPath $script:ScriptFile -Force }
    foreach ($name in @('manifest-cache.json','manifest.json','candidate.exe','previous.exe','policy.json','updater.log','updater.log.1','drifted.exe','drift-repairs.json','official.sha256','update.refresh')) {
        $file = Join-Path $script:Root $name
        if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file -Force }
    }
}
if (-not $LibraryOnly) {
    if ($Register) { Register-HelperUpdater $SourceText }
    elseif ($Unregister) { Unregister-HelperUpdater }
    else { Invoke-UpdateRun; if ($script:LogFailed) { exit 3 } }
}
'''


def _compose_paired_updater() -> str:
    """Inline fixed companion code; no local source file is needed on the PC."""
    from pathlib import Path
    from runpy import run_path

    source = Path(__file__).with_name("pc_helper_paired_update.py")
    paired = run_path(str(source))["PAIRED_PS_BLOCK"]
    marker = "\nfunction Invoke-HelperUpdate {"
    if _UPDATE_SCRIPT.count(marker) != 1:
        raise RuntimeError("paired updater splice point changed")
    return _UPDATE_SCRIPT.replace(marker, "\n" + paired + marker, 1)


_TRAILING_KEEP_NOTE = re.compile(r"\s+#\s*tier-limit-keep:.*$")


def _shipped_script() -> str:
    """The script a PC runs: the reviewed source, wire-trimmed to fit one command.

    The offline Mesh command must fit the 32767-character command line. The wire
    copy drops what PowerShell does not execute (whole-line comments, blank lines,
    indentation) and the trailing ``tier-limit-keep`` review note, which guards the
    source value and is not part of the script. Statements themselves are unchanged.
    """
    lines = []
    for line in _compose_paired_updater().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        lines.append(_TRAILING_KEEP_NOTE.sub("", line).strip())
    return "\n".join(lines) + "\n"


def helper_update_script() -> str:
    return _shipped_script()


# #9293: the updater script is no longer carried inside the Mesh command (the 32767-character command line was
# full). The command is a short start part: it downloads update.ps1 from the release host and runs it only when
# its SHA-256 is exactly UPDATER_SHA256 below. A different file, an unreachable host or a bad answer changes
# nothing on the PC. Release order is fixed: upload the file, verify the served bytes, then deploy the server
# that carries the new UPDATER_SHA256 (python pc_helper_update.py --emit <path> prints the bytes to upload).
UPDATER_SHA256 = "207807e1a808311dc670ac8669e7542d2eb1636fb2cc705500bee33767e4866d"
UPDATER_DOWNLOAD_BASE = "https://downloads.padiem.net/pc-helper-updater/"
_BOOTSTRAP_LIMIT_BYTES = 262144  # tier-limit-keep: 4 start part download size protection
_BOOTSTRAP_TIMEOUT_MS = 30000  # tier-limit-keep: 4 start part download time protection
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


def updater_download_url(sha256: str | None = None) -> str:
    """Content-addressed: the key holds the one file whose SHA-256 is in the key."""
    sha256 = UPDATER_SHA256 if sha256 is None else sha256
    if _SHA256_HEX.fullmatch(sha256) is None:
        raise ValueError("updater sha256 must be 64 lowercase hex characters")
    return UPDATER_DOWNLOAD_BASE + sha256 + "/update.ps1"


def _bootstrap_fetch(url: str) -> str:
    """PowerShell that leaves the answer's bytes in $bytes; any failure is one fixed word."""
    return (
        "try{$r=[Net.HttpWebRequest]::Create('" + url + "');$r.AllowAutoRedirect=$false;"
        "$r.Timeout=" + str(_BOOTSTRAP_TIMEOUT_MS) + ";$r.ReadWriteTimeout=" + str(_BOOTSTRAP_TIMEOUT_MS) + ";"
        "$p=$r.GetResponse();try{"
        "if([int]$p.StatusCode -ne 200 -or $p.ResponseUri.AbsoluteUri -cne '" + url + "'){throw 'x'};"
        "$m=New-Object IO.MemoryStream;$s=$p.GetResponseStream();$b=New-Object byte[] 65536;"
        "while(($n=$s.Read($b,0,65536)) -gt 0){$m.Write($b,0,$n);if($m.Length -gt " + str(_BOOTSTRAP_LIMIT_BYTES) + "){throw 'x'}};"
        "$bytes=$m.ToArray()}finally{$p.Dispose()}}catch{throw 'updater_download_failed'}"
    )


def render_updater_bootstrap(*, sha256: str, url: str, unregister: bool = False, fetch: str | None = None) -> str:
    """The short start part. `fetch` replaces only the download step (tests); the checks are never skipped."""
    if _SHA256_HEX.fullmatch(sha256) is None:
        raise ValueError("updater sha256 must be 64 lowercase hex characters")
    action = "-Unregister" if unregister else "-Register -SourceText $source"
    return (
        "$ErrorActionPreference='Stop';"
        + (fetch if fetch is not None else _bootstrap_fetch(url)) + ";"
        "$h=[BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($bytes)).Replace('-','').ToLowerInvariant();"
        "if($h -cne '" + sha256 + "'){throw 'updater_sha_mismatch'};"
        "$source=[Text.UTF8Encoding]::new($false).GetString($bytes);"
        "& ([scriptblock]::Create($source)) " + action
    )


def render_helper_updater_command(*, unregister: bool = False) -> str:
    """A short fixed start part: download, compare with the pinned SHA-256, run only on an exact match."""
    return render_updater_bootstrap(sha256=UPDATER_SHA256, url=updater_download_url(), unregister=unregister)


def render_helper_updater_installer_block() -> str:
    return "function Register-PadiemHelperUpdater {\n  " + render_helper_updater_command() + "\n}\n"


def mesh_helper_updater_command(*, unregister: bool = False) -> str:
    command = render_helper_updater_command(unregister=unregister)
    encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
    return "powershell.exe -NoProfile -NonInteractive -EncodedCommand " + encoded


def _emit(path: str) -> int:
    """Write the exact bytes the pinned SHA-256 names, and refuse when the pin is stale."""
    data = helper_update_script().encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    if digest != UPDATER_SHA256:
        print("UPDATER_PIN_STALE actual=" + digest + " pinned=" + UPDATER_SHA256, file=sys.stderr)
        return 1
    with open(path, "wb") as handle:
        handle.write(data)
    print("UPDATER_SHA256=" + digest)
    print("UPDATER_URL=" + updater_download_url())
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--emit":
        raise SystemExit(_emit(sys.argv[2]))
    raise SystemExit("usage: pc_helper_update.py --emit <path>")
