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
  Sets up the environment (if needed) and launches the interactive playable Relay window. The picture is put
  together on the GPU, or on the CPU if that does not work there (-Compositor auto, the default with -Play).
  -Compositor cpu always uses the slower CPU reference. -Bench uses that one unless -Compositor or -Transport
  is given.

.EXAMPLE
  .\run-local-windows.ps1 -Play -Transport gpu
  Plays with shared GPU textures, the GPU compositor and direct GPU present (needs -BuildGdext once, and again
  after an update of sun/gdext; an older build still works, with slower occlusion).
  -Present cpu selects the CPU display path instead; -Present gpu fails rather than falling back to it.

.EXAMPLE
  .\run-local-windows.ps1 -Play -NoOcclusion
  Plays without foreground occlusion, which is on by default and costs frame time.

.EXAMPLE
  .\run-local-windows.ps1 -GodotPath "C:\Tools\Godot.exe"
  Uses an existing local Godot 4 executable instead of downloading Godot 4.8-stable.

.EXAMPLE
  .\run-local-windows.ps1 -Bench -Width 640 -Height 360 -Compositor gpu
  Runs benchmark (uncapped by default; pass -Capped for 60 FPS cap) with the GPU shader compositor into artifacts\phase2 (or -OutDir), validates bench_frames.csv, and writes summary.md.
.EXAMPLE
  .\run-local-windows.ps1 -VerifyPhase2
  Runs the 8-gate Phase 2 Step 2A RTX 3060 Ti verification runner (tools\verify_phase2_step2a_win32.py).
.EXAMPLE
  .\run-local-windows.ps1 -BuildGdext
  Builds the Godot 4.8 D3D12 GDExtension DLL into sun\bin\relay_godot_interop.dll via MSVC.
.EXAMPLE
  .\run-local-windows.ps1 -VerifyPhase2B
  Runs the 9-gate Phase 2 Step 2B dual-GPU RTX 3060 Ti verification runner (tools\verify_phase2_step2b_win32.py).
.EXAMPLE
  .\run-local-windows.ps1 -VerifyPhase3
  Runs the Phase 3 verification runner: occlusion, exit clipping, walks and the 90-degree doorway
  (tools\verify_phase3_win32.py). Frame times are taken at 640x360 and 1920x1080 unless -Resolutions is given.
.EXAMPLE
  .\run-local-windows.ps1 -BuildUnity
  Builds the Unity world Vespera with an installed Unity Editor (adapters\unity\build_win64.ps1). The Editor is
  found by itself; -UnityEditor "D:\...\Unity.exe" or the environment variable UNITY_EDITOR names another one.
  Its plugin for --transport gpu needs a C++ compiler (Visual Studio Build Tools). Without one the player is built
  for the CPU path only.
.EXAMPLE
  .\run-local-windows.ps1 -VerifyUnity
  Checks the built Vespera: conformance, round trips with Sol and Lune, and frame times (tools\verify_unity_win32.py),
  then the GPU path, if the player has the plugin. That part needs Sol's extension (-BuildGdext) too.
  Last come pictures of the doorway and walks through it in both directions, for both Unity pairs.
  The reports go to %TEMP%\relay-unity unless -OutDir is given.
#>
param(
    [string]$GodotPath = "",
    [switch]$Play,
    [switch]$Bench,
    [switch]$VerifyPhase2,
    [switch]$BuildGdext,
    [switch]$VerifyPhase2B,
    [switch]$VerifyPhase3,
    [switch]$BuildUnity,
    [string]$UnityEditor = "",
    [switch]$VerifyUnity,
    [string]$Resolutions = "640x360,1280x720,1920x1080",
    [ValidateSet("auto", "gpu", "cpu")]
    [string]$Compositor = "cpu",
    [ValidateSet("auto", "gpu", "cpu")]
    [string]$Transport = "cpu",
    [ValidateSet("auto", "gpu", "cpu")]
    [string]$Present = "auto",
    [string]$OutDir = "",
    [int]$Width = 640,
    [int]$Height = 360,
    [switch]$Capped,
    [switch]$NoOcclusion,
    [switch]$SkipSetup,
    [switch]$SkipGpuIntegration
)

$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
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

