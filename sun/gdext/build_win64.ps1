param(
    [string]$GodotExe = "",
    [string]$OutDll = "",
    [string]$BuildDir = "",
    [switch]$WarpTest
)

$ErrorActionPreference = "Stop"

$ScriptDir = $PSScriptRoot
$SunDir = (Resolve-Path (Join-Path $ScriptDir "..")).Path
$RootDir = (Resolve-Path (Join-Path $SunDir "..")).Path

if ($GodotExe -eq "") {
    if ($env:GODOT -and (Test-Path $env:GODOT)) {
        $GodotExe = $env:GODOT
    } else {
        $GodotVersion = if ($env:GODOT_VERSION) { $env:GODOT_VERSION } else { "4.8-stable" }
        $GodotExe = Join-Path $RootDir ".tools\windows\Godot_v${GodotVersion}_win64.exe"
    }
}
if (-not (Test-Path $GodotExe)) {
    throw "Godot executable not found at $GodotExe. Pass -GodotExe or run environments\windows\setup.ps1."
}
$GodotExe = (Resolve-Path $GodotExe).Path

if ($OutDll -eq "") {
    $OutDll = Join-Path $SunDir "bin\relay_godot_interop.dll"
}
$OutDir = Split-Path -Parent $OutDll
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

if ($BuildDir -eq "") {
    $BuildDir = Join-Path $env:TEMP "relay-godot-gdext-build"
}
New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null

$SrcFile = Join-Path $ScriptDir "relay_d3d12_interop.cpp"
if (-not (Test-Path $SrcFile)) {
    throw "Source file not found: $SrcFile"
}

$DumpExe = $GodotExe
if ($GodotExe -match '_win64\.exe$') {
    $ConsoleCandidate = $GodotExe -replace '_win64\.exe$', '_win64_console.exe'
    if (Test-Path $ConsoleCandidate) {
        $DumpExe = $ConsoleCandidate
    }
}

Write-Host "[gdext] Dumping gdextension_interface.h from $DumpExe..."
if ($DumpExe -match '_console\.exe$') {
    Push-Location $BuildDir
    try {
        & $DumpExe --headless --dump-gdextension-interface
        if ($LASTEXITCODE -ne 0) {
            throw "Godot --dump-gdextension-interface exited with code $LASTEXITCODE"
        }
    } finally {
        Pop-Location
    }
} else {
    $DumpProc = Start-Process -FilePath $DumpExe -ArgumentList @("--headless", "--dump-gdextension-interface") -WorkingDirectory $BuildDir -Wait -PassThru -NoNewWindow
    if ($DumpProc.ExitCode -ne 0) {
        throw "Godot --dump-gdextension-interface exited with code $($DumpProc.ExitCode)"
    }
}

$HeaderPath = Join-Path $BuildDir "gdextension_interface.h"
if (-not (Test-Path $HeaderPath)) {
    throw "Expected $HeaderPath after --dump-gdextension-interface, but file was not created."
}

$ObjPath = Join-Path $BuildDir "relay_d3d12_interop.obj"
$ImplibPath = Join-Path $BuildDir "relay_godot_interop.lib"
$ClArgs = @(
    "/nologo",
    "/O2",
    "/LD",
    "/std:c++17",
    "/EHsc",
    "/W3",
    "/I$BuildDir",
    $SrcFile,
    "/Fo:$ObjPath",
    "/Fe:$OutDll",
    "/link",
    "d3d12.lib",
    "dxgi.lib",
    "ole32.lib",
    "/IMPLIB:$ImplibPath"
)

