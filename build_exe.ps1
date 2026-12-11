$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonExe = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$PyInstaller = Join-Path $ProjectRoot ".venv\Scripts\pyinstaller.exe"

if (-not (Test-Path $PyInstaller)) {
    Write-Host "Installing PyInstaller into .venv..." -ForegroundColor Cyan
    & $PythonExe -m pip install pyinstaller
}

Push-Location $ProjectRoot
try {
    & $PyInstaller `
        --noconfirm `
        --clean `
        --windowed `
        --onefile `
        --name "Macrocorder" `
        --paths "src" `
        --hidden-import "pynput.keyboard._win32" `
        --hidden-import "pynput.mouse._win32" `
        "src\macrocorder\main.py"
    Write-Host "`nBuild complete: $ProjectRoot\dist\Macrocorder.exe" -ForegroundColor Green
} finally {
    Pop-Location
}
