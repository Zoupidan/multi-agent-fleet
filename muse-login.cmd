@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo [!] python not found in PATH. Install Python 3.10+ first.
  pause
  exit /b 2
)
python tools\login.py %*
set RC=%ERRORLEVEL%
if not "%RC%"=="0" (
  echo.
  echo [i] exit code %RC%
  pause
)
endlocal
