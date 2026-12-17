"""Fail-closed PowerShell trust checks for the fixed #105 browser bundle."""
from __future__ import annotations

from .claw_pc_parser_exe import PARSER_MAX_HEADER_BYTES


def browser_bundle_trust_ps() -> str:
    """Set bundle state and hold $helperPin; the caller must dispose it after capture."""
    return (
        "$installDir=&{$ErrorActionPreference='Stop';Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'Padiem'};"
        "$manifestPath=Join-Path $installDir 'pc-helper-manifest.json' -ErrorAction Stop;"
        "$statusPath=Join-Path $installDir 'helper-status.json' -ErrorAction Stop;"
        "$helperPath=Join-Path $installDir 'padiem-user-helper.exe' -ErrorAction Stop;"
        "$parserPath=Join-Path $installDir 'padiem-document-parser.exe' -ErrorAction Stop;"
        # Same owner/allow mask as pc_helper_update.Assert-Locked. Inspect the
        # raw DACL so a missing DACL or unsupported ACE cannot look read-only.
        "$assertBrowserAcl={param($path);"
        "$trusted=@('S-1-5-18','S-1-5-32-544');"
        "$acl=Get-Acl -LiteralPath $path -ErrorAction Stop;"
        "$sd=[Security.AccessControl.RawSecurityDescriptor]::new($acl.GetSecurityDescriptorBinaryForm(),0);"
        "if(-not $acl.AreAccessRulesProtected -or $sd.Owner.Value -cnotin $trusted -or "
        "$null -eq $sd.DiscretionaryAcl){throw 'browser_child_bundle_invalid'};"
        "foreach($ace in $sd.DiscretionaryAcl){"
        "if($ace -isnot [Security.AccessControl.CommonAce] -or $ace.IsCallback -or "
        "$ace.AceQualifier -cnotin @('AccessAllowed','AccessDenied')){throw 'browser_child_bundle_invalid'};"
        "if($ace.AceQualifier -eq 'AccessAllowed' -and $ace.SecurityIdentifier.Value -cnotin $trusted -and "
        "($ace.AccessMask -band (-bnot 0x1200a9)) -ne 0){throw 'browser_child_bundle_invalid'}}};"
        # A trusted nonwritable root is stable against ordinary users: its
        # ProgramData parent does not grant them delete-child. Read the ACL on
        # the directory entry itself, then check type/reparse before traversal.
        "$rootPresent=$true;try{$null=[IO.File]::GetAttributes($installDir)}"
        "catch [IO.FileNotFoundException],[IO.DirectoryNotFoundException]{$rootPresent=$false};"
        "if($rootPresent){& $assertBrowserAcl $installDir;"
        "$rootAttrs=[IO.File]::GetAttributes($installDir);"
        "if(($rootAttrs -band [IO.FileAttributes]::ReparsePoint) -or "
        "-not ($rootAttrs -band [IO.FileAttributes]::Directory)){throw 'browser_child_bundle_invalid'}};"
        # One authoritative helper lookup. Access denied, reparse points and
        # any subsequent verification/open failure are not an absent helper.
        "try{$helperAttrs=[IO.File]::GetAttributes($helperPath)}"
        "catch [IO.FileNotFoundException],[IO.DirectoryNotFoundException]{$helperMissing=$true};"
        "if($helperMissing){$bundleOk=$false}else{"
        "if(-not $rootPresent){throw 'browser_child_bundle_invalid'};"
        "$notRegular=[IO.FileAttributes]::ReparsePoint -bor [IO.FileAttributes]::Directory;"
        "if($helperAttrs -band $notRegular){throw 'browser_child_bundle_invalid'};"
        "& $assertBrowserAcl $helperPath;"
        "foreach($path in @($manifestPath,$statusPath,$parserPath)){"
        "if([IO.File]::GetAttributes($path) -band $notRegular){throw 'browser_child_bundle_invalid'};"
        "& $assertBrowserAcl $path};"
        # Hash the pinned stream, never re-open the helper by name to verify
        # different bytes. FileShare.Read excludes replacement and writes until
        # the broker (including its output collection) returns.
        "$helperPin=[IO.File]::Open($helperPath,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::Read);"
        "$manifestBytes=[IO.File]::ReadAllBytes($manifestPath);"
        f"if($manifestBytes.Length -gt {PARSER_MAX_HEADER_BYTES} -or $manifestBytes.Length -eq 0)"
        "{throw 'browser_child_bundle_invalid'};"
        "$manifest=ConvertFrom-Json -InputObject ([Text.Encoding]::UTF8.GetString($manifestBytes)) -ErrorAction Stop;"
        "$status=Get-Content -LiteralPath $statusPath -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop;"
        "$items=@($manifest.artifacts);"
        "foreach($row in $items){if($row.sha256 -cnotmatch '^[0-9a-f]{64}$' -or $row.size_bytes -isnot [ValueType] -or "
        "[int64]$row.size_bytes -le 0){throw 'browser_child_bundle_invalid'}};"
        "if($manifest.schema -ne 1 -or $items.Count -ne 2 -or $items[0].filename -cne 'padiem-user-helper.exe' -or "
        "$items[1].filename -cne 'padiem-document-parser.exe' -or "
        "$manifest.version -cnotmatch '^[0-9]{1,5}\\.[0-9]{1,5}\\.[0-9]{1,5}(?:-rc[0-9]{1,5})?$')"
        "{throw 'browser_child_bundle_invalid'};"
        # A present older helper must fail closed, never go to ambient Python.
        "if(@($manifest.capabilities) -cnotcontains 'pc-browser-child'){throw 'browser_child_bundle_invalid'};"
        "$manifestHash=(Get-FileHash -InputStream ([IO.MemoryStream]::new($manifestBytes)) -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant();"
        "if($status.release_manifest_sha256 -cne $manifestHash -or $status.version -cne $manifest.version -or "
        "$status.sha256 -cne $items[0].sha256 -or $status.parser_sha256 -cne $items[1].sha256)"
        "{throw 'browser_child_bundle_invalid'};"
        "if($helperPin.Length -ne [int64]$items[0].size_bytes -or "
        "(Get-FileHash -InputStream $helperPin -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant() -cne $items[0].sha256)"
        "{throw 'browser_child_bundle_invalid'}}"
    )
