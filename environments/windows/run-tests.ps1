param(
    [switch]$SkipGpuIntegration
)

$ErrorActionPreference = "Stop"

$RootDir = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$GodotVersion = if ($env:GODOT_VERSION) { $env:GODOT_VERSION } else { "4.8-stable" }
$ToolsDir = if ($env:TOOLS_DIR) { $env:TOOLS_DIR } else { Join-Path $RootDir ".tools\windows" }
$GodotExe = if ($env:GODOT) { $env:GODOT } else { Join-Path $ToolsDir "Godot_v${GodotVersion}_win64.exe" }
$PythonExe = if ($env:PYTHON) { $env:PYTHON } else { Join-Path $RootDir ".venv\Scripts\python.exe" }
$ArtifactDir = if ($env:ARTIFACT_DIR) { $env:ARTIFACT_DIR } else { Join-Path $RootDir "ci-artifacts\windows" }

New-Item -ItemType Directory -Force -Path $ArtifactDir | Out-Null

Write-Host "=== [Windows Env] 1/31: Geometry & Core Unit Tests ==="
& $PythonExe (Join-Path $RootDir "test_geometry.py") -v
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "=== [Windows Env] 2/31: Phase 1 Supervision & Bench Tool Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase1_supervision.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 3/31: Phase 2 Protocol & Modularity Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase2_protocol.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 4/31: Phase 2 GPU Compositor & Ring FSM Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase2_gpu_compositor.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 5/31: Phase 2 Barcode & GPU Transport Channel Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase2_barcode.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 6/31: Phase 2 Win32 Interop & Dump-Frame Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase2_win32_interop.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 7/31: Phase 2 Step 2A Zero-Copy Producer & Consumer Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase2_step2a.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 8/31: Phase 2 Step 2B GDExtension, gpu_args & Runner Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase2_step2b.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 9/31: Phase 2 Direct GPU Present Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase2_present.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 10/31: Systematic Portal Verification Unit Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_portal_verification_unit.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 11/31: Phase 3 Portal Math & Occlusion Parity Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase3_portal_math.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 12/31: Phase 3 Live Depth, Pitch & Clip-Plane Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase3_live_depth.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 13/31: Phase 3 Foreground Occlusion Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase3_occlusion.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 14/31: Phase 3 Exit Clipping Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase3_exit_clip.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 15/31: Phase 3 Doorway & World-ID Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase3_doorways.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 16/31: Phase 3 Pitch, Camera Pose & Controls Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase3_pitch.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 17/31: Phase 3 90-Degree Doorway, Walk & Picture Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase3_side_doorway.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 18/31: Phase 3 Hardware-Runner Logic Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase3_verifier.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 19/31: Phase 3 Shared Depth Plane Tests (doubles) ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase3_shared_depth.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 20/31: Phase 4A Protocol v1.0 Conformance Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase4a_conformance.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 21/31: Phase 4A Schema, Message & Fuzz Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase4a_protocol.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 22/31: Phase 4A SDK & C Header Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase4a_sdk.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 23/31: Phase 4A Adapter Discovery Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase4a_discovery.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 24/31: Phase 4A Unity Adapter Tests (without Unity) ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase4a_unity.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 25/31: Unity GPU Plugin on WARP (needs a C++ compiler, no Unity) ==="
& (Join-Path $RootDir "adapters\unity\native\build_plugin.ps1") -BuildDir (Join-Path $env:TEMP "relay-unity-plugin-build") -WarpTest
if ($LASTEXITCODE -eq 3) { Write-Host "[Windows Env] Skipped: no C++ compiler" } elseif ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "=== [Windows Env] 26/31: Conformance of Every Windows Adapter ==="
Push-Location $RootDir
try {
    & $PythonExe tools/check_adapters.py --platform windows
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 27/31: Phase 4B Three-World Portal Graph Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_phase4b_three_world.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 28/31: Phase 5 Handoff Fault-Injection Tests ==="
Push-Location $RootDir
try {
    & $PythonExe -m unittest tests/test_handoff_faults.py -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] 29/31: Windows-Only Platform Tests ==="
& $PythonExe -m unittest discover -s (Join-Path $RootDir "tests\windows") -v
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if ($SkipGpuIntegration) {
    Write-Host "=== [Windows Env] 30/31: Skipping interactive GPU integration check (-SkipGpuIntegration) ==="
    exit 0
}

Write-Host "=== [Windows Env] 31/31: End-to-End Integration Check (Godot + Panda3D) ==="
if (-not (Test-Path $GodotExe)) {
    throw "Godot binary not found at $GodotExe. Run environments\windows\setup.ps1 first."
}

Push-Location $ArtifactDir
try {
    & $PythonExe (Join-Path $RootDir "relay.py") --godot $GodotExe --check
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host "=== [Windows Env] PASS (artifacts in $ArtifactDir) ==="
