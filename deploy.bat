@echo off
chcp 65001 >nul 2>nul
setlocal EnableExtensions EnableDelayedExpansion

cd /d "%~dp0"
set "SCRIPT_DIR=%CD%"

set "HOST=%WORKBENCH_HOST%"
if not defined HOST set "HOST=127.0.0.1"
set "PORT=%WORKBENCH_PORT%"
if not defined PORT set "PORT=18765"

set "DAEMON=0"
set "NO_BROWSER=0"
set "STRICT_PORT=0"
set "SKIP_FRONTEND=0"
set "SKIP_PIP=0"
set "WITH_BROWSER=0"
set "WITH_DEV=0"
set "REBUILD=0"
set "FORCE_NPM=0"

set "PID_FILE=%SCRIPT_DIR%\state_data\workbench.pid"
set "LOG_FILE=%SCRIPT_DIR%\state_data\workbench.log"
set "VENV_PY=%SCRIPT_DIR%\.venv\Scripts\python.exe"
set "SYS_PY_CMD="

set "COMMAND=up"
set "RAW_ARGS=%*"

if "%~1"=="" goto :args_done
if /i "%~1"=="up"       (set "COMMAND=up"      & shift & goto :parse_args)
if /i "%~1"=="deploy"   (set "COMMAND=deploy"  & shift & goto :parse_args)
if /i "%~1"=="install"  (set "COMMAND=install" & shift & goto :parse_args)
if /i "%~1"=="start"    (set "COMMAND=start"   & shift & goto :parse_args)
if /i "%~1"=="restart"  (set "COMMAND=restart" & shift & goto :parse_args)
if /i "%~1"=="stop"     (set "COMMAND=stop"    & shift & goto :parse_args)
if /i "%~1"=="status"   (set "COMMAND=status"  & shift & goto :parse_args)
if /i "%~1"=="build"    (set "COMMAND=build"   & shift & goto :parse_args)
if /i "%~1"=="check"    (set "COMMAND=check"   & shift & goto :parse_args)
if /i "%~1"=="help"     (set "COMMAND=help"    & shift & goto :parse_args)
if /i "%~1"=="-h"       (set "COMMAND=help"    & shift & goto :parse_args)
if /i "%~1"=="--help"   (set "COMMAND=help"    & shift & goto :parse_args)
if /i "%~1"=="/?"       (set "COMMAND=help"    & shift & goto :parse_args)

:parse_args
if "%~1"=="" goto :args_done
if /i "%~1"=="--host" (
    if "%~2"=="" (
        echo [deploy] [ERROR] --host requires a value.
        exit /b 1
    )
    set "HOST=%~2"
    shift
    shift
    goto :parse_args
)
if /i "%~1"=="--port" (
    if "%~2"=="" (
        echo [deploy] [ERROR] --port requires a value.
        exit /b 1
    )
    set "PORT=%~2"
    shift
    shift
    goto :parse_args
)
if /i "%~1"=="-d"            (set "DAEMON=1"        & shift & goto :parse_args)
if /i "%~1"=="--daemon"      (set "DAEMON=1"        & shift & goto :parse_args)
if /i "%~1"=="--no-browser"  (set "NO_BROWSER=1"    & shift & goto :parse_args)
if /i "%~1"=="--strict-port" (set "STRICT_PORT=1"   & shift & goto :parse_args)
if /i "%~1"=="--skip-frontend" (set "SKIP_FRONTEND=1" & shift & goto :parse_args)
if /i "%~1"=="--skip-pip"    (set "SKIP_PIP=1"      & shift & goto :parse_args)
if /i "%~1"=="--with-browser" (set "WITH_BROWSER=1" & shift & goto :parse_args)
if /i "%~1"=="--dev"         (set "WITH_DEV=1"      & shift & goto :parse_args)
if /i "%~1"=="--rebuild"     (set "REBUILD=1"       & shift & goto :parse_args)
if /i "%~1"=="--force-npm"   (set "FORCE_NPM=1"     & shift & goto :parse_args)
if /i "%~1"=="-h"            (set "COMMAND=help"    & shift & goto :parse_args)
if /i "%~1"=="--help"        (set "COMMAND=help"    & shift & goto :parse_args)
if /i "%~1"=="/?"            (set "COMMAND=help"    & shift & goto :parse_args)