# Shared GPU textures need protocol v0.2 and the GPU compositor. Playing uses that one where it works (ADR-030).
$PathArgs = @()
if (-not $PSBoundParameters.ContainsKey("Compositor")) {
    if ($Play -and $Transport -ne "gpu") { $Compositor = "auto" }
    elseif ($Transport -ne "cpu") { $Compositor = "gpu" }
}
if ($Transport -ne "cpu") { $PathArgs += @("--protocol", "v0.2") }
$PathArgs += @("--transport", $Transport, "--compositor", $Compositor, "--present", $Present)

if ($NoOcclusion) { $PathArgs += "--no-occlusion" }

# 5. Launch interactive playable mode, Phase 1/2 benchmark, OR full Windows test suite
if ($Play) {
    $GodotVersion = if ($env:GODOT_VERSION) { $env:GODOT_VERSION } else { "4.8-stable" }
    $GodotExe = if ($env:GODOT) { $env:GODOT } else { Join-Path $RootDir ".tools\windows\Godot_v${GodotVersion}_win64.exe" }
    $PythonExe = Join-Path $RootDir ".venv\Scripts\python.exe"
    Write-Host "[windows-local] Launching interactive Relay (Sol + Lune, transport=$Transport, compositor=$Compositor, present=$Present)..." -ForegroundColor Green
    & $PythonExe (Join-Path $RootDir "relay.py") --godot $GodotExe @PathArgs
    exit $LASTEXITCODE
}

if ($Bench) {
    $GodotVersion = if ($env:GODOT_VERSION) { $env:GODOT_VERSION } else { "4.8-stable" }
    $GodotExe = if ($env:GODOT) { $env:GODOT } else { Join-Path $RootDir ".tools\windows\Godot_v${GodotVersion}_win64.exe" }
    $PythonExe = Join-Path $RootDir ".venv\Scripts\python.exe"
    $BenchOutDir = if ($OutDir -ne "") {
        $OutDir
    } elseif ($Compositor -eq "gpu") {
        Join-Path $RootDir "artifacts\phase2"
    } else {
        Join-Path $RootDir "artifacts\phase1"
    }
    $CsvPath = Join-Path $BenchOutDir "bench_frames.csv"

    $BenchArgs = @(
        (Join-Path $RootDir "relay.py"),
        "--godot", $GodotExe,
        "--bench"
    )
    $BenchArgs += $PathArgs
    if (-not $Capped) {
        $BenchArgs += "--uncapped"
    }
    $BenchArgs += @("--width", "$Width", "--height", "$Height", "--out-dir", $BenchOutDir)

    $UncappedFlag = -not $Capped
    Write-Host "[windows-local] Running benchmark (${Width}x${Height}, uncapped=$UncappedFlag, transport=$Transport, compositor=$Compositor, present=$Present, out=$BenchOutDir)..." -ForegroundColor Green
    & $PythonExe @BenchArgs
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "[windows-local] Validating $CsvPath..." -ForegroundColor Cyan
    & $PythonExe (Join-Path $RootDir "validate_bench.py") $CsvPath
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "[windows-local] Analyzing $CsvPath..." -ForegroundColor Cyan
    & $PythonExe (Join-Path $RootDir "analyze_bench.py") $CsvPath
    exit $LASTEXITCODE
}

if ($VerifyPhase2) {
    $GodotVersion = if ($env:GODOT_VERSION) { $env:GODOT_VERSION } else { "4.8-stable" }
    $GodotExe = if ($env:GODOT) { $env:GODOT } else { Join-Path $RootDir ".tools\windows\Godot_v${GodotVersion}_win64.exe" }
    $PythonExe = Join-Path $RootDir ".venv\Scripts\python.exe"
    $VerifyOutDir = if ($OutDir -ne "") { $OutDir } else { Join-Path $env:TEMP "relay-phase2-step2a" }
    Write-Host "[windows-local] Running Phase 2 Step 2A verification (${Width}x${Height}, out=$VerifyOutDir)..." -ForegroundColor Green
    & $PythonExe (Join-Path $RootDir "tools\verify_phase2_step2a_win32.py") --godot $GodotExe --width $Width --height $Height --out-dir $VerifyOutDir
    exit $LASTEXITCODE
}

