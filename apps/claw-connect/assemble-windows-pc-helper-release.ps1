# #8953 3c PR1: one version and one manifest for helper + document parser.
# Candidate assembly only. No download, installer, updater, or Production write.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$HelperExe,
    [Parameter(Mandatory=$true)][string]$ParserExe,
    [Parameter(Mandatory=$true)][string]$HelperReceiptPath,
    [Parameter(Mandatory=$true)][string]$OutRoot
)
$ErrorActionPreference = 'Stop'
$Here = $PSScriptRoot
$VersionLine = Select-String -LiteralPath (Join-Path $Here 'claw_connect\__init__.py') -Pattern '^CONNECT_VERSION = "([^"]+)"' | Select-Object -First 1
if (-not $VersionLine) { throw 'Shared version unavailable' }
$Version = $VersionLine.Matches[0].Groups[1].Value
$Inputs = @(
    @{ name = 'padiem-user-helper.exe'; path = $HelperExe },
    @{ name = 'padiem-document-parser.exe'; path = $ParserExe }
)
foreach ($item in $Inputs) {
    if ([IO.Path]::GetFileName($item.path) -cne $item.name -or
        -not (Test-Path -LiteralPath $item.path -PathType Leaf)) {
        throw 'Expected paired helper and parser binaries'
    }
}
$Receipt = Get-Content -LiteralPath $HelperReceiptPath -Raw -Encoding UTF8 | ConvertFrom-Json
$HelperHash = (Get-FileHash -LiteralPath $HelperExe -Algorithm SHA256).Hash.ToLowerInvariant()
if ($Receipt.version -cne $Version -or $Receipt.sha256 -cne $HelperHash -or
    [IO.Path]::GetFullPath([string]$Receipt.exe) -cne [IO.Path]::GetFullPath($HelperExe) -or
    [int64]$Receipt.bytes -ne (Get-Item -LiteralPath $HelperExe).Length) {
    throw 'Helper build receipt/version/digest mismatch'
}
$parserVersion = & $ParserExe --version
if ($LASTEXITCODE -ne 0 -or ($parserVersion -join '') -cne $Version) {
    throw 'Parser version differs from helper release'
}
$OutRoot = [IO.Path]::GetFullPath($OutRoot)
$Bundle = Join-Path $OutRoot 'bundle'
if (Test-Path -LiteralPath $Bundle) { throw 'Destination bundle already exists' }
New-Item -ItemType Directory -Path $Bundle -Force | Out-Null
$Records = @()
foreach ($item in $Inputs) {
    $dest = Join-Path $Bundle $item.name
    Copy-Item -LiteralPath $item.path -Destination $dest -ErrorAction Stop
    $Records += [ordered]@{
        filename = $item.name
        sha256 = (Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash.ToLowerInvariant()
        size_bytes = (Get-Item -LiteralPath $dest).Length
    }
}
$Manifest = [ordered]@{
    schema = 1
    version = $Version
    # #105: from 0.3.0-rc8 the helper carries the browser child; the server
    # runs it only when the verified manifest declares it.
    capabilities = @('pc-browser-child')
    artifacts = $Records
}
$ManifestFile = Join-Path $Bundle 'pc-helper-manifest.json'
$ManifestText = ConvertTo-Json -InputObject $Manifest -Depth 5 -Compress
[IO.File]::WriteAllText($ManifestFile,$ManifestText+[Environment]::NewLine,(New-Object Text.UTF8Encoding($false)))
Write-Output (ConvertTo-Json -Compress -InputObject ([ordered]@{
    ok = $true
    version = $Version
    manifest_sha256 = (Get-FileHash -LiteralPath $ManifestFile -Algorithm SHA256).Hash.ToLowerInvariant()
    artifacts = $Records
}))
