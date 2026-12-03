@echo off
rem Launch KoeShot (installs dependencies on first run)
cd /d "%~dp0"
where uv >nul 2>nul
if errorlevel 1 (
  echo uv is required. Install it from https://docs.astral.sh/uv/ and run this again.
  pause
  exit /b 1
)
uv sync -q
if errorlevel 1 (
  echo Failed to install dependencies.
  pause
  exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -m koeshot
