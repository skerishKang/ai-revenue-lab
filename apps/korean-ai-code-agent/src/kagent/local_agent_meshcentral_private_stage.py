"""Per-account private staging scopes for PowerShell file delivery.

The shared temporary folder is writable by other local accounts.  A staged
file therefore lives under the executing account's LocalApplicationData in a
directory whose protected DACL grants only that account, and every entry is
checked top-down before it is trusted.  Browser staging and the dispatch file
lane both build their PowerShell from this module.

One PC may be shared by more than one local account of the same person, and that
other account then carries the profile's own rights.  ``PADIEM_MESH_TRUSTED_ACCOUNTS``
names those accounts per PC: comma separated ``<node_ref>=<SID>`` entries, where
``node_ref`` is the MeshCentral node id the command is sent to (the command port's
``--id``).  A command trusts only the entries of the PC it addresses, so an account
named for one PC never joins another PC's policy.  A bare ``<SID>`` (the first format)
still counts on every PC and is reported once, by position, so a node id can be added.
The setting is read on the server, so an account name (which could only resolve on the
server) and any SID outside the user-account shape - a well-known group such as Everyone,
Authenticated Users or Users, or a built-in account below RID 1000 - is ignored, and so
is a node id outside the canonical PC identity grammar (#5172: the bare id or the composed
``node/<domain>/<id>``, the forms a pairing link and so a dispatch's ``node_ref`` can
carry).  Without it nothing changes,
and no other check is loosened: a permission of an account not named there is refused
exactly as before (#10020).
"""
from __future__ import annotations

import hashlib
import os
import re
import sys
import threading

from padiem_ai_core.pc_device_identity import is_pc_device_id

#: The deployment setting naming the same person's other local accounts per PC: comma
#: separated ``<node_ref>=<SID>``. A bare ``<SID>`` is the first format and counts on
#: every PC. Empty or absent keeps the check exactly as it was.
TRUSTED_ACCOUNTS_ENV = "PADIEM_MESH_TRUSTED_ACCOUNTS"
#: The one SID shape a trusted entry may have: a local or domain user account,
#: S-1-5-21-<three sub-authorities>-<RID>. Well-known and built-in group SIDs (Everyone,
#: Authenticated Users, Users ...) never have it. A group an administrator created later
#: does have it and cannot be told apart here, so the setting must name accounts only.
#: ASCII digits only, so a full-width or Arabic-Indic digit is never read as a number.
#: Only text of this shape reaches the policy.
_USER_SID_TEXT = re.compile(r"S-1-5-21-\d+-\d+-\d+-(\d+)", re.ASCII)
#: RIDs below this are a machine's or domain's built-in accounts and groups
#: (500 Administrator, 501 Guest, 513 Domain Users ...); ordinary accounts start here.
_FIRST_ORDINARY_RID = 1000

