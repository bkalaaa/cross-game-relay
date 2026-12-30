<#
.SYNOPSIS
  One-command local Windows test environment setup, verification, and launcher for Relay.

.DESCRIPTION
  Sets up a local Python 3.12+ virtual environment (.venv), installs requirements,
  downloads Godot 4.8-stable (win64) into .tools\windows\ if not provided via -GodotPath,
  detects your local GPU hardware, and runs the full Windows test suite (geometry tests,
  Windows-only Win32 supervision tests, and the 78-frame Godot + Panda3D end-to-end check).

.EXAMPLE
  .\run-local-windows.ps1
  Sets up the local Windows environment and runs all tests including relay.py --check.

.EXAMPLE
  .\run-local-windows.ps1 -Play
  Sets up the environment (if needed) and launches the interactive playable Relay window.

.EXAMPLE
  .\run-local-windows.ps1 -GodotPath "C:\Tools\Godot.exe"
  Uses an existing local Godot 4 executable instead of downloading Godot 4.8-stable.
#>
param(
    [string]$GodotPath = "",
    [switch]$Play,
    [switch]$SkipSetup,
    [switch]$SkipGpuIntegration
)

$ErrorActionPreference = "Stop"
$RootDir = $PSScriptRoot

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Relay - Local Windows Test Environment" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

# 1. Verify Python 3.12+ is available
$PyLauncher = Get-Command py -ErrorAction SilentlyContinue
$PythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $PyLauncher -and -not $PythonCmd) {
    Write-Error "Python 3.12 (64-bit) is required. Install it from https://www.python.org/downloads/windows/ and re-run."
    exit 1
}

# 2. Detect local GPU hardware for [HW] vs [SW] provenance
try {
    $Gpus = (Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name) -join ", "
    if ($Gpus -match "Basic Display") {
        Write-Host "[Provenance] [SW] Display Adapter: $Gpus" -ForegroundColor Yellow
    } else {
        Write-Host "[Provenance] [HW] Display Adapter: $Gpus" -ForegroundColor Green
    }
} catch {
    Write-Host "[Provenance] Could not query Win32_VideoController." -ForegroundColor Yellow
}

# 3. Override GODOT env var if user passed -GodotPath
if ($GodotPath -ne "") {
    if (-not (Test-Path $GodotPath)) {
        Write-Error "Specified -GodotPath not found: $GodotPath"
        exit 1
    }
    $env:GODOT = (Resolve-Path $GodotPath).Path
    Write-Host "[windows-local] Using custom Godot executable: $($env:GODOT)"
}

# 4. Run Windows environment setup (venv + requirements + Godot 4.8 win64)
if (-not $SkipSetup) {
    if ($GodotPath -ne "") {
        # Ensure venv + pip packages only (skip Godot download if custom path supplied)
        $VenvDir = Join-Path $RootDir ".venv"
        if (-not (Test-Path $VenvDir)) {
            if ($PyLauncher) { & py -3.12 -m venv $VenvDir } else { & python -m venv $VenvDir }
        }
        $PythonExe = Join-Path $VenvDir "Scripts\python.exe"
        & $PythonExe -m pip install --upgrade pip -q
        & $PythonExe -m pip install -r (Join-Path $RootDir "requirements.txt") -q
    } else {
        & (Join-Path $RootDir "environments\windows\setup.ps1")
    }
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

# 5. Launch interactive playable mode OR run the full Windows test suite
if ($Play) {
    $GodotVersion = if ($env:GODOT_VERSION) { $env:GODOT_VERSION } else { "4.8-stable" }
    $GodotExe = if ($env:GODOT) { $env:GODOT } else { Join-Path $RootDir ".tools\windows\Godot_v${GodotVersion}_win64.exe" }
    $PythonExe = Join-Path $RootDir ".venv\Scripts\python.exe"
    Write-Host "[windows-local] Launching interactive Relay (Sol + Lune)..." -ForegroundColor Green
    & $PythonExe (Join-Path $RootDir "relay.py") --godot $GodotExe
    exit $LASTEXITCODE
}

$TestArgs = @{}
if ($SkipGpuIntegration) { $TestArgs["SkipGpuIntegration"] = $true }
& (Join-Path $RootDir "environments\windows\run-tests.ps1") @TestArgs
exit $LASTEXITCODE
