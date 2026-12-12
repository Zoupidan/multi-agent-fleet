@echo off
chcp 65001 >nul
cd /d "%~dp0"
python tools\autogrant.py --apply --duration %1 %2 %3 %4