# Runs cl.exe from PATH, or inside the VsDevCmd.bat x64 environment when it is not on PATH.
function Invoke-MsvcCl([string[]]$CompilerArgs) {
    $ClCmd = Get-Command cl.exe -ErrorAction SilentlyContinue
    if ($ClCmd) {
        Write-Host "[gdext] Compiling with cl.exe on PATH..."
        & $ClCmd.Source @CompilerArgs | Out-Host
        if ($LASTEXITCODE -ne 0) {
            throw "cl.exe compilation failed with exit code $LASTEXITCODE"
        }
        return
    }
    $VsWhere = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe"
    if (-not (Test-Path $VsWhere)) {
        throw "cl.exe not on PATH and vswhere.exe not found at $VsWhere. Install Visual Studio Build Tools with C++ workload."
    }
    $VsPath = & $VsWhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if (-not $VsPath) {
        throw "No Visual Studio installation with VC x64 tools found via vswhere.exe."
    }
    $VsDevCmd = Join-Path $VsPath "Common7\Tools\VsDevCmd.bat"
    if (-not (Test-Path $VsDevCmd)) {
        throw "VsDevCmd.bat not found at $VsDevCmd."
    }
    Write-Host "[gdext] Initializing MSVC x64 environment from $VsDevCmd..."
    $BuildCmdFile = Join-Path $BuildDir "build.cmd"
    $QuotedArgs = ($CompilerArgs | ForEach-Object { "`"$_`"" }) -join " "
    $CmdLines = @(
        "@echo off",
        "call `"$VsDevCmd`" -no_logo -arch=amd64 -host_arch=amd64",
        "if errorlevel 1 exit /b %errorlevel%",
        "cl.exe $QuotedArgs",
        "exit /b %errorlevel%"
    )
    $CmdLines | Set-Content -Path $BuildCmdFile -Encoding Ascii
    & cmd.exe /d /s /c "`"$BuildCmdFile`"" | Out-Host
    if ($LASTEXITCODE -ne 0) {
        throw "MSVC compilation failed with exit code $LASTEXITCODE"
    }
}

Invoke-MsvcCl $ClArgs

if (-not (Test-Path $OutDll)) {
    throw "Compilation reported success but output DLL is missing: $OutDll"
}

if ($WarpTest) {
    # Test program and all its by-products stay in $BuildDir, never in sun\bin.
    $WarpExe = Join-Path $BuildDir "test_interop_warp.exe"
    Invoke-MsvcCl @(
        "/nologo",
        "/O2",
        "/std:c++17",
        "/EHsc",
        "/W3",
        "/I$BuildDir",
        (Join-Path $ScriptDir "test_interop_warp.cpp"),
        "/Fo:$(Join-Path $BuildDir 'test_interop_warp.obj')",
        "/Fe:$WarpExe",
        "/link",
        "d3d12.lib",
        "dxgi.lib",
        "ole32.lib",
        "/IMPLIB:$(Join-Path $BuildDir 'test_interop_warp.lib')"
    )
    Write-Host "[gdext] Running D3D12 WARP interop test..."
    & $WarpExe | Out-Host
    if ($LASTEXITCODE -ne 0) {
        throw "WARP interop test failed with exit code $LASTEXITCODE"
    }
}

$GodotMetaDir = Join-Path $SunDir ".godot"
New-Item -ItemType Directory -Force -Path $GodotMetaDir | Out-Null
$ExtListFile = Join-Path $GodotMetaDir "extension_list.cfg"
$ExtEntry = "res://relay_godot_interop.gdextension"
[string[]]$ExtLines = @()
if (Test-Path $ExtListFile) {
    $ExtLines = @(Get-Content -Path $ExtListFile | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne "" })
}
if ($ExtLines -notcontains $ExtEntry) {
    $ExtLines = @($ExtLines) + $ExtEntry
    $Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    $Content = ($ExtLines -join "`n") + "`n"
    [System.IO.File]::WriteAllText($ExtListFile, $Content, $Utf8NoBom)
    Write-Host "[gdext] Registered $ExtEntry in $ExtListFile"
}

$SizeBytes = (Get-Item $OutDll).Length
Write-Host "[gdext] PASS: Built $OutDll ($SizeBytes bytes)" -ForegroundColor Green
exit 0
