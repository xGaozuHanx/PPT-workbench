#!/usr/bin/env bash
# One-click deployment & lifecycle manager for PPT Workbench
# Supports Linux, macOS, and Windows Git Bash (MSYS2/MinGW).
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

HOST="${WORKBENCH_HOST:-127.0.0.1}"
PORT="${WORKBENCH_PORT:-18765}"
DAEMON=0
NO_BROWSER=0
STRICT_PORT=0
SKIP_FRONTEND=0
SKIP_PIP=0
WITH_BROWSER=0
WITH_DEV=0
REBUILD=0
FORCE_NPM=0

PID_FILE="$SCRIPT_DIR/state_data/workbench.pid"
LOG_FILE="$SCRIPT_DIR/state_data/workbench.log"

log_info()  { printf '[deploy] %s\n' "$*"; }
log_ok()    { printf '[deploy] [OK] %s\n' "$*"; }
log_warn()  { printf '[deploy] [WARN] %s\n' "$*" >&2; }
log_error() { printf '[deploy] [ERROR] %s\n' "$*" >&2; }

die() {
    log_error "$*"
    exit 1
}

usage() {
    cat <<'EOF'
PPT Workbench One-Click Deployment & Service Manager

Usage:
  ./deploy.sh [command] [options]

Commands:
  up (default)   Deploy (venv + pip + frontend build) and start workbench
  install        Deploy dependencies and build frontend only (do not start)
  start          Start workbench (auto-installs if .venv or web/dist is missing)
  restart        Stop existing instance on target port and start again
  stop           Stop background / port-bound workbench process
  status         Show running status and /api/health probe
  build          Install frontend dependencies (if needed) and build web/dist
  check          Run full quality gate (SyntaxWarning + unittest + tsc + vitest)
  help           Show this help message

Options:
  --host HOST       Listen address (default: 127.0.0.1, env: WORKBENCH_HOST)
  --port PORT       Listen port (default: 18765, env: WORKBENCH_PORT)
  -d, --daemon      Run backend in background (writes state_data/workbench.pid & .log)
  --no-browser      Do not open system browser on startup
  --strict-port     Fail instead of auto-shifting if target port is occupied
  --skip-frontend   Skip Node.js / frontend build step
  --skip-pip        Skip Python pip install step (reuse existing .venv)
  --with-browser    Also install Playwright Chromium browser binary
  --dev             Also install requirements-dev.txt
  --rebuild         Force frontend rebuild during start/restart
  --force-npm       Force npm install/ci even if node_modules exists
  -h, --help        Show this help message

Environment Variables:
  WORKBENCH_HOST    Default listen host (default: 127.0.0.1)
  WORKBENCH_PORT    Default listen port (default: 18765)
  PIP_INDEX_URL     Optional PyPI mirror URL (e.g. https://pypi.tuna.tsinghua.edu.cn/simple)
  NPM_REGISTRY      Optional npm registry URL (e.g. https://registry.npmmirror.com)

Examples:
  ./deploy.sh                                  # One-click deploy & start in foreground
  ./deploy.sh up -d --host 0.0.0.0 --port 18765  # Deploy & run in background
  ./deploy.sh install --with-browser           # Deploy only + install Playwright Chromium
  ./deploy.sh restart -d --rebuild             # Rebuild frontend & restart in background
  ./deploy.sh status                           # Check service health
  ./deploy.sh stop                             # Stop running instance
  ./deploy.sh check                            # Run full backend & frontend test suite
EOF
}

is_windows_bash() {
    case "$(uname -s 2>/dev/null || echo '')" in
        MINGW*|MSYS*|CYGWIN*) return 0 ;;
        *) return 1 ;;
    esac
}

detect_system_python() {
    local candidate
    for candidate in python3 python; do
        if command -v "$candidate" >/dev/null 2>&1; then
            if "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
                printf '%s\n' "$candidate"
                return 0
            fi
        fi
    done

    if is_windows_bash && command -v py >/dev/null 2>&1; then
        if py -3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
            printf 'py -3\n'
            return 0
        fi
    fi

    die "Python 3.11+ is required (see pyproject.toml), but no compatible python3/python was found in PATH."
}

