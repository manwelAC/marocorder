$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonExe = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $PythonExe)) {
    Write-Host "Virtual environment not found. Creating .venv..." -ForegroundColor Cyan
    python -m venv (Join-Path $ProjectRoot ".venv")
    & $PythonExe -m pip install -r (Join-Path $ProjectRoot "requirements.txt")
}

$env:PYTHONPATH = Join-Path $ProjectRoot "src"
& $PythonExe -m macrocorder.main
