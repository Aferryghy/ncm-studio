@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo [NCM Studio] .venv not found. Run first: powershell -ExecutionPolicy Bypass -File .\install.ps1
  exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -m ncm_studio gui %*
