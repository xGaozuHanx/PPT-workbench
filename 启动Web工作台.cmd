@echo off
chcp 65001 >nul 2>nul
setlocal EnableExtensions
cd /d "%~dp0"

set "PY_CMD="
if exist ".venv\Scripts\python.exe" (
    set "PY_CMD=.venv\Scripts\python.exe"
    goto :run_app
)

where py >nul 2>nul
if %ERRORLEVEL%==0 (
    for %%V in (-3 -3.13 -3.12 -3.11) do (
        if not defined PY_CMD (
            py %%V -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
            if not errorlevel 1 set "PY_CMD=py %%V"
        )
    )
)

if not defined PY_CMD (
    for %%P in (python python3) do (
        if not defined PY_CMD (
            where %%P >nul 2>nul
            if not errorlevel 1 (
                %%P -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
                if not errorlevel 1 set "PY_CMD=%%P"
            )
        )
    )
)

if not defined PY_CMD (
    echo [ERROR] Python 3.11+ is required, and .venv was not found.
    echo [HINT]  Please install Python 3.11+ and run "deploy.bat" first.
    pause
    exit /b 1
)

%PY_CMD% -c "import fastapi, uvicorn" >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Dependencies are not installed in %PY_CMD% ^(missing .venv^).
    echo [HINT]  Run "deploy.bat" once to create .venv, install dependencies, and build web\dist.
    pause
    exit /b 1
)

:run_app
if /i "%~1"=="restart" (
    shift
    goto :do_restart
)
%PY_CMD% run_web.py %*
goto :end

:do_restart
%PY_CMD% run_web.py --restart %1 %2 %3 %4 %5 %6 %7 %8 %9

:end
pause
