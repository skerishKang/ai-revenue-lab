"""PC-side lifetime for a detached SYSTEM shell."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import time

from padiem_ai_core.pc_shell_selection import SYSTEM_SHELL_PROGRESS_ENV

from .local_agent_meshcentral_dispatch_job import checked_dispatch_id, dispatch_job_create_ps


_UNIX_EPOCH = datetime.fromtimestamp(0, timezone.utc)
_MILLISECOND = timedelta(milliseconds=1)


class SystemShellLease:
    """Carry only deadlines accepted for this dispatch, owner, device and claim."""

    def __init__(self, dispatch, renew, *, interval, retry):
        scope = (checked_dispatch_id(dispatch.dispatch_id), dispatch.owner_ref,
                 dispatch.device_id, dispatch.node_ref, dispatch.nonce)
        if not all(isinstance(field, str) and field for field in scope):
            raise ValueError("SYSTEM shell requires the claimed job scope")
        self.scope = hashlib.sha256(json.dumps(scope, separators=(",", ":")).encode()).hexdigest()
        self.deadline: datetime | None = None
        self.revoked = False
        self._renew = renew
        self._interval = interval
        self._retry = retry
        self._next_renewal = 0.0

    @property
    def live(self):
        return not self.revoked and self.deadline is not None and self.deadline > datetime.now(timezone.utc)

    def refresh(self, *, console_released=False):
        if self.revoked or (not console_released and time.monotonic() < self._next_renewal):
            return False
        self._next_renewal = time.monotonic() + self._retry
        try:
            status, body = self._renew({"console_released": True} if console_released else {})
        except Exception:
            return False
        if status == 409:
            self.revoked = True
            return False
        if status != 200 or not isinstance(body, dict):
            return False
        claimed_until = body.get("claimed_until")
        if not isinstance(claimed_until, str):
            return False
        try:
            instant = datetime.fromisoformat(claimed_until.replace("Z", "+00:00"))
        except ValueError:
            return False
        if instant.tzinfo is None or instant <= datetime.now(timezone.utc):
            return False
        if self.deadline is None or instant > self.deadline:
            self.deadline = instant
        self._next_renewal = time.monotonic() + self._interval
        return not console_released or body.get("console_released") is True


_LAUNCH_DIRECTORY = r"""
if(Test-Path -LiteralPath $receipt){
  try { $same=([IO.File]::ReadAllText($receipt) | ConvertFrom-Json).scope -ceq '@@SCOPE@@' }
  catch { $same=$false }
  if($same){ 'PADIEM_DETACHED:started' } else { 'PADIEM_DETACHED:unknown' }
  return
}
if([IO.Directory]::Exists($dir) -or [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() -ge @@DEADLINE@@){
  'PADIEM_DETACHED:unknown'; return
}
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
$acl=[Security.AccessControl.DirectorySecurity]::new()
$acl.SetAccessRuleProtection($true,$false)
$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
  $sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
[void][IO.Directory]::CreateDirectory($dir,$acl)
"""

LAUNCH_RECEIPT_CHECK = r"""
# The supervisor publishes the receipt only after entering the Windows job.
if(-not [IO.File]::Exists($receipt)){ 'PADIEM_DETACHED:unknown'; return }
"""

_SUPERVISOR = r"""
$ErrorActionPreference='Stop'
$directory=$PSScriptRoot
$receipt=Join-Path $directory 'process.json'
$stopped=Join-Path $directory 'stopped'
$deadline=[int64]@@DEADLINE@@
$scope='@@SCOPE@@'
$clockStart=[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
$elapsed=[Diagnostics.Stopwatch]::StartNew()
if($clockStart -ge $deadline){ return }
@@JOB@@
if($__padiem_job -eq [IntPtr]::Zero){ throw 'SYSTEM shell job containment unavailable' }

# The command runs in a child of this supervisor and inherits its Windows job.
# Leave kill-on-close armed even on success, so the scoped process tree ends
# when the supervisor exits or crashes.
$task=Join-Path $directory 'command.ps1'
[IO.File]::WriteAllBytes($task,[Convert]::FromBase64String('@@TASK@@'))
$me=[Diagnostics.Process]::GetCurrentProcess()
try { $stamp=$me.StartTime.ToFileTimeUtc() } finally { $me.Dispose() }
$state=@{pid=$PID;created=$stamp;scope=$scope;deadline=$deadline} | ConvertTo-Json -Compress
$temporary=Join-Path $directory 'process.tmp'
[IO.File]::WriteAllText($temporary,$state)
[IO.File]::Move($temporary,$receipt)
if([IO.File]::Exists($stopped) -or [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() -ge $deadline){ return }

$env:@@PROGRESS@@=Join-Path $directory 'running.bin'
# Even a job that emits no live UTF-8 has an empty running page. Its
# final capture envelope is never mistaken for visible text.
[IO.File]::WriteAllBytes($env:@@PROGRESS@@,[byte[]]::new(0))
$start=[Diagnostics.ProcessStartInfo]::new()
$start.FileName=Join-Path $PSHOME 'powershell.exe'
$start.Arguments='-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "'+$task+'"'
$start.WorkingDirectory=(Get-Location).ProviderPath
$start.UseShellExecute=$false
$start.CreateNoWindow=$true
$start.RedirectStandardInput=$true
$process=[Diagnostics.Process]::Start($start)
try {
  $process.StandardInput.Close()
  while(-not $process.WaitForExit(@@POLL_MS@@)){
    if([IO.File]::Exists($stopped)){ return }
    try {
      $state=[IO.File]::ReadAllText($receipt) | ConvertFrom-Json
      if($state.scope -ceq $scope -and $state.pid -eq $PID -and $state.created -eq $stamp){
        $deadline=[Math]::Max($deadline,[int64]$state.deadline)
      }
    } catch {} # A failed read cannot extend the last accepted lease.
    $now=[Math]::Max([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds(),$clockStart+$elapsed.ElapsedMilliseconds)
    if($now -ge $deadline){
      [IO.File]::WriteAllText($stopped,'lease_expired')
      return
    }
  }
} finally { $process.Dispose() }
"""

_REFRESH = r"""
  $now=[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
  if($now -lt [int64]$record.deadline -and [int64]@@DEADLINE@@ -gt [int64]$record.deadline -and
      -not [IO.File]::Exists((Join-Path $dir 'stopped'))){
    $record.deadline=[int64]@@DEADLINE@@
    try {
      $update=Join-Path $dir 'process.renew'
      [IO.File]::WriteAllText($update,($record | ConvertTo-Json -Compress))
      [IO.File]::Replace($update,$receipt,[NullString]::Value)
    } catch {} # The supervisor still has its prior expiry and the next probe can retry.
  }
"""
_STOP = r"""
  try {
    $flag=[IO.File]::Open((Join-Path $dir 'stopped'),'CreateNew','Write','Read')
    $flag.Dispose()
  } catch [IO.IOException] {}
"""


def _pc_deadline(lease: SystemShellLease) -> str:
    if lease.deadline is None:
        raise ValueError("SYSTEM shell requires a lease before launch")
    return str((lease.deadline - _UNIX_EPOCH) // _MILLISECOND)


def protected_launch_directory(lease: SystemShellLease) -> str:
    return _LAUNCH_DIRECTORY.replace("@@SCOPE@@", lease.scope).replace("@@DEADLINE@@", _pc_deadline(lease))


def protected_worker(job: str, task: str, lease: SystemShellLease, *, poll_seconds: float) -> str:
    import base64

    return (
        _SUPERVISOR.replace("@@DEADLINE@@", _pc_deadline(lease))
        .replace("@@SCOPE@@", lease.scope)
        .replace("@@JOB@@", dispatch_job_create_ps(job))
        .replace("@@POLL_MS@@", str(timedelta(seconds=poll_seconds) // _MILLISECOND))
        .replace("@@PROGRESS@@", SYSTEM_SHELL_PROGRESS_ENV)
        .replace("@@TASK@@", base64.b64encode(task.encode("utf-8-sig")).decode("ascii"))
    )


def protected_observation(lease: SystemShellLease, *, stop: bool) -> tuple[str, str]:
    scope_check = "if($record.scope -cne '" + lease.scope + "'){ throw 'receipt scope mismatch' }"
    if stop:
        return scope_check, _STOP
    return scope_check, _REFRESH.replace("@@DEADLINE@@", _pc_deadline(lease)) if lease.live else ""