# No TEMP or install-folder fallback and no redirected LocalAppData. Both an ordinary user and
# SYSTEM use their own provisioned profile's LocalAppData on the Windows volume, or fail closed.
PRIVATE_BASE = (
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
# The principals every PC already trusts; the executing account is added by the script itself.
# A configured trusted account joins this list by SID only (#10020).
_ALWAYS_TRUSTED = (
    "$trusted=@($sid,'S-1-5-18','S-1-5-32-544',"
    "'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464'"
)
_POLICY_OPEN = "$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value;"
_POLICY_BODY = (
    ");"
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
#: The policy with no account trusted beyond the executing one and the OS principals.
PRIVATE_POLICY = _POLICY_OPEN + _ALWAYS_TRUSTED + _POLICY_BODY


def _ordinary_user_sid(text) -> bool:
    """Whether one entry is a user-account SID a deployment may trust (RID 1000 or above)."""
    if not isinstance(text, str):
        return False
    match = _USER_SID_TEXT.fullmatch(text)
    return match is not None and int(match.group(1)) >= _FIRST_ORDINARY_RID


def private_policy(trusted_sids: tuple[str, ...] = ()) -> str:
    """The one private-scope policy; named SIDs join the principals already trusted.

    Only an ordinary user-account SID is embedded: any other text is dropped here as
    well, so nothing can reach the PowerShell from a caller that did not check it
    first. With no entry the text is exactly ``PRIVATE_POLICY``.
    """
    extra = "".join(",'" + sid + "'" for sid in trusted_sids if _ordinary_user_sid(sid))
    return _POLICY_OPEN + _ALWAYS_TRUSTED + extra + _POLICY_BODY


def _log_ignored(position: int) -> None:
    """Log one entry that could not be read, by its position: the value itself is never written."""
    try:
        print(f"oracle-mesh-private-stage trusted_account_ignored position={position}",
              file=sys.stderr, flush=True)
    except Exception:
        pass


_LEGACY_LOCK = threading.Lock()
_legacy_reported = False


def _log_legacy(positions: list[int]) -> None:
    """Report the entries without a node id once per process, by position: never a value."""
    global _legacy_reported
    with _LEGACY_LOCK:
        if _legacy_reported:
            return
        _legacy_reported = True
    try:
        shown = ",".join(str(position) for position in positions)
        print(f"oracle-mesh-private-stage trusted_account_legacy_format positions={shown}"
              " fix=prefix_node_id", file=sys.stderr, flush=True)
    except Exception:
        pass


def trusted_accounts(environ=None, node_ref=None) -> tuple[str, ...]:
    """The SIDs trusted on the PC ``node_ref`` names, in order, without repeats.

    ``node_ref`` is the node id the command goes to; the command port sends it stripped
    as ``--id``, so it is compared stripped. A ``<node_ref>=<SID>`` entry counts only
    when its node id is exactly that one, and without a node id none does. A bare
    ``<SID>`` counts on every PC and is reported once. Only ordinary user-account SIDs
    and node ids of the canonical PC identity grammar are read. Any other entry - an
    account name, a group or well-known SID, a built-in account below RID 1000, a node
    id with any other character - is ignored, and only its position is logged.
    """
    source = os.environ if environ is None else environ
    raw = source.get(TRUSTED_ACCOUNTS_ENV, "")
    target = node_ref.strip() if isinstance(node_ref, str) else ""
    resolved: list[str] = []
    legacy: list[int] = []
    for position, item in enumerate(str(raw or "").split(",")):
        entry = item.strip()
        if not entry:
            continue
        device, separator, sid = (part.strip() for part in entry.rpartition("="))
        if not _ordinary_user_sid(sid) or (separator and not is_pc_device_id(device)):
            _log_ignored(position)
            continue
        if not separator:
            legacy.append(position)
        elif device != target:
            continue
        if sid not in resolved:
            resolved.append(sid)
    if legacy:
        _log_legacy(legacy)
    return tuple(resolved)


def private_policy_for_deployment(environ=None, node_ref=None) -> str:
    """The policy both the dispatch file lane and the browser staging lane use on one PC."""
    return private_policy(trusted_accounts(environ, node_ref))


PRIVATE_SDDL = "$acl.SetSecurityDescriptorSddlForm('O:'+$sid+'D:P(A;;FA;;;'+$sid+')');"
PRIVATE_CREATE = (
    "$acl=[Security.AccessControl.FileSecurity]::new();" + PRIVATE_SDDL
    + "$f=[IO.FileStream]::new($p,'CreateNew','WriteData','None',4096,'None',$acl);"
)

# All piece I/O and final removal take the same exclusive read lock on the seal. Permit only
# delete-sharing so the lock holder can unlink the seal before releasing it and closing the scope.
# An upload delivered late cannot reopen an unsealed or removed directory.
PRIVATE_LOCK = (
    "pstAcl $d 16 $true;pstAcl $seal 0 $true;$lock=[IO.File]::Open($seal,'Open','Read','Delete');"
)
# Only this account can insert entries under the sealed scope, and the uploader uses CreateNew.
# Validate each ordinary data entry before opening it; read/unlink on the same exclusive handle.
PRIVATE_PIECE_OPEN = (
    "pstAcl $p 0 $true;$r=[IO.FileStream]::new($p,[IO.FileMode]::Open,[IO.FileAccess]::Read,"
    "[IO.FileShare]::None,4096,[IO.FileOptions]::DeleteOnClose);"
)
PRIVATE_CLOSE = "[IO.File]::Delete($seal)}finally{$lock.Dispose()};[IO.Directory]::Delete($d);"


def private_scope_name(token: str) -> str:
    """The hashed directory suffix for one staging token."""
    return hashlib.sha256(token.encode("ascii")).hexdigest()[:32]  # tier-limit-keep: 1 128-bit scope identity


#: The dispatch file lane's own scope prefix (#10013); only folders with it are swept.
DISPATCH_SCOPE_PREFIX = "padiem-dispatch-"
#: A scope a stopped dispatch left behind is swept by the next dispatch of the same
#: account once it is at least this old (#10021). The work on the PC has no ceiling, so
#: no age can tell a long run from a stopped one: a live dispatch's scope is kept by its
#: marker naming a live process (below) and by its script held open without delete
#: sharing. The age only keeps one console from touching a scope another console on the
#: same PC has just created.
STALE_DISPATCH_SCOPE_MIN_AGE_SECONDS = 900  # tier-limit-keep: 4 물리 보호: 방금 만든 전용 폴더를 다른 콘솔이 청소하지 않게 한다


def stale_dispatch_scope_sweep_ps(marker_prefix: str) -> str:
    """PowerShell that removes old dispatch scopes a stopped run left behind (#10021).

    A dispatch ended by a stop (``taskkill``) never reaches its own ``finally``, so its
    scope folder and staged script stay. The next dispatch of the same account runs this
    on its own console line once it made its own scope, so ``$base``, ``$d``, ``$sid`` and
    ``pstAcl`` come from a policy that already checked the base. Only a folder this lane
    made is removed: the exact name, a real directory, the private DACL of the executing
    account, older than the age above, and no live dispatch's marker names it.

    A dispatch writes its marker (``<temp>\\<marker_prefix><dispatch id>.pid``: pid, host
    tag, start time) before it creates its scope and removes it only after its scope is
    gone, so while the dispatch lives its marker names its scope by the same hash
    ``private_scope_name`` gives. A scope stays when that marker names a process that is
    still running with the recorded start time (#7564), or names a pid with no recorded
    start time, or cannot be read. A marker can only keep a folder, never remove one, so
    its owner is not checked here. Every failure is swallowed and keeps the folder, so the
    sweep can never fail or delay the dispatch that runs it.
    """
    if re.fullmatch(r"[a-z-]+", marker_prefix) is None:
        raise ValueError("the marker prefix is not the dispatch lane's")
    width = str(len(private_scope_name(DISPATCH_SCOPE_PREFIX)))
    name = "^" + DISPATCH_SCOPE_PREFIX + "[0-9a-f]{" + width + "}$"
    age = str(STALE_DISPATCH_SCOPE_MIN_AGE_SECONDS)
    return (
        "try{"
        "$__swn=$null;"
        "$__sws=@([IO.Directory]::EnumerateDirectories($base,'" + DISPATCH_SCOPE_PREFIX + "*'));"
        "foreach($__swp in $__sws){try{"
        "if($__swp -ieq $d){continue};"
        "if([IO.Path]::GetFileName($__swp) -cnotmatch '" + name + "'){continue};"
        "$__swo=[IO.DirectoryInfo]::new($__swp);"
        "if(([int]$__swo.Attributes -band 1040) -ne 16){continue};"
        "if($__swo.LastWriteTimeUtc -ge [DateTime]::UtcNow.AddSeconds(-" + age + ")){continue};"
        # The markers are read once per sweep, keyed by the scope name each one names.
        "if($null -eq $__swn){$__swt=@{};$__swa=[Security.Cryptography.SHA256]::Create();"
        "foreach($__swf in @([IO.Directory]::EnumerateFiles([IO.Path]::GetTempPath(),'"
        + marker_prefix + "*.pid'))){"
        "if([IO.Path]::GetFileName($__swf) -cmatch '^" + marker_prefix + "(.+)[.]pid$'){"
        "$__swt['" + DISPATCH_SCOPE_PREFIX + "'+[BitConverter]::ToString($__swa.ComputeHash("
        "[Text.Encoding]::ASCII.GetBytes($Matches[1]))).Replace('-','').Substring(0," + width
        + ").ToLower()]=$__swf}};"
        "$__swn=$__swt};"
        "$__swm=$__swn[[IO.Path]::GetFileName($__swp)];"
        "if($__swm){$__swk=$true;try{$__swv=@(Get-Content -LiteralPath $__swm -TotalCount 3);"
        "$__swr=Get-CimInstance Win32_Process -Filter ('ProcessId='+[uint32]$__swv[0]);"
        "if(-not $__swr -or ($__swv[2] -and [string]$__swr.CreationDate.ToFileTime() -ne $__swv[2]))"
        "{$__swk=$false}}catch{};"
        "if($__swk){continue}};"
        "pstAcl $__swp 16 $true;"
        "[IO.Directory]::Delete($__swp,$true)"
        "}catch{}}"
        "}catch{}"
    )


def private_scope(
    token: str,
    *,
    directory_prefix: str = "padiem-stage-",
    seal_prefix: str = "owner-",
    base: str | None = None,
    policy: str | None = None,
    node_ref: str | None = None,
) -> str:
    """PowerShell that validates the account profile and names one private scope.

    ``node_ref`` is the PC the script is sent to: only its trusted accounts join the
    policy. ``base`` and ``policy`` stay injectable so the browser module can keep its
    existing test seam without a second policy implementation.
    """
    name = private_scope_name(token)
    return (
        (PRIVATE_BASE if base is None else base)
        + (private_policy_for_deployment(node_ref=node_ref) if policy is None else policy)
        + f"$d=$base+'\\{directory_prefix}{name}';$seal=$d+'\\{seal_prefix}{token}';"
    )
