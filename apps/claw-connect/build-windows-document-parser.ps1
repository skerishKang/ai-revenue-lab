# #8953 3c PR1: bundled, Python-free console parser. Build only; never install.
# The companion helper and parser are joined into ONE release manifest by
# assemble-windows-pc-helper-release.ps1 (PR2 wires distribution and rollback).
[CmdletBinding()]
param(
    [string]$Python = (Get-Command python -ErrorAction SilentlyContinue).Source,
    [string]$OutRoot = "",
    [switch]$NoClean
)
$ErrorActionPreference = 'Stop'
$Here = $PSScriptRoot
$Repo = (Resolve-Path (Join-Path $Here '..\..')).Path
$AgentSrc = Join-Path $Repo 'apps\korean-ai-code-agent\src'
$CoreSrc = Join-Path $Repo 'packages\padiem-ai-core'
$VersionLine = Select-String -LiteralPath (Join-Path $Here 'claw_connect\__init__.py') -Pattern '^CONNECT_VERSION = "([^"]+)"' | Select-Object -First 1
if (-not $VersionLine) { throw 'Missing shared Connector version' }
$Version = $VersionLine.Matches[0].Groups[1].Value
if (-not $OutRoot) { $OutRoot = Join-Path $env:TEMP ('padiem-pc-document-parser-' + $Version) }
$OutRoot = [IO.Path]::GetFullPath($OutRoot)
New-Item -ItemType Directory -Path $OutRoot -Force | Out-Null
$Venv = Join-Path $OutRoot 'build-venv'
$Py = Join-Path $Venv 'Scripts\python.exe'
$Build = Join-Path $Venv 'Scripts\pyinstaller.exe'
$Log = Join-Path $OutRoot 'build.log'
$PipPins = Join-Path $Here 'requirements-pc-document-parser-build.txt'
$CoreConfig = Get-Content -LiteralPath (Join-Path $CoreSrc 'pyproject.toml') -Raw
if ($CoreConfig -notmatch 'pypdf==6\.21\.4' -or $CoreConfig -notmatch 'openpyxl>=3\.1,<4') {
    throw 'Core document dependency contract changed; reconcile build pins first'
}
if (-not $Python) { throw 'Build interpreter unavailable (customers do not need Python)' }
if (-not (Test-Path -LiteralPath $Py -PathType Leaf)) {
    & $Python -m venv $Venv
    if ($LASTEXITCODE -ne 0) { throw 'Cannot create packaging venv' }
}
# One locked toolchain for each repeat build. No packages are fetched by the EXE.
$previous = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
try {
    & $Py -m pip install --disable-pip-version-check --no-input -r $PipPins *>> $Log
    $pipExit = $LASTEXITCODE
} finally { $ErrorActionPreference = $previous }
if ($pipExit -ne 0) { throw 'Pinned build dependencies unavailable; see build.log' }
$env:SOURCE_DATE_EPOCH = [string](& git -C $Repo log -1 --format=%ct HEAD)
$env:PYTHONHASHSEED = '0'
if ($env:SOURCE_DATE_EPOCH -notmatch '^\d{9,12}$') { throw 'Cannot pin source build timestamp' }
$Args = @(
    '--noconfirm', '--onefile', '--console', '--noupx',
    '--name', 'padiem-document-parser',
    '--paths', $AgentSrc, '--paths', $CoreSrc, '--paths', $Here,
    '--collect-submodules', 'pypdf', '--collect-submodules', 'openpyxl',
    '--hidden-import', 'kagent.pc_document_binary_wire',
    '--distpath', (Join-Path $OutRoot 'dist'),
    '--workpath', (Join-Path $OutRoot 'work'),
    '--specpath', (Join-Path $OutRoot 'spec')
)
if (-not $NoClean) { $Args += '--clean' }
$Args += (Join-Path $Here 'document_parser_entry.py')
$previous = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
try { & $Build @Args *>> $Log; $buildExit = $LASTEXITCODE }
finally { $ErrorActionPreference = $previous }
if ($buildExit -ne 0) { throw 'Parser bundle build failed; see build.log' }
$Exe = Join-Path $OutRoot 'dist\padiem-document-parser.exe'
if (-not (Test-Path -LiteralPath $Exe -PathType Leaf)) { throw 'Parser EXE is missing' }
$Actual = & $Exe --version
if ($LASTEXITCODE -ne 0 -or ($Actual -join '') -cne $Version) {
    throw 'Parser version does not match Connector/helper release'
}
$Item = Get-Item -LiteralPath $Exe
@{
    ok = $true
    version = $Version
    filename = $Item.Name
    size_bytes = $Item.Length
    sha256 = (Get-FileHash -LiteralPath $Exe -Algorithm SHA256).Hash.ToLowerInvariant()
    signed = ($null -ne (Get-AuthenticodeSignature -FilePath $Exe).SignerCertificate)
    python = (& $Py --version)
    source_revision = (& git -C $Repo rev-parse HEAD)
} | ConvertTo-Json -Compress
