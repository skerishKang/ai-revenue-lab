"""Automatic pruning of old connector backup date folders (#110).

Every connector write that replaces or removes an existing item copies the
original into ``<drive>:\\.padiem-backup\\<yyyy-MM-dd>\\`` first. This module
builds the PowerShell fragment that cleans date folders older than the
owner-chosen retention period, at most once per day per backup folder.
"""
from __future__ import annotations

#: The owner-set retention period for backup date folders.
BACKUP_RETENTION_DAYS = 7  # tier-limit-keep: 5 owner-set backup retention period
#: Marker written in the backup root after the day's prune attempt.
BACKUP_PRUNE_MARKER = ".last-prune"
#: Warning prefix for one folder that could not be removed.
BACKUP_PRUNE_FAILED_PREFIX = "PADIEM_BACKUP_PRUNE_FAILED "


def _pc_backup_prune_variables() -> list[str]:
    """Variables the backup step and the account line share."""
    return [
        "$pruneStatus = 'skipped'",
        "$pruneRemoved = 0",
        "$pruneFailed = 0",
    ]


def _pc_backup_prune_fragment() -> str:
    """One-line PowerShell cleanup that never throws into the write step.

    The backup folder is ``$backupDir`` (``<drive>:\\.padiem-backup\\<day>``).
    Its parent is the per-drive backup root. A ``yyyy-MM-dd`` directory whose
    date is at least seven days before today is sent to the Recycle Bin; when
    that fails the directory falls back to permanent removal. Non-date
    entries, files, reparse points, and dates inside the retention window are
    left untouched. The marker limits the attempt to once per calendar day.
    """
    days = BACKUP_RETENTION_DAYS
    marker = BACKUP_PRUNE_MARKER
    prefix = BACKUP_PRUNE_FAILED_PREFIX
    return (
        "try {"
        " $pruneLeaf = [IO.Path]::GetFileName($backupDir.TrimEnd('\\','/'));"
        " $pruneLeafDate = [datetime]::MinValue;"
        " if ($pruneLeaf.Length -eq 10 -and [datetime]::TryParseExact($pruneLeaf,"
        " 'yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture,"
        " [Globalization.DateTimeStyles]::None, [ref]$pruneLeafDate)) {"
        "  $pruneRoot = [IO.Path]::GetDirectoryName($backupDir.TrimEnd('\\','/'));"
        "  if ($pruneRoot -and (Test-Path -LiteralPath $pruneRoot -PathType Container)) {"
        "   $pruneMarker = Join-Path $pruneRoot '" + marker + "';"
        "   $pruneToday = (Get-Date).ToString('yyyy-MM-dd',"
        " [Globalization.CultureInfo]::InvariantCulture);"
        "   $pruneLast = '';"
        "   if (Test-Path -LiteralPath $pruneMarker -PathType Leaf) {"
        "    try { $pruneLast = ([IO.File]::ReadAllText($pruneMarker)).Trim() }"
        "    catch { $pruneLast = '' } };"
        "   if ($pruneLast -ne $pruneToday) {"
        "    try { [IO.File]::WriteAllText($pruneMarker, $pruneToday,"
        " [Text.Encoding]::ASCII) } catch {};"
        "    $pruneCutoff = (Get-Date).Date.AddDays(-" + str(days) + ");"
        "    $pruneStatus = 'ok';"
        "    $pruneBackupFull = [IO.Path]::GetFullPath($backupDir).TrimEnd('\\','/');"
        "    foreach ($pruneDir in @([IO.Directory]::GetDirectories($pruneRoot))) {"
        "     $pruneName = [IO.Path]::GetFileName($pruneDir);"
        "     $pruneDate = [datetime]::MinValue;"
        "     if ($pruneName.Length -ne 10) { continue };"
        "     if (-not [datetime]::TryParseExact($pruneName, 'yyyy-MM-dd',"
        " [Globalization.CultureInfo]::InvariantCulture,"
        " [Globalization.DateTimeStyles]::None, [ref]$pruneDate)) { continue };"
        "     if ($pruneDate.Date -gt $pruneCutoff) { continue };"
        "     if ([string]::Equals([IO.Path]::GetFullPath($pruneDir).TrimEnd('\\','/'),"
        " $pruneBackupFull, [StringComparison]::OrdinalIgnoreCase)) { continue };"
        "     $pruneAttrs = [IO.File]::GetAttributes($pruneDir);"
        "     if (($pruneAttrs -band [IO.FileAttributes]::ReparsePoint) -ne 0)"
        " { continue };"
        "     try {"
        "      Add-Type -AssemblyName Microsoft.VisualBasic -ErrorAction Stop;"
        "      [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory("
        "$pruneDir, 'OnlyErrorDialogs', 'SendToRecycleBin');"
        "      $pruneRemoved += 1"
        "     } catch {"
        "      try { [IO.Directory]::Delete($pruneDir, $true); $pruneRemoved += 1 }"
        "      catch { $pruneFailed += 1;"
        " Write-Warning ('" + prefix + "' + $_.Exception.Message) }"
        "     }"
        "    };"
        "    if ($pruneFailed -gt 0) { $pruneStatus = 'partial' }"
        "   } else { $pruneStatus = 'not_due' }"
        "  }"
        " }"
        "} catch { $pruneStatus = 'failed'; $pruneFailed += 1;"
        " Write-Warning ('" + prefix + "' + $_.Exception.Message) }"
    )


def _pc_backup_prune_account_statement() -> str:
    """Account field recording that day's cleanup outcome without failing it."""
    return (
        "$account['backup_prune'] = [ordered]@{status=$pruneStatus; "
        "removed=$pruneRemoved; failed=$pruneFailed}"
    )


__all__ = [
    "BACKUP_PRUNE_FAILED_PREFIX",
    "BACKUP_PRUNE_MARKER",
    "BACKUP_RETENTION_DAYS",
    "_pc_backup_prune_account_statement",
    "_pc_backup_prune_fragment",
    "_pc_backup_prune_variables",
]
