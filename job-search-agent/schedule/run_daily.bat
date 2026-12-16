@echo off
REM Runs the weekday job once, the same way the Windows schedule does.
REM Output goes to logs\scheduled.log and a notification appears when it's done.
cd /d "%~dp0.."
set PY=python
if exist ".venv\Scripts\python.exe" set PY=.venv\Scripts\python.exe
%PY% schedule\run_daily.py
