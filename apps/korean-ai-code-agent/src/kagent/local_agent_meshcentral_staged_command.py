"""A command too large for one console argument is delivered in pieces (#9395).

The wrapped command is one ``--run`` argument of the official client on the Oracle host, and a
Linux argument cannot exceed 131,072 bytes (``MAX_ARG_STRLEN``). Oversize commands go to the PC as
Base64 pieces, are checked against their SHA-256, and run from memory in the caller's own scope.
Browser pieces also have to fit the Windows console line limit. The product adds no size cap.
"""
from __future__ import annotations

import base64
import hashlib
import re
import secrets
import sys
import time
from typing import Any, Callable

from .local_agent_mesh_console_minute import console_exchange

#: Base64 characters per round trip. Far below the 131,072-byte argument ceiling, so the PC script
#: around a piece and the reply envelope always fit (measured: 120 KB of text reaches the console).
#: Measured with the real command wrapper (dispatch marker included): a piece of N characters makes an
#: argument of N + 3,262 bytes, so 120,000 leaves about 7.8 KB of room under the 131,072-byte OS argument.
STAGE_PIECE_CHARS = 120_000  # tier-limit-keep: 4 one piece plus its wrapper must fit one 131,072-byte OS argument
STAGE_OK = "PADIEM_STAGE_OK:"
STAGE_ERROR = "PADIEM_STAGE_ERROR:"
_CLEANUP_OK = re.compile(STAGE_OK.encode("ascii") + rb"(removed|absent)(?:\r?\n)?")
#: What the PC-side result says when nothing could be run; the executor puts it in the body.
NOT_EXECUTED_PREFIX = "PADIEM_COMMAND_NOT_EXECUTED="

_PATH = "[IO.Path]::Combine([IO.Path]::GetTempPath(),'padiem-stage-{token}.b64')"

# No TEMP or install-folder fallback and no redirected LocalAppData. Both an ordinary user and
# SYSTEM use their own provisioned profile's LocalAppData on the Windows volume, or fail closed.
_BROWSER_BASE = (
    "$base=[Environment]::GetFolderPath('LocalApplicationData');"
    "if($base -ine ([Environment]::GetFolderPath('UserProfile')+'\\AppData\\Local')){throw};"
)

# Check top-down: a safe child DACL doesn't prevent its parent granting FILE_DELETE_CHILD.
# OS-owned profile ancestors can be controlled by SYSTEM, Administrators or TrustedInstaller
# (all already fully trusted on the PC); private directories/files permit only the current SID.
# OWNER RIGHTS names the already-checked owner, not another principal.
# Ignore inherit-only ACEs, as each child is checked in turn or created with a protected DACL.
# Mask: generic all/write, DELETE, WRITE_DAC/OWNER/ATTRIBUTES/EA, DELETE_CHILD and ADD_FILE.
# Deny ADD_SUBDIRECTORY too, except on the volume root (Windows grants it to AU on C:\).
_BROWSER_POLICY = (
    "$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value;"
    "$trusted=@($sid,'S-1-5-18','S-1-5-32-544',"
    "'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464');"
    "function pstAttr($p){try{[IO.File]::GetAttributes($p)}"
    "catch [IO.FileNotFoundException],[IO.DirectoryNotFoundException]{}};"
    "function pstAcl($p,$dir,$private){"
    "if(([int](pstAttr $p) -band 1040) -ne $dir){throw};"
    "$a=if($dir){[IO.Directory]::GetAccessControl($p,'Owner,Access')}else{"
    "[IO.File]::GetAccessControl($p,'Owner,Access')};"
    "$s=[Security.AccessControl.RawSecurityDescriptor]::new($a.GetSecurityDescriptorBinaryForm(),0);"
    "$r=$s.DiscretionaryAcl;if($null -eq $r){throw};"
    "if($private){if($s.Owner.Value -ne $sid -or -not ([int]$s.ControlFlags -band 4096) -or "
    "$r.Count -ne 1 -or [int]$r[0].AceType -ne 0 -or [int]$r[0].AceFlags -ne 0 -or "
    "$r[0].AccessMask -ne 2032127 -or $r[0].SecurityIdentifier.Value -ne $sid){throw};return};"
    "if($s.Owner.Value -notin $trusted){throw};"
    "$mask=0x500D0156;if($p -ieq $drive){$mask=0x500D0152};"
    "foreach($ace in $r){if([int]$ace.AceType -notin 0,1){throw};"
    "if([int]$ace.AceType -eq 0 -and -not ([int]$ace.AceFlags -band 8) -and "
    "($ace.AccessMask -band $mask) -and $ace.SecurityIdentifier.Value -notin $trusted -and "
    "$ace.SecurityIdentifier.Value -ne 'S-1-3-4'){throw}}};"
    "function pstAncestors($q){if($q.Parent){pstAncestors $q.Parent};pstAcl $q.FullName 16 $false};"
    "if($base -notmatch '^[a-z]:\\\\[^:]+$' -or [IO.Path]::GetFullPath($base) -ine $base){throw};"
    "$drive=[IO.Path]::GetPathRoot($base);"
    "if($drive -ine [IO.Path]::GetPathRoot([Environment]::GetFolderPath('Windows'))){throw};"
    "$v=[IO.DriveInfo]::new($drive);if($v.DriveType -ne 'Fixed' -or $v.DriveFormat -ne 'NTFS'){throw};"
    "pstAncestors ([IO.DirectoryInfo]$base);"
)

