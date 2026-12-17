"""Per-account private staging scopes for PowerShell file delivery.

The shared temporary folder is writable by other local accounts.  A staged
file therefore lives under the executing account's LocalApplicationData in a
directory whose protected DACL grants only that account, and every entry is
checked top-down before it is trusted.  Browser staging and the dispatch file
lane both build their PowerShell from this module.
"""
from __future__ import annotations

import hashlib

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
PRIVATE_POLICY = (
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
        + (PRIVATE_POLICY if policy is None else policy)
        + f"$d=$base+'\\{directory_prefix}{name}';$seal=$d+'\\{seal_prefix}{token}';"
    )