venv_python_path() {
    if [[ -x "$SCRIPT_DIR/.venv/bin/python" ]]; then
        printf '%s\n' "$SCRIPT_DIR/.venv/bin/python"
        return 0
    fi
    if [[ -x "$SCRIPT_DIR/.venv/Scripts/python.exe" ]]; then
        printf '%s\n' "$SCRIPT_DIR/.venv/Scripts/python.exe"
        return 0
    fi
    return 1
}

ensure_runtime_dirs() {
    mkdir -p "$SCRIPT_DIR/state_data" "$SCRIPT_DIR/artifacts" "$SCRIPT_DIR/data"
}

ensure_venv() {
    if venv_python_path >/dev/null 2>&1; then
        return 0
    fi

    local sys_py
    sys_py="$(detect_system_python)"
    log_info "Creating Python virtual environment at .venv using: $sys_py"
    if [[ "$sys_py" == "py -3" ]]; then
        py -3 -m venv "$SCRIPT_DIR/.venv"
    else
        "$sys_py" -m venv "$SCRIPT_DIR/.venv"
    fi
    venv_python_path >/dev/null 2>&1 || die "Virtual environment created but python executable not found under .venv"
    log_ok "Virtual environment ready: $(venv_python_path)"
}

install_python_deps() {
    ensure_venv
    if [[ "$SKIP_PIP" -eq 1 ]]; then
        log_info "Skipping pip install (--skip-pip)."
        return 0
    fi

    local py
    py="$(venv_python_path)"

    local -a pip_args=()
    if [[ -n "${PIP_INDEX_URL:-}" ]]; then
        pip_args+=(-i "$PIP_INDEX_URL")
    fi

    log_info "Installing backend dependencies from requirements.txt..."
    "$py" -m pip install --disable-pip-version-check --upgrade pip >/dev/null 2>&1 || true
    "$py" -m pip install --disable-pip-version-check "${pip_args[@]}" -r "$SCRIPT_DIR/requirements.txt"

    if [[ "$WITH_DEV" -eq 1 && -f "$SCRIPT_DIR/requirements-dev.txt" ]]; then
        log_info "Installing dev dependencies from requirements-dev.txt..."
        "$py" -m pip install --disable-pip-version-check "${pip_args[@]}" -r "$SCRIPT_DIR/requirements-dev.txt"
    fi

    if [[ "$WITH_BROWSER" -eq 1 ]]; then
        log_info "Installing Playwright Chromium browser runtime..."
        "$py" -m playwright install chromium
    fi

    log_ok "Backend Python dependencies installed."
}

build_frontend() {
    if [[ "$SKIP_FRONTEND" -eq 1 ]]; then
        log_info "Skipping frontend build (--skip-frontend)."
        return 0
    fi

    if [[ ! -d "$SCRIPT_DIR/web" ]]; then
        log_warn "web/ directory not found; skipping frontend build."
        return 0
    fi

    command -v node >/dev/null 2>&1 || die "Node.js is required to build web/ frontend (or pass --skip-frontend if web/dist already exists)."
    command -v npm >/dev/null 2>&1 || die "npm is required to build web/ frontend."

    local -a npm_extra=()
    if [[ -n "${NPM_REGISTRY:-}" ]]; then
        npm_extra+=(--registry="$NPM_REGISTRY")
    fi

    (
        cd "$SCRIPT_DIR/web"
        if [[ "$FORCE_NPM" -eq 1 || ! -d "node_modules" ]]; then
            if [[ -f "package-lock.json" ]]; then
                log_info "Installing frontend packages (npm ci)..."
                npm ci --no-audit --no-fund "${npm_extra[@]}"
            else
                log_info "Installing frontend packages (npm install)..."
                npm install --no-audit --no-fund "${npm_extra[@]}"
            fi
        else
            log_info "Reusing existing web/node_modules (pass --force-npm to reinstall)."
        fi

        log_info "Building frontend assets (npm run build)..."
        npm run build
    )

    log_ok "Frontend built successfully: web/dist"
}

probe_health() {
    local py probe_host
    py="$(venv_python_path 2>/dev/null || detect_system_python)"
    probe_host="$HOST"
    if [[ "$probe_host" == "0.0.0.0" || -z "$probe_host" ]]; then
        probe_host="127.0.0.1"
    fi

    local py_code='
import json, sys, urllib.request
url = f"http://{sys.argv[1]}:{sys.argv[2]}/api/health"
try:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=1.5) as resp:
        if getattr(resp, "status", 0) != 200:
            sys.exit(1)
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        if isinstance(data, dict) and data.get("ok") and "db_path" in data:
            print(json.dumps(data, ensure_ascii=False))
            sys.exit(0)
