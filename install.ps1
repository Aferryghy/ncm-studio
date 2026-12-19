param(
    [switch]$Dev
)
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPython)) {
    Write-Host "[1/3] Creating project virtual environment .venv ..."
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) {
        & py -3.12 -m venv .venv
        if ($LASTEXITCODE -ne 0) { & py -3 -m venv .venv }
    } else {
        & python -m venv .venv
    }
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $venvPython)) {
        throw "Could not create .venv. Install Python 3.12 (3.10+ supported) and enable the py launcher or python on PATH."
    }
}
Write-Host "[2/3] Installing dependencies ..."
& $venvPython -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed. Check network/proxy access." }
$req = if ($Dev) { "requirements-dev.txt" } else { "requirements.txt" }
& $venvPython -m pip install -r $req
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed. Check network/proxy or configure a pip mirror and retry." }
Write-Host "[3/3] Done."
Write-Host "GUI:        .\start_gui.cmd   (or .\.venv\Scripts\python.exe -m ncm_studio gui)"
Write-Host "CLI help:   .\ncm-studio.cmd --help"
Write-Host "Run tests:  .\.venv\Scripts\python.exe -m pytest -q   (run .\install.ps1 -Dev first)"