_BROWSER_PATH = "$d+('\\{0:D10}.b64' -f $i)"
_BROWSER_SDDL = "$acl.SetSecurityDescriptorSddlForm('O:'+$sid+'D:P(A;;FA;;;'+$sid+')');"
_BROWSER_CREATE = (
    "$acl=[Security.AccessControl.FileSecurity]::new();" + _BROWSER_SDDL
    + "$f=[IO.FileStream]::new($p,'CreateNew','WriteData','None',4096,'None',$acl);"
)


def _browser_scope(token: str) -> str:
    # Hashing the secret keeps the creation seal out of the directory name. A stale directory,
    # even one with our exact ACL, is never sufficient proof for a cleanup attempt.
    name = hashlib.sha256(token.encode("ascii")).hexdigest()[:32]  # tier-limit-keep: 1 128-bit scope identity
    return (_BROWSER_BASE + _BROWSER_POLICY + f"$d=$base+'\\padiem-stage-{name}';$seal=$d+'\\owner-{token}';")


# All piece I/O and final removal take the same exclusive read lock on the seal. Permit only
# delete-sharing so the lock holder can unlink the seal before releasing it and closing the scope.
# An upload delivered late cannot reopen an unsealed or removed directory.
_BROWSER_LOCK = (
    "pstAcl $d 16 $true;pstAcl $seal 0 $true;$lock=[IO.File]::Open($seal,'Open','Read','Delete');"
)
# Only this account can insert entries under the sealed scope, and the uploader uses CreateNew.
# Validate each ordinary data entry before opening it; read/unlink on the same exclusive handle.
_BROWSER_PIECE_OPEN = (
    "pstAcl $p 0 $true;$r=[IO.FileStream]::new($p,[IO.FileMode]::Open,[IO.FileAccess]::Read,"
    "[IO.FileShare]::None,4096,[IO.FileOptions]::DeleteOnClose);"
)
_BROWSER_CLOSE = "[IO.File]::Delete($seal)}finally{$lock.Dispose()};[IO.Directory]::Delete($d);"