echo [deploy] [ERROR] Unknown argument: %~1 ^(run "deploy.bat --help" for usage^)
exit /b 1

:args_done
if /i "%COMMAND%"=="help"    goto :cmd_help
if /i "%COMMAND%"=="install" goto :cmd_install
if /i "%COMMAND%"=="deploy"  goto :cmd_install
if /i "%COMMAND%"=="up"      goto :cmd_up
if /i "%COMMAND%"=="start"   goto :cmd_start
if /i "%COMMAND%"=="restart" goto :cmd_restart
if /i "%COMMAND%"=="stop"    goto :cmd_stop
if /i "%COMMAND%"=="status"  goto :cmd_status
if /i "%COMMAND%"=="build"   goto :cmd_build
if /i "%COMMAND%"=="check"   goto :cmd_check

echo [deploy] [ERROR] Unsupported command: %COMMAND%
exit /b 1

:cmd_help
echo PPT Workbench One-Click Deployment ^& Service Manager (Windows)
echo.
echo Usage:
echo   deploy.bat [command] [options]
echo.
echo Commands:
echo   up (default)   Deploy (.venv + pip + frontend build) and start workbench
echo   install        Deploy dependencies and build frontend only (do not start)
echo   start          Start workbench (auto-installs if .venv or web\dist is missing)
echo   restart        Stop existing instance on target port and start again
echo   stop           Stop background / port-bound workbench process
echo   status         Show running status and /api/health probe
echo   build          Install frontend dependencies (if needed) and build web\dist
echo   check          Run full quality gate (SyntaxWarning + unittest + tsc + vitest)
echo   help           Show this help message
echo.
echo Options:
echo   --host HOST       Listen address (default: 127.0.0.1, env: WORKBENCH_HOST)
echo   --port PORT       Listen port (default: 18765, env: WORKBENCH_PORT)
echo   -d, --daemon      Run backend in background (writes state_data\workbench.pid ^& .log)
echo   --no-browser      Do not open system browser on startup
echo   --strict-port     Fail instead of auto-shifting if target port is occupied
echo   --skip-frontend   Skip Node.js / frontend build step
echo   --skip-pip        Skip Python pip install step (reuse existing .venv)
echo   --with-browser    Also install Playwright Chromium browser binary
echo   --dev             Also install requirements-dev.txt
echo   --rebuild         Force frontend rebuild during start/restart
echo   --force-npm       Force npm install/ci even if node_modules exists
echo   -h, --help        Show this help message
echo.
echo Environment Variables:
echo   WORKBENCH_HOST    Default listen host (default: 127.0.0.1)
echo   WORKBENCH_PORT    Default listen port (default: 18765)
echo   PIP_INDEX_URL     Optional PyPI mirror URL (e.g. https://pypi.tuna.tsinghua.edu.cn/simple)
echo   NPM_REGISTRY      Optional npm registry URL (e.g. https://registry.npmmirror.com)
echo.
echo Examples:
echo   deploy.bat                                    ^& rem One-click deploy and start
echo   deploy.bat up -d --host 0.0.0.0 --port 18765  ^& rem Deploy and run in background
echo   deploy.bat install --with-browser             ^& rem Deploy only + install Chromium
echo   deploy.bat restart -d --rebuild               ^& rem Rebuild frontend and restart
echo   deploy.bat status                             ^& rem Check service health
echo   deploy.bat stop                               ^& rem Stop running instance
echo   deploy.bat check                              ^& rem Run full test suite
exit /b 0

:cmd_install
call :ensure_runtime_dirs || goto :fail
call :install_python_deps || goto :fail
call :build_frontend || goto :fail
echo [deploy] [OK] Deployment complete. Run "deploy.bat start" or "deploy.bat start -d" to launch.
goto :done_ok

:cmd_up
call :ensure_runtime_dirs || goto :fail
call :install_python_deps || goto :fail
call :build_frontend || goto :fail
call :start_service 0 || goto :fail
goto :done_ok

:cmd_start
call :start_service 0 || goto :fail
goto :done_ok

:cmd_restart
call :start_service 1 || goto :fail
goto :done_ok

:cmd_stop
call :stop_service || goto :fail
goto :done_ok

:cmd_status
call :show_status
exit /b %ERRORLEVEL%

:cmd_build
call :build_frontend || goto :fail
goto :done_ok

:cmd_check
call :run_checks || goto :fail
goto :done_ok

:done_ok
exit /b 0

:fail
set "ERR_CODE=%ERRORLEVEL%"
if "%ERR_CODE%"=="0" set "ERR_CODE=1"
if "%RAW_ARGS%"=="" (
    echo.
    pause
)
exit /b %ERR_CODE%

:: ============================================================================
:: Helper subroutines
:: ============================================================================

:ensure_runtime_dirs
if not exist "%SCRIPT_DIR%\state_data" mkdir "%SCRIPT_DIR%\state_data"
if not exist "%SCRIPT_DIR%\artifacts"  mkdir "%SCRIPT_DIR%\artifacts"
if not exist "%SCRIPT_DIR%\data"       mkdir "%SCRIPT_DIR%\data"
exit /b 0

:detect_system_python
if defined SYS_PY_CMD exit /b 0

where py >nul 2>nul
if %ERRORLEVEL%==0 (
    for %%V in (-3 -3.13 -3.12 -3.11) do (
        if not defined SYS_PY_CMD (
            py %%V -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
            if !ERRORLEVEL!==0 set "SYS_PY_CMD=py %%V"
        )
    )
    if defined SYS_PY_CMD exit /b 0
)

where python >nul 2>nul
if %ERRORLEVEL%==0 (
    python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
    if !ERRORLEVEL!==0 (
        set "SYS_PY_CMD=python"
        exit /b 0
    )
)

where python3 >nul 2>nul
if %ERRORLEVEL%==0 (
    python3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
    if !ERRORLEVEL!==0 (
        set "SYS_PY_CMD=python3"
        exit /b 0
    )
)

echo [deploy] [ERROR] Python 3.11+ is required (see pyproject.toml), but no compatible Python was found in PATH.
exit /b 1

:ensure_venv
if exist "%VENV_PY%" exit /b 0
call :detect_system_python || exit /b 1
echo [deploy] Creating Python virtual environment at .venv using: %SYS_PY_CMD%
%SYS_PY_CMD% -m venv "%SCRIPT_DIR%\.venv" || exit /b 1
if not exist "%VENV_PY%" (
    echo [deploy] [ERROR] Virtual environment created but .venv\Scripts\python.exe was not found.
    exit /b 1
)
echo [deploy] [OK] Virtual environment ready: %VENV_PY%
exit /b 0

:install_python_deps
call :ensure_venv || exit /b 1
if "%SKIP_PIP%"=="1" (
    echo [deploy] Skipping pip install ^(--skip-pip^).
    exit /b 0
)

set "PIP_MIRROR_ARGS="
if defined PIP_INDEX_URL set "PIP_MIRROR_ARGS=-i %PIP_INDEX_URL%"

echo [deploy] Installing backend dependencies from requirements.txt...
"%VENV_PY%" -m pip install --disable-pip-version-check --upgrade pip >nul 2>nul
"%VENV_PY%" -m pip install --disable-pip-version-check %PIP_MIRROR_ARGS% -r "%SCRIPT_DIR%\requirements.txt" || exit /b 1

if "%WITH_DEV%"=="1" (
    if exist "%SCRIPT_DIR%\requirements-dev.txt" (
        echo [deploy] Installing dev dependencies from requirements-dev.txt...
        "%VENV_PY%" -m pip install --disable-pip-version-check %PIP_MIRROR_ARGS% -r "%SCRIPT_DIR%\requirements-dev.txt" || exit /b 1
    )
)

if "%WITH_BROWSER%"=="1" (
    echo [deploy] Installing Playwright Chromium browser runtime...
    "%VENV_PY%" -m playwright install chromium || exit /b 1
)

echo [deploy] [OK] Backend Python dependencies installed.
exit /b 0

:build_frontend
if "%SKIP_FRONTEND%"=="1" (
    echo [deploy] Skipping frontend build ^(--skip-frontend^).
    exit /b 0
)
if not exist "%SCRIPT_DIR%\web" (
    echo [deploy] [WARN] web\ directory not found; skipping frontend build.
    exit /b 0
)

where node >nul 2>nul || (
    echo [deploy] [ERROR] Node.js is required to build web\ frontend ^(or pass --skip-frontend if web\dist already exists^).
    exit /b 1
)
where npm >nul 2>nul || (
    echo [deploy] [ERROR] npm is required to build web\ frontend.
    exit /b 1
)

set "NPM_REG_ARG="
if defined NPM_REGISTRY set "NPM_REG_ARG=--registry=%NPM_REGISTRY%"

pushd "%SCRIPT_DIR%\web" || exit /b 1
set "NEED_NPM=0"
if "%FORCE_NPM%"=="1" set "NEED_NPM=1"
if not exist "node_modules" set "NEED_NPM=1"

if "!NEED_NPM!"=="1" (
    if exist "package-lock.json" (
        echo [deploy] Installing frontend packages ^(npm ci^)...
        call npm ci --no-audit --no-fund %NPM_REG_ARG%
    ) else (
        echo [deploy] Installing frontend packages ^(npm install^)...
        call npm install --no-audit --no-fund %NPM_REG_ARG%
    )
    if errorlevel 1 (
        popd
        exit /b 1
    )
) else (
    echo [deploy] Reusing existing web\node_modules ^(pass --force-npm to reinstall^).
)

echo [deploy] Building frontend assets ^(npm run build^)...
call npm run build
set "BUILD_RC=%ERRORLEVEL%"
popd
if not "%BUILD_RC%"=="0" exit /b %BUILD_RC%

echo [deploy] [OK] Frontend built successfully: web\dist
exit /b 0

:resolve_probe_python
if exist "%VENV_PY%" (
    set "PROBE_PY=%VENV_PY%"
    exit /b 0
)
call :detect_system_python || exit /b 1
set "PROBE_PY=%SYS_PY_CMD%"
exit /b 0

:probe_health
call :resolve_probe_python || exit /b 1
set "PROBE_HOST=%HOST%"
if "%PROBE_HOST%"=="0.0.0.0" set "PROBE_HOST=127.0.0.1"
if "%PROBE_HOST%"=="" set "PROBE_HOST=127.0.0.1"
set "PROBE_PRINT=%~1"
if not defined PROBE_PRINT set "PROBE_PRINT=0"

if "%PROBE_PY%"=="%VENV_PY%" goto :probe_health_venv
%PROBE_PY% -c "import json,sys,urllib.request; u='http://'+sys.argv[1]+':'+sys.argv[2]+'/api/health'; o=urllib.request.build_opener(urllib.request.ProxyHandler({})); r=o.open(u,timeout=1.5); d=json.loads(r.read().decode('utf-8','ignore')); ok=(r.status==200 and isinstance(d,dict) and d.get('ok') and 'db_path' in d); print(json.dumps(d,ensure_ascii=False)) if ok and sys.argv[3]=='1' else None; sys.exit(0 if ok else 1)" "%PROBE_HOST%" "%PORT%" "%PROBE_PRINT%" 2>nul
exit /b %ERRORLEVEL%

:probe_health_venv
"%VENV_PY%" -c "import json,sys,urllib.request; u='http://'+sys.argv[1]+':'+sys.argv[2]+'/api/health'; o=urllib.request.build_opener(urllib.request.ProxyHandler({})); r=o.open(u,timeout=1.5); d=json.loads(r.read().decode('utf-8','ignore')); ok=(r.status==200 and isinstance(d,dict) and d.get('ok') and 'db_path' in d); print(json.dumps(d,ensure_ascii=False)) if ok and sys.argv[3]=='1' else None; sys.exit(0 if ok else 1)" "%PROBE_HOST%" "%PORT%" "%PROBE_PRINT%" 2>nul
exit /b %ERRORLEVEL%

:stop_service
set "STOPPED=0"

if exist "%PID_FILE%" (
    set "OLD_PID="
    set /p OLD_PID=<"%PID_FILE%"
    if defined OLD_PID (
        echo [deploy] Stopping workbench process ^(PID !OLD_PID!^)...
        taskkill /PID !OLD_PID! /T /F >nul 2>nul
        if !ERRORLEVEL!==0 set "STOPPED=1"
    )
    del /f /q "%PID_FILE%" >nul 2>nul
)

call :probe_health 0
if %ERRORLEVEL%==0 (
    echo [deploy] Stopping healthy workbench bound to port %PORT%...
    call :resolve_probe_python || exit /b 1
    if "!PROBE_PY!"=="%VENV_PY%" (
        "%VENV_PY%" -c "import sys; from run_web import _stop_pid_listening_on_port; sys.exit(0 if _stop_pid_listening_on_port(int(sys.argv[1])) else 1)" "%PORT%"
    ) else (
        !PROBE_PY! -c "import sys; from run_web import _stop_pid_listening_on_port; sys.exit(0 if _stop_pid_listening_on_port(int(sys.argv[1])) else 1)" "%PORT%"
    )
    if !ERRORLEVEL!==0 set "STOPPED=1"
)

if "%STOPPED%"=="1" (
    echo [deploy] [OK] Workbench stopped.
) else (
    echo [deploy] No running workbench instance found on port %PORT%.
)
exit /b 0

:start_service
set "RESTART_FLAG=%~1"
call :ensure_runtime_dirs || exit /b 1

if not exist "%VENV_PY%" (
    echo [deploy] .venv not found; running backend dependency installation...
    call :install_python_deps || exit /b 1
)

if "%SKIP_FRONTEND%"=="0" (
    if "%REBUILD%"=="1" (
        call :build_frontend || exit /b 1
    ) else if not exist "%SCRIPT_DIR%\web\dist\index.html" (
        call :build_frontend || exit /b 1
    )
)

set "RUN_ARGS=run_web.py --host %HOST% --port %PORT%"
if "%STRICT_PORT%"=="1" set "RUN_ARGS=%RUN_ARGS% --strict-port"
if "%RESTART_FLAG%"=="1" set "RUN_ARGS=%RUN_ARGS% --restart"
if "%DAEMON%"=="1" (
    set "RUN_ARGS=%RUN_ARGS% --no-browser"
) else if "%NO_BROWSER%"=="1" (
    set "RUN_ARGS=%RUN_ARGS% --no-browser"
)

if "%DAEMON%"=="1" goto :start_daemon

echo [deploy] Launching workbench in foreground: http://%HOST%:%PORT%
"%VENV_PY%" %RUN_ARGS%
exit /b %ERRORLEVEL%

:start_daemon
if "%RESTART_FLAG%"=="1" (
    call :stop_service || exit /b 1
) else (
    call :probe_health 0
    if !ERRORLEVEL!==0 (
        echo [deploy] [OK] Workbench is already running on http://%HOST%:%PORT%
        exit /b 0
    )
)

echo [deploy] Starting workbench in background: http://%HOST%:%PORT%
"%VENV_PY%" -c "import pathlib,subprocess,sys,time,urllib.request; py,host,port,strict,pidf,logf=sys.argv[1],sys.argv[2],int(sys.argv[3]),sys.argv[4]=='1',pathlib.Path(sys.argv[5]),pathlib.Path(sys.argv[6]); args=[py,'run_web.py','--host',host,'--port',str(port),'--no-browser']+(['--strict-port'] if strict else []); lf=open(logf,'ab'); flags=subprocess.CREATE_NEW_PROCESS_GROUP|subprocess.DETACHED_PROCESS; p=subprocess.Popen(args,stdout=lf,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,creationflags=flags); pidf.write_text(str(p.pid)+'\n',encoding='utf-8'); ph='127.0.0.1' if host in ('0.0.0.0','') else host; url='http://'+ph+':'+str(port)+'/api/health'; op=urllib.request.build_opener(urllib.request.ProxyHandler({})); dl=time.monotonic()+12.0; exec('while time.monotonic()<dl:\n if p.poll() is not None:\n  pidf.unlink(missing_ok=True)\n  print(\'[deploy] [ERROR] Workbench exited unexpectedly. Log:\', logf, file=sys.stderr)\n  sys.exit(1)\n try:\n  r=op.open(url,timeout=1.0)\n  if r.status==200:\n   print(\'[deploy] [OK] Workbench is up (PID \' + str(p.pid) + \'): http://\' + host + \':\' + str(port))\n   print(\'[deploy] Log file:\', logf)\n   sys.exit(0)\n except Exception:\n  pass\n time.sleep(0.25)\nprint(\'[deploy] [WARN] Started (PID \' + str(p.pid) + \'), health probe timed out. Log:\', logf)\nsys.exit(0)')" "%VENV_PY%" "%HOST%" "%PORT%" "%STRICT_PORT%" "%PID_FILE%" "%LOG_FILE%"
exit /b %ERRORLEVEL%

:show_status
set "PID_INFO=none"
if exist "%PID_FILE%" (
    set "SAVED_PID="
    set /p SAVED_PID=<"%PID_FILE%"
    if defined SAVED_PID (
        tasklist /FI "PID eq !SAVED_PID!" /NH 2>nul | findstr /R /C:" !SAVED_PID! " >nul 2>nul
        if !ERRORLEVEL!==0 (
            set "PID_INFO=PID !SAVED_PID! (running)"
        ) else (
            set "PID_INFO=stale (!SAVED_PID!)"
        )
    )
)

echo [deploy] Target: http://%HOST%:%PORT% ^| PID file: %PID_INFO%
call :probe_health 1
if %ERRORLEVEL%==0 (
    echo [deploy] [OK] Health check PASSED.
    exit /b 0
) else (
    echo [deploy] [WARN] Health check FAILED: workbench is not responding on http://%HOST%:%PORT%
    exit /b 1
)

:run_checks
call :ensure_venv || exit /b 1

echo [deploy] === [1/3] Python SyntaxWarning gate ^(-W error::SyntaxWarning^) ===
"%VENV_PY%" -W error::SyntaxWarning -c "import pathlib; root=pathlib.Path('.'); ex={'.venv','.git','.backups','__pycache__','node_modules','web','extras','state_data','artifacts','build','dist'}; n=0; [compile(p.read_text(encoding='utf-8',errors='replace'), str(p), 'exec') for p in sorted(root.rglob('*.py')) if not any(part in ex for part in p.parts) and (n:=n+1)]; print(f'Compiled {n} Python files with 0 SyntaxWarnings.')" || exit /b 1

echo [deploy] === [2/3] Backend unit tests ^(unittest discover -s tests^) ===
"%VENV_PY%" -m unittest discover -s tests || exit /b 1

if "%SKIP_FRONTEND%"=="0" (
    if exist "%SCRIPT_DIR%\web" (
        echo [deploy] === [3/3] Frontend TypeScript ^& Vitest suite ===
        pushd "%SCRIPT_DIR%\web" || exit /b 1
        call npx tsc --noEmit
        if errorlevel 1 (
            popd
            exit /b 1
        )
        call npm test
        set "WEB_RC=%ERRORLEVEL%"
        popd
        if not "%WEB_RC%"=="0" exit /b %WEB_RC%
    )
) else (
    echo [deploy] === [3/3] Frontend checks skipped ===
)

echo [deploy] [OK] ALL CHECKS PASSED
exit /b 0
