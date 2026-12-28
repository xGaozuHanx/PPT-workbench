# PPT Workbench

[简体中文](./README.md) | **English**

A local workbench for account management, pure-HTTP protocol authentication, security hardening, and automated pipelines.

## Key Features

- **Cycle-Free Layered Architecture (DAG)**: Strict top-down unidirectional dependencies (`workbench -> engines -> adapters -> core`), permanently enforced by AST boundary tests in `tests/test_architecture_boundaries.py`.
- **Dual Execution Plane Isolation**: High-frequency login, 2FA management, Refresh Token rotation, liveness checks, and entitlement/quota/IQ probing run on a zero-Playwright pure-HTTP protocol layer; browser concurrency pools are scheduled strictly on demand for interactive flows.
- **SQLite WAL Local Storage**: Persists accounts, sessions, tasks, and settings in SQLite WAL mode with concurrent reads/writes and online hot backups. All runtime data lives in `state_data/`, `artifacts/`, and `data/`, completely isolated from source control.
- **Configurable Endpoints & Proxies**: External service endpoints, proxy targets, and cache directories can be overridden via environment variables with no hardcoded local paths.

## Project Structure

```text
.
├── core/          # Business-agnostic foundation (models, exceptions, paths, fingerprints, TOTP, HTTP client)
├── adapters/      # External channel adapters (proxy chains, email readers, HeroSMS, token probes, IO parsers)
├── engines/       # Core execution engines (pure-HTTP protocol login, browser registration & auth worker)
├── workbench/     # Application workbench (api / services / jobs / protocol / browser / infra / storage)
├── web/           # Frontend SPA (Vite + React + TypeScript + Tailwind CSS)
├── scripts/       # Quality gate and automation scripts
├── tests/         # Backend unit tests, public-edition hygiene guards, and AST boundary tests
├── deploy.sh      # One-click deployment & lifecycle script (Linux / macOS / Git Bash)
├── deploy.bat     # One-click deployment & lifecycle script (Windows CMD)
├── 启动Web工作台.cmd  # Windows quick launcher (supports --restart)
└── run_web.py     # Sole backend entry point
```

## Quick Start

### Option A: One-Click Deployment (Recommended)

**Windows (CMD / Double-click)**:

```cmd
deploy.bat
```

Common lifecycle commands (Windows):

```cmd
deploy.bat up -d --host 0.0.0.0 --port 18765   & rem Deploy and start in background
deploy.bat install --with-browser              & rem Install deps, build web\dist, and install Chromium
deploy.bat restart -d --rebuild                & rem Rebuild frontend and restart in background
deploy.bat status                              & rem Check running process and /api/health
deploy.bat stop                                & rem Stop running workbench
deploy.bat check                               & rem Run full backend & frontend quality gate
```

**Linux / macOS / Git Bash**:

```bash
chmod +x deploy.sh
./deploy.sh
```

Common lifecycle commands (Linux / macOS):

```bash
./deploy.sh up -d --host 0.0.0.0 --port 18765   # Deploy and start in background
./deploy.sh install --with-browser              # Install deps, build web/dist, and install Playwright Chromium
./deploy.sh restart -d --rebuild                # Rebuild frontend and restart in background
./deploy.sh status                              # Check running process and /api/health
./deploy.sh stop                                # Stop running workbench
./deploy.sh check                               # Run full backend & frontend quality gate
```

### Option B: Manual Setup (Windows PowerShell)

#### 1. Install Backend Dependencies

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

#### 2. Build Frontend Assets

Run on first setup or after frontend changes:

```powershell
Set-Location web
npm install
npm run build
```

#### 3. Launch the Workbench

```powershell
.\.venv\Scripts\python.exe run_web.py
```

To bind a custom port (default `18765`):

```powershell
.\.venv\Scripts\python.exe run_web.py --port 18766
```

On Windows, you can also run `启动Web工作台.cmd` in the repository root (pass `restart` or `--restart` to reload an existing instance).

#### 4. Run Quality Gate Checks

```powershell
powershell -ExecutionPolicy Bypass -File scripts\check.ps1
```

The quality gate verifies:
1. Zero-`SyntaxWarning` Python bytecode compilation across the repository;
2. All backend unit tests, public-edition hygiene guards, and AST architecture boundary checks;
3. Frontend TypeScript type-checking and Vitest unit tests.

## Environment Variables

| Variable | Description |
| --- | --- |
| `VITE_API_TARGET` | Backend proxy target during Vite dev mode (default: `http://127.0.0.1:18765`) |
| `HERO_SMS_BASE_URL` | Custom SMS provider base URL |

## Disclaimer

Please read and understand the following terms carefully before using this project. By downloading, cloning, building, running, modifying, or otherwise using any part of this repository, you agree to be bound by this disclaimer:

1. **Intended Use**: This project is open-sourced strictly for educational study, software architecture research, HTTP protocol analysis, and authorized local testing. It is **strictly prohibited** to use this software for any unlawful activity, unauthorized system access, abusive automated registration, circumventing security controls, commercial abuse, or infringement of third-party rights.
2. **No Warranty & Assumption of Risk**: This software is provided **"AS IS"**, without warranty of any kind, express or implied, including but not limited to warranties of merchantability, fitness for a particular purpose, and non-infringement. Any direct or indirect damages, account suspensions, data loss, financial loss, or legal liabilities arising from the use, misuse, or inability to use this project are solely the responsibility of the user. The authors and contributors assume no liability whatsoever.
3. **Third-Party Compliance**: Users interacting with any third-party website, API, or service must independently ensure full compliance with the respective provider's Terms of Service (ToS), privacy policies, and all applicable local, national, and international laws.
4. **Data & Credential Security**: All configurations, API keys, credentials, and runtime databases are self-hosted and managed exclusively by the user. The authors collect no user data and bear no responsibility for credential leakage or misconfiguration.
5. **No Affiliation & Takedown**: This project is independent and is neither affiliated with nor endorsed by any third-party platform. If any rights holder believes content in this repository is inappropriate or infringing, please open an issue to contact the maintainers for prompt review and removal.
