"""Per-account private staging scopes for PowerShell file delivery.

The shared temporary folder is writable by other local accounts.  A staged
file therefore lives under the executing account's LocalApplicationData in a
directory whose protected DACL grants only that account, and every entry is
checked top-down before it is trusted.  Browser staging and the dispatch file
lane both build their PowerShell from this module.

One PC may be shared by more than one local account of the same person, and that
other account then carries the profile's own rights.  ``PADIEM_MESH_TRUSTED_ACCOUNTS``
names those accounts (comma separated ``<PC name>\\<user>`` or a SID); without it
nothing changes, and no other check is loosened: a permission of an account not
named there is refused exactly as before (#10020).
"""
from __future__ import annotations

import hashlib
import os
import re
import sys

#: The deployment setting naming the same person's other local accounts. Empty or absent
#: keeps the check exactly as it was.
TRUSTED_ACCOUNTS_ENV = "PADIEM_MESH_TRUSTED_ACCOUNTS"
#: The shape of a SID as Windows prints it. Only text of this shape reaches the policy.
_SID_TEXT = re.compile(r"^S-1-\d+(?:-\d+)+$")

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


def private_policy(trusted_sids: tuple[str, ...] = ()) -> str:
    """The one private-scope policy; named SIDs join the principals already trusted.

    Only SID text is embedded: any other text is dropped here as well, so nothing
    can reach the PowerShell from a caller that did not check it first. With no
    entry the text is exactly ``PRIVATE_POLICY``.
    """
    extra = "".join(",'" + sid + "'" for sid in trusted_sids
                    if isinstance(sid, str) and _SID_TEXT.fullmatch(sid))
    return _POLICY_OPEN + _ALWAYS_TRUSTED + extra + _POLICY_BODY


def _lookup_sid(name: str) -> str | None:
    """The SID Windows gives one account name, or None when it cannot be read."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    try:
        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        lookup = advapi.LookupAccountNameW
        lookup.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p,
                           ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR,
                           ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD)]
        lookup.restype = wintypes.BOOL
        convert = advapi.ConvertSidToStringSidW
        convert.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        convert.restype = wintypes.BOOL
        release = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
        release.argtypes = [ctypes.c_void_p]
        release.restype = ctypes.c_void_p
        size, domain_size, use = wintypes.DWORD(0), wintypes.DWORD(0), wintypes.DWORD(0)
        lookup(None, name, None, ctypes.byref(size), None, ctypes.byref(domain_size),
               ctypes.byref(use))
        if not size.value:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        if not lookup(None, name, buffer, ctypes.byref(size),
                      ctypes.create_unicode_buffer(domain_size.value or 1),
                      ctypes.byref(domain_size), ctypes.byref(use)):
            return None
        text = ctypes.c_void_p()
        if not convert(ctypes.cast(buffer, ctypes.c_void_p), ctypes.byref(text)):
            return None
        try:
            return ctypes.wstring_at(text.value)
        finally:
            release(text)
    except Exception:
        return None


def _entry_sid(entry: str) -> str | None:
    """The SID string one configured entry names, None when it names none."""
    if _SID_TEXT.fullmatch(entry):
        return entry
    return _lookup_sid(entry)


def _log_ignored(position: int) -> None:
    """Log one entry that could not be read, by its position: the value itself is never written."""
    try:
        print(f"oracle-mesh-private-stage trusted_account_ignored position={position}",
              file=sys.stderr, flush=True)
    except Exception:
        pass


def trusted_accounts(environ=None) -> tuple[str, ...]:
    """The SIDs this deployment names as the same person's accounts, in order, without repeats.

    An entry that is not a SID and cannot be resolved to one is ignored and logged.
    """
    source = os.environ if environ is None else environ
    raw = source.get(TRUSTED_ACCOUNTS_ENV, "")
    resolved: list[str] = []
    for position, item in enumerate(str(raw or "").split(",")):
        entry = item.strip()
        if not entry:
            continue
        sid = _entry_sid(entry)
        if sid is None or _SID_TEXT.fullmatch(sid) is None:
            _log_ignored(position)
            continue
        if sid not in resolved:
            resolved.append(sid)
    return tuple(resolved)


def private_policy_for_deployment(environ=None) -> str:
    """The policy both the dispatch file lane and the browser staging lane use."""
    return private_policy(trusted_accounts(environ))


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


def private_scope(
    token: str,
    *,
    directory_prefix: str = "padiem-stage-",
    seal_prefix: str = "owner-",
    base: str | None = None,
    policy: str | None = None,
) -> str:
    """PowerShell that validates the account profile and names one private scope.

    ``base`` and ``policy`` stay injectable so the browser module can keep its
    existing test seam without a second policy implementation.
    """
    name = private_scope_name(token)
    return (
        (PRIVATE_BASE if base is None else base)
        + (private_policy_for_deployment() if policy is None else policy)
        + f"$d=$base+'\\{directory_prefix}{name}';$seal=$d+'\\{seal_prefix}{token}';"
    )
