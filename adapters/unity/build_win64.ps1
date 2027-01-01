<#
.SYNOPSIS
  Builds the Unity world Vespera as a Windows player in adapters\unity\build\win64.

.DESCRIPTION
  Use it through .\run-local-windows.bat -BuildUnity. It finds a Unity Editor, copies this project to
  %LOCALAPPDATA%\Relay\unity\<Editor version>, and builds it there in batch mode with the Mono backend. The copy
  keeps the repository clean, and it keeps Unity's large Library folder away from OneDrive, which would upload and
  lock its files. Later builds reuse that folder and are much faster.

  It first compiles the plugin for the GPU path (native\build_plugin.ps1) into that copy. Without a C++ compiler the
  player is built without it, and sends its pictures through the CPU.

  It deletes and replaces files only in folders with the file .relay-unity, which it puts into its own new folders.
  After a complete build it writes build\build.json with a hash of the sources, so that -VerifyUnity can tell whether
  the player belongs to them.
#>
param(
    [string]$UnityEditor = "",
    [int]$TimeoutMinutes = 40
)

$ErrorActionPreference = "Stop"
$ProjectDir = $PSScriptRoot
$WantedVersion = ((Get-Content (Join-Path $ProjectDir "ProjectSettings\ProjectVersion.txt")) -replace "m_EditorVersion:\s*", "" | Select-Object -First 1).Trim()
$UnityCli = if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA "Unity\bin\unity.exe" } else { "" }

function Stop-Build([string]$Message) {
    Write-Host "[unity] FAILED: $Message" -ForegroundColor Red
    exit 1
}

# The Editors that the `unity` command-line tool knows, wherever they are. It is no error if it is missing.
function Get-CliEditors {
    $Cli = $UnityCli
    if (-not $Cli -or -not (Test-Path -LiteralPath $Cli)) {
        $Found = Get-Command "unity.exe" -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        # The Editor itself is called Unity.exe too, and would open its window.
        if (-not $Found -or (Test-Path -LiteralPath (Join-Path (Split-Path -Parent $Found.Path) "Data"))) { return }
        $Cli = $Found.Path
    }
    # Windows PowerShell turns what a program writes to stderr into errors.
    $ErrorActionPreference = "Continue"
    try {
        $Text = (& $Cli editors --installed --format json 2>$null) -join "`n"
        # There can be other text around the JSON, such as a note about a new version.
        $First = $Text.IndexOf("{")
        $Last = $Text.LastIndexOf("}")
        if ($First -lt 0 -or $Last -lt $First) { return }
        $Answer = $Text.Substring($First, $Last - $First + 1) | ConvertFrom-Json
        foreach ($Item in @($Answer.data.items)) { if ($Item.location) { [string]$Item.location } }
    } catch {
        Write-Host "[unity] The list of the unity command-line tool is not readable; looking in the usual folders."
    }
}

function Get-EditorVersion([string]$Exe) {
    $Version = [string](Get-Item -LiteralPath $Exe).VersionInfo.ProductVersion
    foreach ($Text in @($Version, (Split-Path -Leaf (Split-Path -Parent (Split-Path -Parent $Exe))))) {
        if ($Text -match "^(\d+\.\d+\.\d+[a-z]\d+)") { return $Matches[1] }
    }
    return ""
}

function Get-SortKey([string]$Version) {
    if ($Version -match "^(\d+)\.(\d+)\.(\d+)") {
        return "{0:D6}.{1:D4}.{2:D4}" -f [int]$Matches[1], [int]$Matches[2], [int]$Matches[3]
    }
    return ""
}