if ($BuildGdext) {
    $GodotVersion = if ($env:GODOT_VERSION) { $env:GODOT_VERSION } else { "4.8-stable" }
    $GodotExe = if ($env:GODOT) { $env:GODOT } else { Join-Path $RootDir ".tools\windows\Godot_v${GodotVersion}_win64.exe" }
    Write-Host "[windows-local] Building Step 2B Godot D3D12 GDExtension DLL..." -ForegroundColor Green
    & (Join-Path $RootDir "sun\gdext\build_win64.ps1") -GodotExe $GodotExe
    exit $LASTEXITCODE
}

if ($VerifyPhase2B) {
    $GodotVersion = if ($env:GODOT_VERSION) { $env:GODOT_VERSION } else { "4.8-stable" }
    $GodotExe = if ($env:GODOT) { $env:GODOT } else { Join-Path $RootDir ".tools\windows\Godot_v${GodotVersion}_win64.exe" }
    $PythonExe = Join-Path $RootDir ".venv\Scripts\python.exe"
    $VerifyOutDir = if ($OutDir -ne "") { $OutDir } else { Join-Path $env:TEMP "relay-phase2-step2b" }
    Write-Host "[windows-local] Running Phase 2 Step 2B dual-GPU verification (resolutions=$Resolutions, out=$VerifyOutDir)..." -ForegroundColor Green
    & $PythonExe (Join-Path $RootDir "tools\verify_phase2_step2b_win32.py") --godot $GodotExe --resolutions $Resolutions --out-dir $VerifyOutDir
    exit $LASTEXITCODE
}

if ($VerifyPhase3) {
    $GodotVersion = if ($env:GODOT_VERSION) { $env:GODOT_VERSION } else { "4.8-stable" }
    $GodotExe = if ($env:GODOT) { $env:GODOT } else { Join-Path $RootDir ".tools\windows\Godot_v${GodotVersion}_win64.exe" }
    $PythonExe = Join-Path $RootDir ".venv\Scripts\python.exe"
    $VerifyOutDir = if ($OutDir -ne "") { $OutDir } else { Join-Path $env:TEMP "relay-phase3" }
    $VerifyResolutions = if ($PSBoundParameters.ContainsKey("Resolutions")) { $Resolutions } else { "640x360,1920x1080" }
    Write-Host "[windows-local] Running Phase 3 verification (resolutions=$VerifyResolutions, out=$VerifyOutDir)..." -ForegroundColor Green
    & $PythonExe (Join-Path $RootDir "tools\verify_phase3_win32.py") --godot $GodotExe --resolutions $VerifyResolutions --out-dir $VerifyOutDir
    exit $LASTEXITCODE
}

if ($BuildUnity) {
    Write-Host "[windows-local] Building the Unity world Vespera..." -ForegroundColor Green
    & (Join-Path $RootDir "adapters\unity\build_win64.ps1") -UnityEditor $UnityEditor
    # With -VerifyUnity too, go on to the checks.
    if ($LASTEXITCODE -ne 0 -or -not $VerifyUnity) { exit $LASTEXITCODE }
}

if ($VerifyUnity) {
    $GodotVersion = if ($env:GODOT_VERSION) { $env:GODOT_VERSION } else { "4.8-stable" }
    $GodotExe = if ($env:GODOT) { $env:GODOT } else { Join-Path $RootDir ".tools\windows\Godot_v${GodotVersion}_win64.exe" }
    $PythonExe = Join-Path $RootDir ".venv\Scripts\python.exe"
    $VerifyOutDir = if ($OutDir -ne "") { $OutDir } else { Join-Path $env:TEMP "relay-unity" }
    $VerifyResolutions = if ($PSBoundParameters.ContainsKey("Resolutions")) { $Resolutions } else { "640x360,1920x1080" }
    Write-Host "[windows-local] Checking the Unity world Vespera (resolutions=$VerifyResolutions, out=$VerifyOutDir)..." -ForegroundColor Green
    & $PythonExe (Join-Path $RootDir "tools\verify_unity_win32.py") --godot $GodotExe --resolutions $VerifyResolutions --out-dir $VerifyOutDir
    exit $LASTEXITCODE
}

$TestArgs = @{}
if ($SkipGpuIntegration) { $TestArgs["SkipGpuIntegration"] = $true }
& (Join-Path $RootDir "environments\windows\run-tests.ps1") @TestArgs
exit $LASTEXITCODE