def _browser_prepare(token: str) -> str:
    return (
        "$ErrorActionPreference='Stop';try{" + _browser_scope(token)
        + "if($null -ne (pstAttr $d)){throw};$acl=[Security.AccessControl.DirectorySecurity]::new();"
        + _BROWSER_SDDL + "$null=[IO.Directory]::CreateDirectory($d,$acl);pstAcl $d 16 $true;"
        # CreateDirectory can return an existing directory. Don't seal a preexisting namespace;
        # only the principals trusted by the already-verified base can race its creation.
        # A failure before sealing can leave an empty scope, but no upload has been sent yet.
        "if([IO.Directory]::GetFileSystemEntries($d).Length){throw};$p=$seal;" + _BROWSER_CREATE
        + "$f.Dispose();pstAcl $seal 0 $true;'" + STAGE_OK + "scope'}catch{'" + STAGE_ERROR + "scope'}"
    )


def _browser_put(token: str, index: int, piece: str, offset: int) -> str:
    return (
        "$ErrorActionPreference='Stop';try{" + _browser_scope(token) + _BROWSER_LOCK
        + f"try{{$i={index};$p={_BROWSER_PATH};" + _BROWSER_CREATE
        + "try{$x=[Text.Encoding]::ASCII.GetBytes('" + piece + "');$f.Write($x,0,$x.Length)}finally{$f.Dispose()};"
        "pstAcl $p 0 $true}finally{$lock.Dispose()};'" + STAGE_OK + str(offset + len(piece))
        + "'}catch{'" + STAGE_ERROR + "write'}"
    )


def _browser_remove(token: str, count: int) -> str:
    return (
        "$ErrorActionPreference='Stop';try{" + _browser_scope(token)
        + "if($null -eq (pstAttr $d)){$global:LASTEXITCODE=0;'" + STAGE_OK + "absent';return};" + _BROWSER_LOCK
        + f"try{{$failed=$false;for($i=0;$i -lt {count};$i++){{$p={_BROWSER_PATH};"
        "try{if($null -ne (pstAttr $p)){" + _BROWSER_PIECE_OPEN + "$r.Dispose()}}catch{$failed=$true}};"
        "if($failed -or [IO.Directory]::GetFileSystemEntries($d).Length -ne 1){throw};"
        + _BROWSER_CLOSE + "$global:LASTEXITCODE=0;'" + STAGE_OK + "removed'}catch{'" + STAGE_ERROR + "cleanup'}"
    )


