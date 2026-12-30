$ErrorActionPreference = "Stop"

$RootDir = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$GodotVersion = if ($env:GODOT_VERSION) { $env:GODOT_VERSION } else { "4.8-stable" }
$ToolsDir = if ($env:TOOLS_DIR) { $env:TOOLS_DIR } else { Join-Path $RootDir ".tools\windows" }
$GodotZip = "Godot_v${GodotVersion}_win64.exe.zip"
$GodotExe = Join-Path $ToolsDir "Godot_v${GodotVersion}_win64.exe"
$VenvDir = Join-Path $RootDir ".venv"

Write-Host "[windows-env] Setting up Relay Windows testing environment in $RootDir"
New-Item -ItemType Directory -Force -Path $ToolsDir | Out-Null

if (-not (Test-Path $VenvDir)) {
    python -m venv $VenvDir
}

$PythonExe = Join-Path $VenvDir "Scripts\python.exe"
& $PythonExe -m pip install --upgrade pip -q
& $PythonExe -m pip install -r (Join-Path $RootDir "requirements.txt") -q

if (-not (Test-Path $GodotExe)) {
    Write-Host "[windows-env] Downloading Godot $GodotVersion (Windows win64)..."
    $ZipPath = Join-Path $ToolsDir $GodotZip
    $Url = "https://github.com/godotengine/godot/releases/download/${GodotVersion}/${GodotZip}"
    Invoke-WebRequest -Uri $Url -OutFile $ZipPath
    Expand-Archive -Path $ZipPath -DestinationPath $ToolsDir -Force
    Remove-Item -Force $ZipPath
}

Write-Host "[windows-env] Ready. Godot binary: $GodotExe"
