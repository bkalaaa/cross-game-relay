<#
.SYNOPSIS
  Compiles relay_unity_interop.dll, the native plugin of the Unity world Vespera, with Microsoft's C++ compiler.

.DESCRIPTION
  build_win64.ps1 calls it. Exit code 3 means that there is no compiler, 1 that compiling or the test failed.
  -WarpTest also builds and runs test_interop_warp.cpp on Microsoft's software adapter, without a GPU or Unity.
#>
param(
    [Parameter(Mandatory = $true)][string]$BuildDir,
    [string]$OutDll = "",
    [switch]$WarpTest
)

$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null
$BuildDir = (Resolve-Path -LiteralPath $BuildDir).ProviderPath
if (-not $OutDll) { $OutDll = Join-Path $BuildDir "relay_unity_interop.dll" }
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $OutDll) | Out-Null

# cl.exe from PATH, or from the newest Visual Studio (as in sun\gdext\build_win64.ps1). Empty strings if there is none.
$Cl = Get-Command "cl.exe" -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
$VsDevCmd = ""
if (-not $Cl) {
    $VsWhere = if (${env:ProgramFiles(x86)}) { Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe" } else { "" }
    if ($VsWhere -and (Test-Path -LiteralPath $VsWhere)) {
        $VsPath = & $VsWhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath | Select-Object -First 1
        if ($VsPath) { $VsDevCmd = Join-Path $VsPath "Common7\Tools\VsDevCmd.bat" }
    }
    if (-not $VsDevCmd -or -not (Test-Path -LiteralPath $VsDevCmd)) {
        Write-Host "[unity-plugin] No C++ compiler was found. Install the Visual Studio Build Tools with 'Desktop development with C++'." -ForegroundColor Yellow
        exit 3
    }
}

# Without the folders, whose names usually contain the user's.
function Show-Output {
    process { Write-Host "$_".Replace("$PSScriptRoot\", "").Replace("$BuildDir\", "") }
}

function Invoke-Compiler([string[]]$CompilerArgs) {
    if ($Cl) {
        & $Cl.Path @CompilerArgs | Show-Output
    } else {
        # Through the environment, because a batch file would need the code page of the folder names.
        $env:RELAY_VSDEVCMD = $VsDevCmd
        $env:RELAY_CL_ARGS = ($CompilerArgs | ForEach-Object { "`"$_`"" }) -join " "
        & cmd.exe /d /s /c "call `"%RELAY_VSDEVCMD%`" -no_logo -arch=amd64 -host_arch=amd64 && cl.exe %RELAY_CL_ARGS%" | Show-Output
    }
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[unity-plugin] FAILED: cl.exe ended with exit code $LASTEXITCODE" -ForegroundColor Red
        exit 1
    }
}

# /MT: the library must not need the Visual C++ runtime on the computer that runs the player.
$Common = @("/nologo", "/O2", "/MT", "/std:c++17", "/EHsc", "/W4")
Invoke-Compiler ($Common + @(
    "/LD", (Join-Path $PSScriptRoot "relay_unity_interop.cpp"), "/Fo:$(Join-Path $BuildDir 'plugin.obj')", "/Fe:$OutDll",
    "/link", "/MACHINE:X64", "/IMPLIB:$(Join-Path $BuildDir 'plugin.lib')"
))
if (-not (Test-Path -LiteralPath $OutDll)) {
    Write-Host "[unity-plugin] FAILED: the compiler reported success but wrote no $(Split-Path -Leaf $OutDll)" -ForegroundColor Red
    exit 1
}
Write-Host "[unity-plugin] Built $(Split-Path -Leaf $OutDll) ($((Get-Item -LiteralPath $OutDll).Length) bytes)"

if ($WarpTest) {
    $TestExe = Join-Path $BuildDir "test_interop_warp.exe"
    Invoke-Compiler ($Common + @(
        (Join-Path $PSScriptRoot "test_interop_warp.cpp"), "/Fo:$(Join-Path $BuildDir 'test.obj')", "/Fe:$TestExe",
        "/link", "/MACHINE:X64", "/IMPLIB:$(Join-Path $BuildDir 'test.lib')", "d3d11.lib", "d3d12.lib", "dxgi.lib"
    ))
    & $TestExe | Out-Host
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[unity-plugin] FAILED: the WARP test ended with exit code $LASTEXITCODE" -ForegroundColor Red
        exit 1
    }
}
exit 0