class StagedDeliveryFailed(Exception):
    """A round trip did not confirm its piece; ``code`` names why, never any content."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def new_token() -> str:
    return secrets.token_hex(8)


def pieces(command: str, *, piece_chars: int | None = None) -> tuple[list[str], str]:
    raw = command.encode("utf-8")
    encoded = base64.b64encode(raw).decode("ascii")
    size = STAGE_PIECE_CHARS if piece_chars is None else min(STAGE_PIECE_CHARS, piece_chars)
    return [encoded[i:i + size] for i in range(0, len(encoded), size)], hashlib.sha256(raw).hexdigest()


def append_script(token: str, offset: int, piece: str) -> str:
    """One round: append a piece, only when the file already holds exactly ``offset`` characters."""
    return (
        "$ErrorActionPreference='Stop'; $p=" + _PATH.format(token=token) + "; $have=0; "
        "if(Test-Path -LiteralPath $p){$have=(Get-Item -LiteralPath $p).Length}; "
        "if($have -ne " + str(offset) + "){'" + STAGE_ERROR + "offset'} else { "
        "[IO.File]::AppendAllText($p,'" + piece + "',[Text.Encoding]::ASCII); "
        "'" + STAGE_OK + str(offset + len(piece)) + "' }"
    )


_HASH_BUFFER = ("$h=([BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($b))"
                ".Replace('-','')).ToLower(); ")
_RUN_BUFFER = ". ([scriptblock]::Create([Text.Encoding]::UTF8.GetString($b)))"


def _digest_condition(sha256: str, comparison: str) -> str:
    return f"if($h -{comparison} '{sha256}')"


def _browser_loader(token: str, count: int, stride: int, total_chars: int, raw_size: int, sha256: str) -> str:
    return (
        "$oldEa=$ErrorActionPreference;$ErrorActionPreference='Stop';$e='incomplete';try{"
        + _browser_scope(token) + _BROWSER_LOCK
        + f"try{{$s=[Text.StringBuilder]::new();for($i=0;$i -lt {count};$i++){{$p={_BROWSER_PATH};"
        + _BROWSER_PIECE_OPEN
        + f"try{{$x=[IO.BinaryReader]::new($r).ReadBytes({stride + 1});if($x.Length -gt {stride}){{throw}};"
        "$null=$s.Append([Text.Encoding]::ASCII.GetString($x))}finally{$r.Dispose()}};"
        "if([IO.Directory]::GetFileSystemEntries($d).Length -ne 1){throw};" + _BROWSER_CLOSE
        + f"if($s.Length -ne {total_chars}){{throw}};"
        "$e='base64';$b=[Convert]::FromBase64String($s.ToString());"
        + f"$e='incomplete';if($b.Length -ne {raw_size}){{throw}};" + _HASH_BUFFER
        + "$e='digest';" + _digest_condition(sha256, "eq")
        + "{$e=$null}}catch{}finally{$ErrorActionPreference=$oldEa};"
        "if($e){'" + STAGE_ERROR + "'+$e;$global:LASTEXITCODE=1;return};" + _RUN_BUFFER
    )


def loader_script(token: str, total_chars: int, sha256: str) -> str:
    """The command that is finally run: join, verify, remove the file, then run the text."""
    return (
        "$ErrorActionPreference='Stop'; $p=" + _PATH.format(token=token) + "; "
        "if(-not (Test-Path -LiteralPath $p) -or (Get-Item -LiteralPath $p).Length -ne "
        + str(total_chars) + "){'" + STAGE_ERROR + "incomplete'} else { "
        "$b=[Convert]::FromBase64String([IO.File]::ReadAllText($p,[Text.Encoding]::ASCII)); "
        "Remove-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue; " + _HASH_BUFFER
        + _digest_condition(sha256, "ne") + "{'" + STAGE_ERROR + "digest'} else { " + _RUN_BUFFER + " } }"
    )


def remove_script(token: str) -> str:
    return ("Remove-Item -LiteralPath (" + _PATH.format(token=token)
            + ") -Force -ErrorAction SilentlyContinue; '" + STAGE_OK + "removed'")


def _presend_stopped(cancelled: Callable[[], bool] | None, *, strict: bool) -> bool:
    """Whether a confirmed stop forbids the next round (#105).

    ``strict`` is the browser lane: only a confirmed bool answer decides there.
    A query that raised, timed out or returned something else is not "not
    cancelled" - it refuses the delivery with its own code before any byte of
    the command is sent. The ordinary lane keeps its former reading: an
    unreadable answer is not an owner's stop.
    """
    if cancelled is None:
        if strict:
            raise StagedDeliveryFailed("cancel_query_unconfirmed")
        return False
    try:
        answer = cancelled()
    except Exception as exc:
        if strict:
            raise StagedDeliveryFailed("cancel_query_unconfirmed") from exc
        return False
    if strict and answer is not True and answer is not False:
        raise StagedDeliveryFailed("cancel_query_unconfirmed")
    return answer is True


def stage_command(run_round: Callable[[str], Any], command: str, *,
                  cancelled: Callable[[], bool] | None = None,
                  piece_chars: int | None = None, browser_cleanup: Callable[[str], Any] | None = None) -> tuple[str, str]:
    """Send every piece with ``run_round(script) -> outcome``; return the loader and its token.

    A round counts only when the PC printed the matching ``PADIEM_STAGE_OK`` line. On failure we
    attempt cleanup and raise ``StagedDeliveryFailed`` with a closed code. Disconnection can lose
    both acknowledgements; browser cleanup reports separately whether removal was confirmed.
    """
    browser = browser_cleanup is not None
    token = secrets.token_urlsafe(16) if browser else new_token()
    parts, digest = pieces(command, piece_chars=piece_chars)
    offset, confirmed = 0, 0
    attempted = None
    scope_confirmed = False

    def clean():
        if browser_cleanup is not None:
            if attempted is not None:
                _cleanup_browser(browser_cleanup, token, attempted, scope_confirmed=scope_confirmed)
        else:
            _quiet(run_round, remove_script(token))

    try:
        if browser:
            if _presend_stopped(cancelled, strict=True):
                raise StagedDeliveryFailed("cancelled")
            attempted = 0
            prepared = run_round(_browser_prepare(token))
            if getattr(prepared, "termination", None) not in ("exited", "no_exit_code") or \
                    bytes(getattr(prepared, "output", b"") or b"").strip() != (STAGE_OK + "scope").encode("ascii"):
                raise StagedDeliveryFailed("piece_unconfirmed")
            scope_confirmed = True
        for index, part in enumerate(parts):
            if _presend_stopped(cancelled, strict=browser):
                raise StagedDeliveryFailed("cancelled")
            if browser:
                attempted = index + 1  # The PC can write the bytes without returning its acknowledgement.
            outcome = run_round(_browser_put(token, index, part, offset) if browser else append_script(token, offset, part))
            offset += len(part)
            output = getattr(outcome, "output", b"")
            ack = (STAGE_OK + str(offset)).encode("ascii")
            if getattr(outcome, "termination", None) not in ("exited", "no_exit_code") or \
                    (bytes(output or b"").strip() != ack if browser else ack not in bytes(output or b"")):
                raise StagedDeliveryFailed("piece_unconfirmed")
            confirmed += 1
        if browser and _presend_stopped(cancelled, strict=True):
            raise StagedDeliveryFailed("cancelled")
    except StagedDeliveryFailed:
        clean()
        raise
    except Exception:
        clean()
        raise StagedDeliveryFailed("round_failed") from None
    if browser:
        return _browser_loader(token, confirmed, len(parts[0]) if parts else 0, offset,
                               len(command.encode("utf-8")), digest), token
    return loader_script(token, offset, digest), token


def _quiet(run_round: Callable[[str], Any], script: str) -> None:
    try:
        run_round(script)
    except Exception:
        pass


def _cleanup_browser(run_round: Callable[[str], Any], token: str, count: int, *, scope_confirmed: bool) -> None:
    script = _browser_remove(token, count)
    status = "unknown"
    for retry in (False, True):
        if retry:
            # A dropped/refused round can return immediately while the uploader still owns
            # the console or seal. Give it one console read slice before trying the same lock.
            time.sleep(1)  # tier-limit-keep: 4 pace one recovery exchange against a still-held console
        try:
            outcome = run_round(script)  # The port accepts only this round's tagged envelope.
            if outcome.termination != "exited" or outcome.exit_code != 0:
                continue
            ack = _CLEANUP_OK.fullmatch(outcome.output)
            # Before a setup ACK, absence can precede a still-in-flight creation. Uploads
            # themselves cannot recreate a scope: they must acquire its existing seal.
            if ack is not None and (ack[1] == b"removed" or scope_confirmed):
                status = "confirmed"
                break
        except Exception:
            pass
    try:
        print(f"oracle-mesh-browser-cleanup cleanup={status}", file=sys.stderr, flush=True)
    except Exception:
        pass


def refusal_body(exc: BaseException) -> bytes:
    """The body of a ``not_executed`` outcome: the cause when it is one of ours, else empty."""
    code = getattr(exc, "stage_code", None)
    if isinstance(code, str) and code.isascii() and code.replace("_", "").isalnum():
        return (NOT_EXECUTED_PREFIX + code + "\n").encode("ascii")
    return b""


_COMMON = ("node_ref", "timeout_seconds", "cancel_probe", "keep_dispatch_ids", "line_guard")
_REST = ("phase_observer", "dispatch_id", "session_lane", "line_probe", "deliver_as_file",
         "console_chunk_chars", "dispatch_expires_at", "silent_cap_seconds", "reap_idle_on_timeout")


STAGE_JOURNAL_MARKER = "oracle-mesh-stage"
_DISPATCH = re.compile(r"dsp_[0-9a-f]{32}")


def _journal_stage(args, body: str, count: int) -> None:
    """One line before the pieces go out: how many, how big the command is, which dispatch.
    Never the command text, the path or the content (#9400)."""
    try:
        dispatch = args.get("dispatch_id")
        shown = dispatch if isinstance(dispatch, str) and _DISPATCH.fullmatch(dispatch) else "-"
        print(f"{STAGE_JOURNAL_MARKER} pieces={count} command_bytes={len(body.encode('utf-8'))}"
              f" dispatch_id={shown}", file=sys.stderr, flush=True)
    except Exception:
        pass


def run_staged(port, body, args):
    """Deliver an oversize command in pieces, then run it as the caller's own command (#9395).

    ``args`` is the caller's run_command arguments as the port received them. Every piece and the
    loader is a console exchange of its own, wrapped in console_exchange so the minute line counts it.
    """
    from .local_agent_meshcentral_command_port import CONSOLE_CHUNK_CHARS, MeshCentralCommandRefused

    common = {name: args[name] for name in _COMMON}
    browser_job_required = args.get("browser_job_required") is True
    # Browser piece plus its short console wrapper must fit the Windows line limit.
    piece_chars = 4 * CONSOLE_CHUNK_CHARS if browser_job_required else None
    count = len(pieces(body, piece_chars=piece_chars)[0])
    _journal_stage(args, body, count)

    def one_round(script: str):
        with console_exchange("start", common["node_ref"]):
            if browser_job_required:
                return port.run_command(**common, command=script, stage_oversize=False, browser_stage_round=True)
            return port.run_command(**common, command=script, stage_oversize=False)

    def cleanup_round(script: str):
        from .local_agent_meshcentral_detached import STATUS_EXCHANGE_TIMEOUT_SECONDS

        with console_exchange("start", common["node_ref"]):
            return port.run_command(**{**common, "cancel_probe": None, "timeout_seconds": STATUS_EXCHANGE_TIMEOUT_SECONDS},
                                    command=script, stage_oversize=False, browser_stage_round=True,
                                    reap_idle_on_timeout=False)

    try:
        loader, token = stage_command(one_round, body, cancelled=common["cancel_probe"], piece_chars=piece_chars,
                                      browser_cleanup=cleanup_round if browser_job_required else None)
    except StagedDeliveryFailed as exc:
        refused = MeshCentralCommandRefused("the command could not be delivered in pieces")
        refused.stage_code = "stage_" + exc.code
        raise refused from None
    loader_kwargs = {name: args[name] for name in _REST}
    if browser_job_required:
        loader_kwargs.update(browser_job_required=True, deliver_as_file=False)
        loader_kwargs["session_lane"] = False  # Same PC account/queue as the ACL-bound uploads.
    try:
        with console_exchange("start", common["node_ref"]):
            outcome = port.run_command(**common, command=loader, stage_oversize=False, **loader_kwargs)
    except Exception:
        if browser_job_required:
            _cleanup_browser(cleanup_round, token, count, scope_confirmed=True)
        raise
    if browser_job_required and (
            outcome.termination not in ("exited", "no_exit_code")
            or (outcome.exit_code == 1 and (outcome.output.startswith(STAGE_ERROR.encode("ascii"))
                or outcome.output == b'{"ok":false,"code":"browser_job_unavailable"}'))):
        _cleanup_browser(cleanup_round, token, count, scope_confirmed=True)
    return outcome
