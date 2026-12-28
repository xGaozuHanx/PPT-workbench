@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY_BIN=python"
if exist ".venv\Scripts\python.exe" set "PY_BIN=.venv\Scripts\python.exe"

if /i "%~1"=="restart" (
    shift
    goto :do_restart
)
"%PY_BIN%" run_web.py %*
goto :end

:do_restart
"%PY_BIN%" run_web.py --restart %1 %2 %3 %4 %5 %6 %7 %8 %9

:end
pause
