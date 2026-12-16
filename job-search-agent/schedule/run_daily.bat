@echo off
REM Runs the agent once (used by the weekday schedule in Windows Task Scheduler).
REM Everything it prints, including errors, is added to logs\scheduled.log.
REM When it finishes, today's brief opens in Notepad. If something went wrong
REM (for example Google wants you to sign in again), the error opens instead.
cd /d "%~dp0.."
if not exist logs mkdir logs
set PY=python
if exist ".venv\Scripts\python.exe" set PY=.venv\Scripts\python.exe
echo === %date% %time% === >> logs\scheduled.log
%PY% -m src.main run > logs\last-run.txt 2>&1
set RC=%errorlevel%
type logs\last-run.txt >> logs\scheduled.log
if not "%RC%"=="0" (
  echo ERROR: run failed with exit code %RC% ^(see logs\agent.log^) >> logs\scheduled.log
  start "" notepad logs\last-run.txt
  exit /b %RC%
)
for /f "delims=" %%f in ('dir /b /o-n output\*-brief.md 2^>nul') do (
  start "" notepad "output\%%f"
  goto :eof
)
