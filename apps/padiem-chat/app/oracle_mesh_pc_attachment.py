"""Chunked chat-attachment writes to a paired PC (#109).

The server builds every PowerShell step itself. The attachment travels in raw
chunks: each chunk appends to a transfer-private temporary file beside the
target only when the file still has the expected offset, and the final commit
checks the completed temporary file's SHA-256 and length before it backs up
and replaces the target. A mismatch removes only the temporary file.

One chunk carries 64 KiB of raw bytes. Its Base64 payload is larger than one
Windows console stdin line, so the existing dispatch-file delivery (PR #10121)
delivers the wrapped single-line script as short lines to ``-File``. Keeping
the script single-line and compact keeps the re-encoded dispatch under the OS
single-argument ceiling as well.
"""
from __future__ import annotations

import base64
import secrets

from padiem_ai_core.powershell_literal import ps_literal

from .oracle_mesh_pc_write import (
    PC_WRITE_ACCOUNT_PREFIX,
    _pc_ps_literal,
    _pc_write_backup_fragments,
    _pc_write_input_statements,
    _pc_write_record_statements,
    _pc_write_scope_guard,
)

#: Raw bytes carried by one chunk command. This is a transport piece size,
#: not a file-size ceiling: the total size stays bounded by the existing
#: ``max_upload_bytes`` and ``meta.size_bytes``.
ATTACHMENT_CHUNK_BYTES = 64 * 1024  # tier-limit-keep: 3 one chunk piece fits the console dispatch-file window
#: Suffix of the transfer-private temporary file, followed by its random token.
PC_ATTACHMENT_TEMP_PREFIX = ".padiem-write-"


def new_attachment_transfer_token() -> str:
    """A fresh lowercase identifier for one transfer's temporary file."""
    return secrets.token_hex(8)


def attachment_temp_path(target: str, token: str) -> str:
    return target + PC_ATTACHMENT_TEMP_PREFIX + token


def _chunk_record_statements() -> list[str]:
    """One compact account line for a chunk, naming no path or content."""
    return [
        "$account = [ordered]@{ok=$ok; op='attachment_chunk'; reason=$reason; "
        "offset=$offset; bytes=$bytes}",
        "$json = ConvertTo-Json -InputObject $account -Compress",
        "$encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))",
        "Write-Output ('" + PC_WRITE_ACCOUNT_PREFIX + "' + $encoded)",
    ]


def attachment_chunk_command(
    *, root: str, target: str, backup_dir: str, token: str,
    offset: int, chunk_b64: str,
) -> str:
    """Build one one-line PowerShell command that appends a chunk to the temp file.

    ``offset`` is the exact byte length the temporary file must already hold.
    A missing or already-complete transfer answers ``attachment_offset`` and
    changes nothing, so out-of-order or duplicate delivery cannot corrupt it.
    The same scope guard as ``pc_write`` runs before the temporary path is
    touched, so a reparse-point shortcut never carries a chunk outside the
    granted root.
    """
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValueError("attachment chunk offset must be a non-negative integer")
    statements = _pc_write_input_statements(
        op="write",
        target=target,
        backup_dir=backup_dir,
    )
    statements.extend([
        "$offset = " + str(offset),
        "$temp = $target + " + _pc_ps_literal(PC_ATTACHMENT_TEMP_PREFIX + token),
        "$chunk = [Convert]::FromBase64String(" + ps_literal(chunk_b64) + ")",
    ])
    link_refusal = _pc_write_scope_guard(statements, root=root)
    body = (
        "try {"
        " if (Test-Path -LiteralPath $target -PathType Container)"
        " { $reason = 'target_is_directory'; throw 'padiem target is directory' };"
        " if (-not (Test-Path -LiteralPath ([IO.Path]::GetDirectoryName($target)) -PathType Container))"
        " { $reason = 'parent_missing'; throw 'padiem parent missing' };"
        " if (Test-Path -LiteralPath $temp -PathType Leaf)"
        " { $have = [int64](Get-Item -LiteralPath $temp -Force).Length } else { $have = 0 };"
        " if ($have -ne $offset)"
        " { $reason = 'attachment_offset'; throw 'padiem attachment offset' };"
        " $stream = [IO.File]::Open($temp, [IO.FileMode]::Append, [IO.FileAccess]::Write, [IO.FileShare]::None);"
        " try { $stream.Write($chunk, 0, $chunk.Length); $stream.Flush() } finally { $stream.Dispose() };"
        " $bytes = $chunk.Length; $ok = $true; $reason = $null"
        " } catch { if ($reason -eq 'failed') { $reason = 'path_invalid' } }"
    )
    statements.append(
        "if ($guardHit) { $reason = " + _pc_ps_literal(link_refusal) + " } else { " + body + " }"
    )
    statements.extend(_chunk_record_statements())
    return "; ".join(statements)


