<#
.SYNOPSIS
Reproducibly build and sign the Windows x64 one-file executables of NCM Studio.

.DESCRIPTION
Run from a developer checkout after installing requirements.txt and requirements-build.txt.
Outputs: dist\NCMStudio.exe (windowed) and dist\NCMStudioCLI.exe (console).
Requires Windows x64, .venv, PyInstaller 6.22.x, Windows SDK SignTool and a certificate in
Cert:\CurrentUser\My matching signing\cert-thumbprint.txt (or edit that thumbprint).
ASCII-only source for Windows PowerShell 5.1. This script does not publish anything.
#>
[CmdletBinding()]
param(
    [switch]$SkipTests,
    [switch]$SkipSign,
    [string]$TimestampUrl = 'http://timestamp.digicert.com'
)
$ErrorActionPreference = 'Continue'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $root
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Missing .venv. Run .\install.ps1 -Dev first.' }
$env:PYTHONUTF8 = '1'
& $python -m PyInstaller --version
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller is missing. Install requirements-build.txt into .venv.' }
if (-not $SkipTests) {
    Write-Output '=== Running source and GUI tests ==='
    & $python -m pytest -q
    if ($LASTEXITCODE -ne 0) { throw 'Tests failed; build aborted.' }
}
Write-Output '=== Preparing icon and bundled FFmpeg ==='
& $python (Join-Path $root 'scripts\make_app_icon.py')
if ($LASTEXITCODE -ne 0) { throw 'Icon generation failed.' }
$bundleDir = Join-Path $root 'build\bundle'
New-Item -ItemType Directory -Force -Path $bundleDir,(Join-Path $root 'dist') | Out-Null
$ffmpegSource = & $python -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())'
if ($LASTEXITCODE -ne 0 -or -not $ffmpegSource -or -not (Test-Path -LiteralPath $ffmpegSource)) { throw 'Bundled ffmpeg source unavailable.' }
$ffmpeg = Join-Path $bundleDir 'ffmpeg.exe'
Copy-Item -LiteralPath $ffmpegSource -Destination $ffmpeg -Force
$icon = Join-Path $root 'packaging\app.ico'
$common = @(
    '--noconfirm', '--clean', '--onefile',
    '--add-binary', "$ffmpeg;.",
    '--exclude-module', 'imageio_ffmpeg', '--exclude-module', 'pytest', '--exclude-module', '_pytest',
    '--exclude-module', 'tkinter', '--exclude-module', 'numpy',
    '--paths', $root, '--specpath', (Join-Path $root 'packaging'), '--distpath', (Join-Path $root 'dist')
)
$targets = @(
    @{ Name = 'NCMStudio'; Console = $false; Entry = 'packaging\gui_entry.py'; Version = 'packaging\version_info.txt'; Work = 'build\gui' },
    @{ Name = 'NCMStudioCLI'; Console = $true; Entry = 'packaging\cli_entry.py'; Version = 'packaging\version_info_cli.txt'; Work = 'build\cli' }
)
foreach ($target in $targets) {
    Write-Output "=== Building $($target.Name) ==="
    $mode = if ($target.Console) { '--console' } else { '--windowed' }
    $appArgs = @('-m', 'PyInstaller') + $common + @($mode, '--name', $target.Name, '--icon', $icon, '--version-file', (Join-Path $root $target.Version), '--workpath', (Join-Path $root $target.Work), (Join-Path $root $target.Entry))
    & $python @appArgs
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed for $($target.Name)." }
    $built = Join-Path $root "dist\$($target.Name).exe"
    if (-not (Test-Path -LiteralPath $built)) { throw "Expected output missing: $built" }
    $size = [math]::Round((Get-Item -LiteralPath $built).Length / 1MB, 2)
    Write-Output "Built $built ($size MB)"
}
if (-not $SkipSign) {
    Write-Output '=== Signing executables ==='
    & (Join-Path $root 'scripts\sign_release.ps1') -Paths @((Join-Path $root 'dist\NCMStudio.exe'), (Join-Path $root 'dist\NCMStudioCLI.exe')) -TimestampUrl $TimestampUrl
    if (-not $?) { throw 'Signing failed.' }
}
Write-Output '=== Build workflow complete ==='
