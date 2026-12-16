@echo off
REM Runs the agent once and appends everything it prints (including errors) to logs\scheduled.log.
REM Used by the weekday schedule on Windows (Task Scheduler).
cd /d "%~dp0.."
if not exist logs mkdir logs
set PY=python
if exist ".venv\Scripts\python.exe" set PY=.venv\Scripts\python.exe
echo === %date% %time% === >> logs\scheduled.log
%PY% -m src.main run >> logs\scheduled.log 2>&1
if errorlevel 1 echo ERROR: run failed with exit code %errorlevel% (see logs\agent.log) >> logs\scheduled.log
