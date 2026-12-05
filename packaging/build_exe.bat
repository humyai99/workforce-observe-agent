@echo off
REM ============================================================
REM  Build workforce-agent.exe (run this on Windows x64)
REM  Requirements: Python 3.10+ installed and on PATH
REM  Output: dist\workforce-agent.exe
REM ============================================================
cd /d "%~dp0.."

where python >nul 2>nul
if errorlevel 1 (
  echo [error] Python not found. Install Python 3.10+ from python.org
  exit /b 1
)

if not exist .venv-build (
  echo Creating build venv...
  python -m venv .venv-build
)
call .venv-build\Scripts\activate.bat

echo Installing dependencies...
pip install -q -e ".[windows,tray]" pyinstaller
if errorlevel 1 (
  echo [error] dependency install failed
  exit /b 1
)

echo Building exe (onefile)...
pyinstaller --onefile --name workforce-agent --console ^
  --paths src ^
  --hidden-import win32process ^
  --hidden-import win32api ^
  --hidden-import win32con ^
  --collect-all uiautomation ^
  packaging\entry_windows.py
if errorlevel 1 (
  echo [error] PyInstaller build failed
  exit /b 1
)

echo Building employee app - windowed, no console...
pyinstaller --onefile --windowed --name WorkforceAgent ^
  --paths src ^
  --hidden-import win32process ^
  --hidden-import win32api ^
  --hidden-import win32con ^
  --hidden-import pystray._win32 ^
  --collect-all uiautomation ^
  packaging\entry_app.py
if errorlevel 1 (
  echo [error] PyInstaller build failed - app
  exit /b 1
)

echo.
echo Done: dist\WorkforceAgent.exe - employee app: consent window + tray
echo Done: dist\workforce-agent.exe
echo Quick check:
echo   dist\workforce-agent.exe consent --grant
echo   dist\workforce-agent.exe run --config config.yaml