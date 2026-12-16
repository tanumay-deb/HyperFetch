<#
  Lay out the Microsoft Store (MSIX) package from the built app folder, and pack it
  with the Windows SDK's makeappx.exe (it is on GitHub's Windows runners).
  TS-Converter's script; specs/2026-12-15-microsoft-store-design.md.

  Usage (after the PyInstaller build, .\build.ps1):
    .\packaging\msix.ps1                   # version from utils.py
    .\packaging\msix.ps1 -Version 2.8.14   # CI passes the tag

  Output: dist\msix\ (the unpacked package) and dist\HyperFetch-<version>.msix.
  The .msix is unsigned: the Store signs it. To try the unpacked package on a PC
  with Developer Mode on (it reads that PC's HyperFetch data - see the design):
    Add-AppxPackage -Register dist\msix\AppxManifest.xml
  and to remove it:
    Get-AppxPackage Tanumaydeb.HyperFetch | Remove-AppxPackage
#>
param([string]$Version)

$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot)        # the repo root

if (-not $Version) {
    $Version = (Select-String utils.py -Pattern '^APP_VERSION = "(.+)"').Matches[0].Groups[1].Value
}
$app = "dist\HyperFetch"
if (-not (Test-Path "$app\HyperFetch.exe")) { throw "build the app first (.\build.ps1)" }

$layout = "dist\msix"
Remove-Item -Recurse -Force $layout -ErrorAction SilentlyContinue
Copy-Item -Recurse $app $layout
python packaging\msix_assets.py "$layout\Assets" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "drawing the Store logos failed" }

# MSIX versions have four parts, and the Store wants the last one to be 0.
(Get-Content packaging\AppxManifest.xml -Raw).Replace('$VERSION$', "$Version.0") |
    Set-Content "$layout\AppxManifest.xml" -NoNewline -Encoding utf8

$makeappx = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\makeappx.exe" -ErrorAction SilentlyContinue |
    Sort-Object FullName | Select-Object -Last 1
if (-not $makeappx) {
    # on CI a missing SDK must fail the job, not skip the package quietly
    if ($env:CI) { throw "makeappx.exe not found (Windows SDK)" }
    Write-Warning "makeappx.exe not found (Windows SDK): the unpacked package is in $layout"
    return
}
$msix = "dist\HyperFetch-$Version.msix"
& $makeappx.FullName pack /o /d $layout /p $msix
if ($LASTEXITCODE -ne 0) { throw "makeappx pack failed" }
Write-Host "==> $msix" -ForegroundColor Green
