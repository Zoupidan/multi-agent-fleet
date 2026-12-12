@echo off
chcp 65001 >nul
cd /d "%~dp0"
python tools\muse_repl.py %*
