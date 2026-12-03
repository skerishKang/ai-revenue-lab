"""PC job folders do not outlive the connector retention period.

Every detached PC shell job gets a folder named ``Padiem-Shell-<dispatch id>`` under the local application data of
the account that runs the PC console (partial.bin, running.bin, stdout.txt, the worker, the process receipt and
the stop marker, see local_agent_meshcentral_detached). Nothing removed them, so they grew with the output of
every job.

The launch script that starts the next job on the same PC now also removes the old, ended folders of this lane.
That needs no PC update: the script is the one the executor sends with every launch.

The period is the one the host already names for what a connector leaves behind (대표 결정 2026-12-02,
apps/padiem-chat/app/connector_retention.py): ``PADIEM_CHAT_CONNECTOR_CONVERSATION_RETENTION_DAYS``, and for the
stored originals ``PADIEM_CHAT_CONNECTOR_ORIGINAL_RETENTION_DAYS``. A job folder is the PC's copy of such an
original, so it follows the shorter of the two that are set. As there, an absent, empty or non-positive value
means nothing is deleted: the launch script is then exactly what it was before.

What is removed, and nothing else (the PowerShell below is the whole rule):

* a directory directly under that application data folder whose name is ``Padiem-Shell-dsp_<hex>``, matched
  case-sensitively and in full;
* that is not a link, and holds only plain files (a directory, a link or a read-only file inside means it is not
  one of ours, and it is left as it is);
* whose job has ended: ``stdout.txt`` (the worker's last act) or ``stopped`` is there, or the process its
  receipt names is not running (the same pid and start time test the status script uses); a folder with a receipt
  whose process is running, or with no sign of an ending, is never touched; a receipt that cannot be read leaves
  the folder alone;
* whose newest file (an empty folder: the folder itself) is older than the period.

Removal is best effort. The files that show a job has ended go last, so a folder that could only be removed in
part still shows that it can be removed. A folder that cannot be removed (a handle still open on it, a denied
delete) is skipped, a failure anywhere is swallowed, and the sweep stops after a time budget so a backlog on a PC is worked off over
the next launches instead of holding the console. The sweep prints nothing: the launch script's own answer is
parsed by the executor.
"""
from __future__ import annotations

import os
from typing import Mapping

#: The settings connector_retention already reads. The names are the same on purpose.
CONVERSATION_DAYS_ENV = "PADIEM_CHAT_CONNECTOR_CONVERSATION_RETENTION_DAYS"
ORIGINAL_DAYS_ENV = "PADIEM_CHAT_CONNECTOR_ORIGINAL_RETENTION_DAYS"

#: One launch spends at most this long removing folders; the PC console serves one exchange at a time.
SWEEP_BUDGET_MS = 2000  # tier-limit-keep: 4 PC 콘솔은 한 번에 한 교환만 처리하므로 청소가 작업 시작을 오래 붙잡지 않게 한다


def _days(raw) -> int | None:
    text = str(raw or "").strip()
    if not text.isdecimal():
        return None
    value = int(text)
    return value if value >= 1 else None


def retention_days(env: Mapping[str, str] | None = None) -> int | None:
    """The days a job folder is kept, or None when the host named no period (nothing is deleted)."""
    source = os.environ if env is None else env
    named = [days for days in (_days(source.get(CONVERSATION_DAYS_ENV)), _days(source.get(ORIGINAL_DAYS_ENV)))
             if days is not None]
    return min(named) if named else None


_SWEEP = r"""
  # Job folder retention: old, ended folders of this lane go. It never fails or delays the job.
  try {
    $__sw=[Diagnostics.Stopwatch]::StartNew()
    $__cut=[DateTime]::UtcNow.AddDays(-[double]'@@DAYS@@')
    $__own=[IO.Path]::GetFileName($dir)
    $__live=$null
    foreach($__d in [IO.Directory]::EnumerateDirectories($base,'Padiem-Shell-dsp_*')){
      if($__sw.ElapsedMilliseconds -ge @@BUDGET_MS@@){ break }
      try {
        $__i=[IO.DirectoryInfo]::new($__d)
        if($__i.Name -cnotmatch '^Padiem-Shell-dsp_[0-9a-f]{16,64}$' -or $__i.Name -ceq $__own){ continue }
        if($__i.Attributes -band [IO.FileAttributes]::ReparsePoint){ continue }
        $__e=$__i.GetFileSystemInfos()
        $__plain=$true; $__newest=[DateTime]::MinValue; $__ended=($__e.Count -eq 0); $__rcpt=$null
        if($__e.Count -eq 0){ $__newest=$__i.LastWriteTimeUtc }
        foreach($__f in $__e){
          if($__f.Attributes -band ([IO.FileAttributes]::Directory -bor [IO.FileAttributes]::ReparsePoint -bor [IO.FileAttributes]::ReadOnly)){ $__plain=$false; break }
          if($__f.LastWriteTimeUtc -gt $__newest){ $__newest=$__f.LastWriteTimeUtc }
          if($__f.Name -ceq 'stdout.txt' -or $__f.Name -ceq 'stopped'){ $__ended=$true }
          elseif($__f.Name -ceq 'process.json'){ $__rcpt=$__f.FullName }
        }
        if(-not $__plain -or $__newest -ge $__cut){ continue }
        if($__rcpt){
          if($null -eq $__live){
            $__live=@{}
            foreach($__q in [Diagnostics.Process]::GetProcesses()){
              try { $__live[$__q.Id]=$__q.StartTime.ToFileTimeUtc() } catch { $__live[$__q.Id]=[int64]-1 }
              $__q.Dispose()
            }
          }
          $__r=[IO.File]::ReadAllText($__rcpt) | ConvertFrom-Json
          if([int]$__r.pid -le 0 -or [int64]$__r.created -le 0){ continue }
          $__t=$__live[[int]$__r.pid]
          if($null -ne $__t -and ($__t -eq -1 -or $__t -eq [int64]$__r.created)){ continue }
          $__ended=$true
        }
        if(-not $__ended){ continue }
        # The signs of an ending go last: a folder that is only half removed still says it can be removed.
        foreach($__f in $__e){ if($__f.Name -cnotin 'stdout.txt','stopped','process.json'){ $__f.Delete() } }
        foreach($__f in $__e){ if($__f.Name -cin 'stdout.txt','stopped','process.json'){ $__f.Delete() } }
        $__i.Delete()
      } catch {}
    }
  } catch {}"""


def sweep_script(days: int | None) -> str:
    """The PowerShell the launch script runs after the new job is recorded; empty when no period is named."""
    if days is None:
        return ""
    if type(days) is not int or days < 1:
        raise ValueError("the job folder retention must be a whole number of days")
    return _SWEEP.replace("@@DAYS@@", str(days)).replace("@@BUDGET_MS@@", str(SWEEP_BUDGET_MS))
