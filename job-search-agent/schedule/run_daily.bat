@echo off
REM Runs the agent once (used by the weekday schedule in Windows Task Scheduler).
REM Everything it prints, including errors, is added to logs\scheduled.log.
REM When it finishes, a Windows notification appears; click it to open today's brief.
REM If something went wrong (for example Google wants you to sign in again),
REM the notification says so and clicking it opens the error.
cd /d "%~dp0.."
if not exist logs mkdir logs
set PY=python
if exist ".venv\Scripts\python.exe" set PY=.venv\Scripts\python.exe
set NOTIFY=powershell.exe -NoProfile -ExecutionPolicy Bypass -File schedule\notify.ps1
echo === %date% %time% === >> logs\scheduled.log
%PY% -m src.main run > logs\last-run.txt 2>&1
set RC=%errorlevel%
type logs\last-run.txt >> logs\scheduled.log
if not "%RC%"=="0" (
  echo ERROR: run failed with exit code %RC% ^(see logs\agent.log^) >> logs\scheduled.log
  %NOTIFY% -Title "Job search agent needs you" -Text "This morning's run didn't finish. Click to see why." -Open logs\last-run.txt
  exit /b %RC%
)
for /f "delims=" %%f in ('dir /b /o-n output\*-brief.md 2^>nul') do (
  %NOTIFY% -Title "Job search brief" -TextFile output\latest-summary.txt -Open "output\%%f"
  goto :eof
)
