@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [NCM Studio] .venv not found. Run first: powershell -ExecutionPolicy Bypass -File .\install.ps1
  exit /b 1
)
".venv\Scripts\python.exe" -m ncm_studio %*
exit /b %ERRORLEVEL%
