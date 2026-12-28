[CmdletBinding()]
param(
    [switch]$SkipBackend,
    [switch]$SkipFrontend
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (Test-Path $VenvPython) {
    $Python = $VenvPython
} else {
    $Python = "python"
}

Push-Location $RepoRoot
try {
    Write-Host "=== [1/3] Python SyntaxWarning gate (-W error::SyntaxWarning) ===" -ForegroundColor Cyan
    $syntaxScript = @'
import pathlib, sys

root = pathlib.Path('.')
exclude_dirs = {
    '.venv', '.git', '.backups', '__pycache__', 'node_modules',
    'web', 'extras',
    'state_data', 'artifacts', 'build', 'dist',
}
checked = 0
for path in sorted(root.rglob('*.py')):
    if any(part in exclude_dirs for part in path.parts):
        continue
    src = path.read_text(encoding='utf-8', errors='replace')
    compile(src, str(path), 'exec')
    checked += 1
print(f'Compiled {checked} Python files with 0 SyntaxWarnings.')
'@
    $syntaxScript | & $Python -W error::SyntaxWarning -
    if ($LASTEXITCODE -ne 0) {
        Write-Error "SyntaxWarning compilation gate failed (exit $LASTEXITCODE)."
        exit $LASTEXITCODE
    }

    if (-not $SkipBackend) {
        Write-Host "=== [2/3] Backend unit tests (unittest discover -s tests) ===" -ForegroundColor Cyan
        & $Python -m unittest discover -s tests
        if ($LASTEXITCODE -ne 0) {
            Write-Error "Backend unit tests failed (exit $LASTEXITCODE)."
            exit $LASTEXITCODE
        }
    } else {
        Write-Host "=== [2/3] Backend unit tests skipped (-SkipBackend) ===" -ForegroundColor Yellow
    }

    if (-not $SkipFrontend) {
        $WebDir = Join-Path $RepoRoot "web"
        if (Test-Path $WebDir) {
            Write-Host "=== [3/3] Frontend TypeScript & unit tests ===" -ForegroundColor Cyan
            Push-Location $WebDir
            try {
                & npx tsc --noEmit
                if ($LASTEXITCODE -ne 0) {
                    Write-Error "Frontend tsc --noEmit failed (exit $LASTEXITCODE)."
                    exit $LASTEXITCODE
                }

                $HasVitestBin = Test-Path (Join-Path $WebDir "node_modules\.bin\vitest.cmd")
                $PkgJsonPath = Join-Path $WebDir "package.json"
                $HasTestScript = $false
                if (Test-Path $PkgJsonPath) {
                    $Pkg = Get-Content $PkgJsonPath -Raw | ConvertFrom-Json
                    if ($null -ne $Pkg.scripts -and $null -ne $Pkg.scripts.test -and -not [string]::IsNullOrWhiteSpace($Pkg.scripts.test)) {
                        $HasTestScript = $true
                    }
                }

                if ($HasVitestBin) {
                    Write-Host "Running frontend vitest suite..." -ForegroundColor Cyan
                    & npx vitest run
                    if ($LASTEXITCODE -ne 0) {
                        Write-Error "Frontend vitest suite failed (exit $LASTEXITCODE)."
                        exit $LASTEXITCODE
                    }
                } elseif ($HasTestScript) {
                    Write-Host "Running frontend npm test..." -ForegroundColor Cyan
                    & npm test
                    if ($LASTEXITCODE -ne 0) {
                        Write-Error "Frontend npm test failed (exit $LASTEXITCODE)."
                        exit $LASTEXITCODE
                    }
                } else {
                    Write-Host "[INFO] Frontend vitest/test script not configured; skipping frontend unit tests." -ForegroundColor Yellow
                }
            } finally {
                Pop-Location
            }
        } else {
            Write-Host "=== [3/3] web/ directory not found; skipping frontend checks ===" -ForegroundColor Yellow
        }
    } else {
        Write-Host "=== [3/3] Frontend checks skipped (-SkipFrontend) ===" -ForegroundColor Yellow
    }

    Write-Host "=== ALL CHECKS PASSED ===" -ForegroundColor Green
} finally {
    Pop-Location
}