def attachment_commit_command(
    *, root: str, target: str, backup_dir: str, relative: str, token: str,
    expected_bytes: int, expected_sha256: str, no_overwrite: bool = False,
) -> str:
    """Build the final command: verify temp, back up target, swap atomically.

    The PC hashes the assembled temporary file with ``Get-FileHash -Algorithm
    SHA256`` and compares both its length and digest with the expected values.
    Only an exact match reaches the backup and ``Move-Item -Force`` replace.
    With ``no_overwrite`` an existing target is refused as ``target_exists`` and
    stays unchanged. A mismatch (or any failure before the move) removes the
    temporary file and leaves the target untouched. The target's own digest and
    length are then observed into the account line so the server can compare
    them again.
    """
    expected_sha256 = str(expected_sha256).lower()
    if (len(expected_sha256) != 64
            or any(ch not in "0123456789abcdef" for ch in expected_sha256)):
        raise ValueError("attachment expected digest must be a SHA-256 hex digest")
    backup_step, _ = _pc_write_backup_fragments(relative=relative)
    statements = _pc_write_input_statements(
        op="write",
        target=target,
        backup_dir=backup_dir,
    )
    statements.extend([
        "$temp = $target + " + _pc_ps_literal(PC_ATTACHMENT_TEMP_PREFIX + token),
        "$expectedBytes = " + str(int(expected_bytes)),
        "$expectedSha = '" + expected_sha256 + "'",
    ])
    link_refusal = _pc_write_scope_guard(statements, root=root)
    body = (
        "try {"
        " if (Test-Path -LiteralPath $target -PathType Container)"
        " { $reason = 'target_is_directory'; throw 'padiem target is directory' };"
        " if (-not (Test-Path -LiteralPath ([IO.Path]::GetDirectoryName($target)) -PathType Container))"
        " { $reason = 'parent_missing'; throw 'padiem parent missing' };"
        " if (-not (Test-Path -LiteralPath $temp -PathType Leaf))"
        " { $reason = 'attachment_missing'; throw 'padiem attachment missing' };"
        " $tempItem = Get-Item -LiteralPath $temp -Force;"
        " $tempBytes = [int64]$tempItem.Length;"
        " $tempHash = (Get-FileHash -LiteralPath $temp -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant();"
        " if ($tempBytes -ne $expectedBytes -or $tempHash -ne $expectedSha)"
        " { $reason = 'attachment_verify_failed'; throw 'padiem attachment verify failed' };"
        + (" if (Test-Path -LiteralPath $target -PathType Leaf)"
           " { $reason = 'target_exists'; throw 'padiem target exists' };" if no_overwrite else
           " if (Test-Path -LiteralPath $target -PathType Leaf)"
           " { $source_to_keep = $target; " + backup_step + " };")
        + " Move-Item -LiteralPath $temp -Destination $target -Force;"
        " $bytes = $expectedBytes; $ok = $true; $reason = $null"
        " } catch { if ($reason -eq 'failed') { $reason = 'path_invalid' };"
        " if ($temp -and (Test-Path -LiteralPath $temp -ErrorAction SilentlyContinue))"
        " { Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue } }"
    )
    _pc_write_record_statements(
        statements, body=body, link_refusal=link_refusal, append=False, edit=False,
    )
    return "; ".join(statements)


def attachment_chunks_at(data: bytes) -> list[tuple[int, bytes]]:
    """Split raw bytes into ``(offset, chunk)`` pairs of at most one chunk each."""
    return [
        (offset, data[offset:offset + ATTACHMENT_CHUNK_BYTES])
        for offset in range(0, len(data), ATTACHMENT_CHUNK_BYTES)
    ]


def chunk_base64(chunk: bytes) -> str:
    return base64.b64encode(chunk).decode("ascii")