except Exception:
    pass
sys.exit(1)
'
    if [[ "$py" == "py -3" ]]; then
        py -3 -c "$py_code" "$probe_host" "$PORT"
    else
        "$py" -c "$py_code" "$probe_host" "$PORT"
    fi
}

stop_service() {
    local stopped=0

    if [[ -f "$PID_FILE" ]]; then
        local pid
        pid="$(tr -d '[:space:]' < "$PID_FILE" || true)"
        if [[ -n "$pid" && "$pid" =~ ^[0-9]+$ ]]; then
            if kill -0 "$pid" 2>/dev/null; then
                log_info "Stopping workbench process (PID $pid)..."
                kill "$pid" 2>/dev/null || true
                local i
                for i in $(seq 1 30); do
                    if ! kill -0 "$pid" 2>/dev/null; then
                        break
                    fi
                    sleep 0.2
                done
                if kill -0 "$pid" 2>/dev/null; then
                    kill -9 "$pid" 2>/dev/null || true
                fi
                stopped=1
            fi
        fi
        rm -f "$PID_FILE"
    fi

    if probe_health >/dev/null 2>&1; then
        log_info "Stopping healthy workbench bound to port $PORT..."
        local py
        py="$(venv_python_path 2>/dev/null || detect_system_python)"
        local stop_code='
import sys
from run_web import _stop_pid_listening_on_port
ok = _stop_pid_listening_on_port(int(sys.argv[1]))
sys.exit(0 if ok else 1)
'
        if [[ "$py" == "py -3" ]]; then
            py -3 -c "$stop_code" "$PORT" && stopped=1 || true
        else
            "$py" -c "$stop_code" "$PORT" && stopped=1 || true
        fi
    fi

    if [[ "$stopped" -eq 1 ]]; then
        log_ok "Workbench stopped."
    else
        log_info "No running workbench instance found on port $PORT."
    fi
}

start_service() {
    local restart_flag="${1:-0}"
    ensure_runtime_dirs

    if ! venv_python_path >/dev/null 2>&1; then
        log_info ".venv not found; running backend dependency installation..."
        install_python_deps
    fi

    if [[ "$SKIP_FRONTEND" -eq 0 && ( "$REBUILD" -eq 1 || ! -f "$SCRIPT_DIR/web/dist/index.html" ) ]]; then
        build_frontend
    fi

    local py
    py="$(venv_python_path)"

    local -a run_args=(run_web.py --host "$HOST" --port "$PORT")
    if [[ "$STRICT_PORT" -eq 1 ]]; then
        run_args+=(--strict-port)
    fi
    if [[ "$restart_flag" -eq 1 ]]; then
        run_args+=(--restart)
    fi

    # Auto-disable browser opening for daemon mode or headless SSH/Linux sessions
    if [[ "$DAEMON" -eq 1 || "$NO_BROWSER" -eq 1 ]]; then
        run_args+=(--no-browser)
    elif ! is_windows_bash && [[ "$(uname -s 2>/dev/null || echo '')" != "Darwin" && -z "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" ]]; then
        run_args+=(--no-browser)
    fi

    if [[ "$DAEMON" -eq 1 ]]; then
        if [[ "$restart_flag" -eq 1 ]]; then
            stop_service
        elif probe_health >/dev/null 2>&1; then
            log_ok "Workbench is already running on http://${HOST}:${PORT}"
            return 0
        fi

        log_info "Starting workbench in background: http://${HOST}:${PORT}"
        nohup "$py" "${run_args[@]}" >>"$LOG_FILE" 2>&1 < /dev/null &
        local bg_pid=$!
        printf '%s\n' "$bg_pid" > "$PID_FILE"

        local i
        for i in $(seq 1 40); do
            if ! kill -0 "$bg_pid" 2>/dev/null; then
                rm -f "$PID_FILE"
                log_error "Workbench process exited unexpectedly. Recent log output:"
                tail -n 30 "$LOG_FILE" >&2 || true
                exit 1
            fi
            if probe_health >/dev/null 2>&1; then
                log_ok "Workbench is up (PID $bg_pid): http://${HOST}:${PORT}"
                log_info "Log file: $LOG_FILE"
                return 0
            fi
            sleep 0.25
        done

        log_warn "Workbench started (PID $bg_pid), but health check did not respond within 10s. Check log: $LOG_FILE"
        return 0
    fi

    log_info "Launching workbench in foreground: http://${HOST}:${PORT}"
    exec "$py" "${run_args[@]}"
}