function Find-Editor {
    foreach ($Given in @(@("-UnityEditor", $UnityEditor), @("The environment variable UNITY_EDITOR", $env:UNITY_EDITOR))) {
        if (-not $Given[1]) { continue }
        foreach ($Path in @($Given[1], (Join-Path $Given[1] "Unity.exe"), (Join-Path $Given[1] "Editor\Unity.exe"))) {
            if (Test-Path -LiteralPath $Path -PathType Leaf) { return (Resolve-Path -LiteralPath $Path).ProviderPath }
        }
        Stop-Build "$($Given[0]) names no Unity Editor: $($Given[1])"
    }
    $Places = @(Get-CliEditors)
    foreach ($Pattern in @("Unity\Hub\Editor\*\Editor\Unity.exe", "Unity*\Editor\Unity.exe")) {
        if ($env:ProgramFiles) {
            $Places += @(Get-ChildItem -Path (Join-Path $env:ProgramFiles $Pattern) -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
        }
    }
    $Places = @($Places | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Sort-Object -Unique)
    # The version that this project was written for, if it is there; otherwise the newest.
    $Best = $Places | Where-Object { (Get-EditorVersion $_) -eq $WantedVersion } | Select-Object -First 1
    if (-not $Best) { $Best = $Places | Sort-Object { Get-SortKey (Get-EditorVersion $_) } | Select-Object -Last 1 }
    return $Best
}

# Names, licences and identifiers of this computer must not end up in a terminal that gets copied into a chat.
function Protect-Line([string]$Line) {
    # Compiler messages can contain such words too ("Invalid token '}'"), and are what one needs to see.
    if ($Line -notmatch "error CS\d+|Shader error|\[relay-build\]" -and
        $Line -match "licens|serial|entitle|token|machine|user ?name|hostname|account") { return }
    $Line = $Line -replace "[\w.+-]+@[\w-]+\.[\w.-]+", "<e-mail>"
    $Line = $Line -replace "\b[A-Z0-9]{1,2}(-[A-Z0-9]{4}){4,}\b", "<serial>"
    if ($env:USERPROFILE) { $Line = $Line -replace ([regex]::Escape($env:USERPROFILE) -replace "\\\\", "[\\/]+"), "%USERPROFILE%" }
    return $Line -replace "\b[A-Z]:[\\/]+Users[\\/]+[^\\/:*?`"'<>|]+", "%USERPROFILE%"
}

function Show-Problems([string]$LogFile) {
    if (-not (Test-Path -LiteralPath $LogFile)) {
        Write-Host "[unity] Unity wrote no log file."
        return
    }
    $Lines = @(Get-Content -LiteralPath $LogFile)
    # A failed refresh of an access token is normal and harmless, so only these two mean that the licence is the problem.
    if ($Lines -match "No valid Unity Editor license found|has not been activated with a valid License") {
        Write-Host "[unity] Unity found no valid licence. Open the Unity Hub, sign in, and add one under" -ForegroundColor Yellow
        Write-Host "        Settings > Licenses (the free Personal licence is enough). Then run this again." -ForegroundColor Yellow
    }
    if ($Lines -match "another Unity instance is running with this project open") {
        Write-Host "[unity] The copy of this project is open in another Unity. Close that one first." -ForegroundColor Yellow
    }
    $Pattern = "\[relay-build\]|error CS\d+|Shader error|Exception:|^Error building|^Aborting batchmode|^Fatal|DirectoryNotFound|No space left|not enough space"
    $Useful = @($Lines | Where-Object { $_ -match $Pattern } | ForEach-Object { Protect-Line $_ } | Select-Object -Unique -First 40)
    if ($Useful.Count -eq 0) { $Useful = @($Lines | Select-Object -Last 25 | ForEach-Object { Protect-Line $_ }) }
    Write-Host "[unity] From the log:"
    $Useful | ForEach-Object { Write-Host "    $_" }
    Write-Host "[unity] The whole log is $LogFile"
    Write-Host "        It can contain your name and identifiers of this computer. Look through it before you share it."
    Write-Host "        If Unity was stopped in the middle of an earlier build, delete %LOCALAPPDATA%\Relay\unity\$Version and build again."
}

function Copy-Folder([string]$From, [string]$To, [string[]]$Options = @()) {
    # robocopy waits and tries again if OneDrive or a virus scanner holds a file. Up to 7 means success.
    & robocopy $From $To /MIR /R:10 /W:1 /NFL /NDL /NJH /NJS /NP @Options | Out-Null
    return $LASTEXITCODE -lt 8
}

# Everything below deletes files in these folders, so they must be new, empty or made by this script.
function Initialize-OwnFolder([string]$Folder) {
    $Marker = Join-Path $Folder ".relay-unity"
    if (Test-Path -LiteralPath $Marker -PathType Leaf) { return }
    if ((Test-Path -LiteralPath $Folder) -and @(Get-ChildItem -LiteralPath $Folder -Force | Select-Object -First 1).Count -gt 0) {
        Stop-Build "$Folder is not empty and was not made by this script (no file .relay-unity in it). Move or delete it, and run this again"
    }
    New-Item -ItemType Directory -Force -Path $Folder | Out-Null
    Set-Content -LiteralPath $Marker -Value "Made by adapters\unity\build_win64.ps1, which deletes and replaces files here." -Encoding ASCII
}

# A hash of everything that goes into the player. tools\verify_unity_win32.py (source_hash) computes the same one.
# Git may check out the same file with other line endings, so those do not count.
function Get-SourceHash {
    $Root = (Get-Item -LiteralPath $ProjectDir).FullName.TrimEnd("\", "/")
    [string[]]$Files = @("build_win64.ps1", "Packages/manifest.json", "ProjectSettings/ProjectVersion.txt",
        "../../sdk/adapter_template/relay_interop.h")  # The plugin includes it.
    $Files += @(Get-ChildItem -LiteralPath (Join-Path $Root "Assets") -Recurse -File -Force |
        Where-Object { $_.Name -notlike "Generated.unity*" } | ForEach-Object { $_.FullName.Substring($Root.Length + 1).Replace("\", "/") })
    $Files += @(Get-ChildItem -LiteralPath (Join-Path $Root "native") -File -Force | ForEach-Object { "native/$($_.Name)" })
    [Array]::Sort($Files, [StringComparer]::Ordinal)
    $Bytes = [Text.Encoding]::GetEncoding(28591)  # One character for each byte.
    $Sha = [Security.Cryptography.SHA256]::Create()
    $List = foreach ($File in $Files) {
        $Text = $Bytes.GetString([IO.File]::ReadAllBytes((Join-Path $Root $File))).Replace("`r`n", "`n")
        "$File $([BitConverter]::ToString($Sha.ComputeHash($Bytes.GetBytes($Text))))`n"
    }
    return [BitConverter]::ToString($Sha.ComputeHash([Text.Encoding]::UTF8.GetBytes(-join $List))).Replace("-", "").ToLowerInvariant()
}

$Editor = Find-Editor
if (-not $Editor) {
    Write-Host "[unity] No Unity Editor was found. One of these helps:" -ForegroundColor Yellow
    Write-Host "  - Unity Hub > Installs > Install Editor, or in this terminal:"
    Write-Host "      & `"`$env:LOCALAPPDATA\Unity\bin\unity.exe`" install $WantedVersion"
    Write-Host "  - if it is installed somewhere else:"
    Write-Host "      .\run-local-windows.bat -BuildUnity -UnityEditor `"D:\Unity\$WantedVersion\Editor\Unity.exe`""
    Stop-Build "no Unity Editor"
}
$Version = Get-EditorVersion $Editor
Write-Host "[unity] Editor $Version at $Editor"
if ((Get-SortKey $Version) -lt (Get-SortKey "2022.3.0")) { Stop-Build "Vespera needs Unity 2022.3 or newer; it is written for $WantedVersion" }
$Support = Join-Path (Split-Path -Parent $Editor) "Data\PlaybackEngines\windowsstandalonesupport"
if (-not (Test-Path -Path (Join-Path $Support "Variations\*mono*"))) {
    Stop-Build "This Editor cannot build for Windows with Mono. In the Unity Hub, choose Installs > $Version > Add modules > Windows Build Support, or install the Editor again"
}

if (-not $env:LOCALAPPDATA) { Stop-Build "the environment variable LOCALAPPDATA is not set" }
$WorkDir = Join-Path $env:LOCALAPPDATA "Relay\unity\$Version"
$Output = Join-Path $ProjectDir "build"
Initialize-OwnFolder $WorkDir
Initialize-OwnFolder $Output
# From here until the new player is complete, -VerifyUnity must not accept the old one.
$Stamp = Join-Path $Output "build.json"
if (Test-Path -LiteralPath $Stamp) { Remove-Item -LiteralPath $Stamp -Force }
$SourceHash = Get-SourceHash
New-Item -ItemType Directory -Force -Path $WorkDir, (Join-Path $WorkDir "Packages"), (Join-Path $WorkDir "ProjectSettings") | Out-Null
$WorkDir = (Resolve-Path -LiteralPath $WorkDir).ProviderPath
if (-not (Copy-Folder (Join-Path $ProjectDir "Assets") (Join-Path $WorkDir "Assets"))) { Stop-Build "cannot copy the project to $WorkDir" }
Copy-Item -LiteralPath (Join-Path $ProjectDir "Packages\manifest.json") -Destination (Join-Path $WorkDir "Packages\manifest.json") -Force
# As if this Editor had made the project, so that it has nothing to convert.
Set-Content -LiteralPath (Join-Path $WorkDir "ProjectSettings\ProjectVersion.txt") -Value "m_EditorVersion: $Version" -Encoding ASCII

# After the copy above, which also removes the plugin of the last build.
$PluginPath = "Plugins\x86_64\relay_unity_interop.dll"
& (Join-Path $ProjectDir "native\build_plugin.ps1") -BuildDir (Join-Path $WorkDir "native") -OutDll (Join-Path $WorkDir "Assets\$PluginPath")
if ($LASTEXITCODE -notin 0, 3) { Stop-Build "the plugin for the GPU path does not compile" }
$HasPlugin = $LASTEXITCODE -eq 0
if (-not $HasPlugin) { Write-Host "[unity] Building a player for the CPU path only (no --transport gpu)." -ForegroundColor Yellow }

$LogFile = Join-Path $WorkDir "relay-build.log"
$Built = Join-Path $WorkDir "build\win64"
$Player = Join-Path $Built "Vespera.exe"
Remove-Item -LiteralPath $LogFile -Force -ErrorAction SilentlyContinue
if (Test-Path -LiteralPath $Built) { Remove-Item -LiteralPath $Built -Recurse -Force }

Write-Host "[unity] Building in $WorkDir. The first time takes several minutes; no window opens."
$Arguments = "-batchmode -accept-apiupdate -buildTarget win64 -projectPath `"$WorkDir`" -executeMethod Relay.RelayBuild.Windows -relayOutput `"$Player`" -logFile `"$LogFile`""
$Started = Get-Date
$Unity = Start-Process -FilePath $Editor -ArgumentList $Arguments -PassThru
$null = $Unity.Handle  # Without this, Windows PowerShell does not know the exit code later.
try {
    # Only the Editor itself: its licensing client keeps running, so Start-Process -Wait would wait for ever.
    while (-not $Unity.WaitForExit(15000)) {
        $Minutes = ((Get-Date) - $Started).TotalMinutes
        Write-Host ("[unity] ... still building after {0:N1} minutes" -f $Minutes)
        if ($Minutes -gt $TimeoutMinutes) {
            Show-Problems $LogFile
            Stop-Build "not finished after $TimeoutMinutes minutes (-TimeoutMinutes of adapters\unity\build_win64.ps1)"
        }
    }
} finally {
    if (-not $Unity.HasExited) { $Unity.Kill() }
}
if ($Unity.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $Player)) {
    Show-Problems $LogFile
    Stop-Build "Unity ended with exit code $($Unity.ExitCode) and $(if (Test-Path -LiteralPath $Player) { 'a' } else { 'no' }) player"
}
$BuiltWith = [string](Get-Content -LiteralPath $LogFile | Where-Object { $_ -match "^\[relay-build\] OK: " } | Select-Object -First 1) -replace "^\[relay-build\] OK: ", ""
Write-Host "[unity] $BuiltWith"
if ($HasPlugin -and -not (Test-Path -LiteralPath (Join-Path $Built "Vespera_Data\$PluginPath"))) {
    Stop-Build "Unity did not put $(Split-Path -Leaf $PluginPath) into the player"
}

$Target = Join-Path $Output "win64"
if (-not (Copy-Folder $Built $Target @("/XD", "*_DoNotShip", "*_ButDontShipItWithYourGame"))) {
    Stop-Build "cannot copy the player to $Target. Close every running Vespera, pause OneDrive if it is syncing, and run this again"
}
@{ source = $SourceHash; unity = $Version; built_with = $BuiltWith; gpu_plugin = $HasPlugin } | ConvertTo-Json | Set-Content -LiteralPath $Stamp -Encoding ASCII
$Path = if ($HasPlugin) { "with the GPU path" } else { "CPU path only" }
Write-Host ("[unity] PASS: {0} ({1}) after {2:N1} minutes" -f (Join-Path $Target "Vespera.exe"), $Path, ((Get-Date) - $Started).TotalMinutes) -ForegroundColor Green
exit 0
