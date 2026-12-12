@echo off
rem Long-running auto-approver: grants allow_always per destination, skips payment/credential/delete.
rem Ctrl-C to stop. Rules already granted persist on the account.
chcp 65001 >nul
cd /d "%~dp0"
python tools\autogrant.py --apply --duration 86400 --interval 1.5