show_status() {
    local pid_info="none"
    if [[ -f "$PID_FILE" ]]; then
        local pid
        pid="$(tr -d '[:space:]' < "$PID_FILE" || true)"
        if [[ -n "$pid" && "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null; then
            pid_info="PID $pid (running)"
        else
            pid_info="stale ($pid)"
        fi
    fi

    log_info "Target: http://${HOST}:${PORT} | PID file: $pid_info"
    local health_json
    if health_json="$(probe_health)"; then
        log_ok "Health check PASSED: $health_json"
        return 0
    else
        log_warn "Health check FAILED: workbench is not responding on http://${HOST}:${PORT}"
        return 1
    fi
}

run_checks() {
    ensure_venv
    local py
    py="$(venv_python_path)"

    log_info "=== [1/3] Python SyntaxWarning gate (-W error::SyntaxWarning) ==="
    "$py" -W error::SyntaxWarning - <<'PY'
import pathlib

root = pathlib.Path('.')
exclude_dirs = {
    '.venv', '.git', '.backups', '__pycache__', 'node_modules',
    'web', 'extras', 'state_data', 'artifacts', 'build', 'dist',
}
checked = 0
for path in sorted(root.rglob('*.py')):
    if any(part in exclude_dirs for part in path.parts):
        continue
    src = path.read_text(encoding='utf-8', errors='replace')
    compile(src, str(path), 'exec')
    checked += 1
print(f"Compiled {checked} Python files with 0 SyntaxWarnings.")
PY

    log_info "=== [2/3] Backend unit tests (unittest discover -s tests) ==="
    "$py" -m unittest discover -s tests

    if [[ "$SKIP_FRONTEND" -eq 0 && -d "$SCRIPT_DIR/web" ]]; then
        log_info "=== [3/3] Frontend TypeScript & Vitest suite ==="
        (
            cd "$SCRIPT_DIR/web"
            npx tsc --noEmit
            npm test
        )
    else
        log_info "=== [3/3] Frontend checks skipped ==="
    fi

    log_ok "ALL CHECKS PASSED"
}

COMMAND="up"
if [[ $# -gt 0 ]]; then
    case "$1" in
        up|deploy|install|start|restart|stop|status|build|check|help)
            COMMAND="$1"
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
    esac
fi

while [[ $# -gt 0 ]]; do
    case "$1" in
        --host)
            [[ $# -ge 2 ]] || die "--host requires a value"
            HOST="$2"
            shift 2
            ;;
        --port)
            [[ $# -ge 2 ]] || die "--port requires a value"
            PORT="$2"
            shift 2
            ;;
        -d|--daemon)
            DAEMON=1
            shift
            ;;
        --no-browser)
            NO_BROWSER=1
            shift
            ;;
        --strict-port)
            STRICT_PORT=1
            shift
            ;;
        --skip-frontend)
            SKIP_FRONTEND=1
            shift
            ;;
        --skip-pip)
            SKIP_PIP=1
            shift
            ;;
        --with-browser)
            WITH_BROWSER=1
            shift
            ;;
        --dev)
            WITH_DEV=1
            shift
            ;;
        --rebuild)
            REBUILD=1
            shift
            ;;
        --force-npm)
            FORCE_NPM=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            die "Unknown argument: $1 (run './deploy.sh --help' for usage)"
            ;;
    esac
done

case "$COMMAND" in
    help)
        usage
        ;;
    install|deploy)
        ensure_runtime_dirs
        install_python_deps
        build_frontend
        log_ok "Deployment complete. Run './deploy.sh start' or './deploy.sh start -d' to launch."
        ;;
    up)
        ensure_runtime_dirs
        install_python_deps
        build_frontend
        start_service 0
        ;;
    start)
        start_service 0
        ;;
    restart)
        start_service 1
        ;;
    stop)
        stop_service
        ;;
    status)
        show_status
        ;;
    build)
        build_frontend
        ;;
    check)
        run_checks
        ;;
    *)
        die "Unsupported command: $COMMAND"
        ;;
esac
