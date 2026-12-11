$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path

# Use this checkout's .venv; worktrees without one fall back to the main checkout's venv.
$VenvDir = Join-Path $ProjectRoot ".venv"
if (-not (Test-Path (Join-Path $VenvDir "Scripts\python.exe"))) {
    $VenvDir = "C:\Users\micro\projects\macrocorder\.venv"
    Write-Host "No .venv in $ProjectRoot - using $VenvDir" -ForegroundColor Yellow
}
$PythonExe = Join-Path $VenvDir "Scripts\python.exe"
$PyInstaller = Join-Path $VenvDir "Scripts\pyinstaller.exe"
if (-not (Test-Path $PythonExe)) {
    throw "Python not found at $PythonExe - create a .venv first (see README)."
}

if (-not (Test-Path $PyInstaller)) {
    Write-Host "Installing PyInstaller into $VenvDir..." -ForegroundColor Cyan
    & $PythonExe -m pip install pyinstaller
    if ($LASTEXITCODE -ne 0) { throw "pip install pyinstaller failed" }
}

Push-Location $ProjectRoot
try {
    $IconPath = "assets\macrocorder.ico"
    if (-not (Test-Path $IconPath)) {
        Write-Host "Generating $IconPath..." -ForegroundColor Cyan
        & $PythonExe "tools\make_icon.py"
        if ($LASTEXITCODE -ne 0) { throw "Icon generation failed" }
    }

    & $PyInstaller `
        --noconfirm `
        --clean `
        --windowed `
        --onefile `
        --name "Macrocorder" `
        --icon $IconPath `
        --paths "src" `
        --hidden-import "pynput.keyboard._win32" `
        --hidden-import "pynput.mouse._win32" `
        "src\macrocorder\main.py"
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
    Write-Host "`nBuild complete: $ProjectRoot\dist\Macrocorder.exe" -ForegroundColor Green
} finally {
    Pop-Location
}
