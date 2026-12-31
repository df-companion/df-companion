$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$rootDir = Split-Path -Parent $scriptDir
$portableExe = Join-Path $rootDir "DF Companion.exe"
$venvPyw = Join-Path $rootDir ".venv\Scripts\pythonw.exe"
$venvPy = Join-Path $rootDir ".venv\Scripts\python.exe"
$runPy = Join-Path $rootDir "run.py"
$iconFile = Join-Path $rootDir "df_tracker\ui\assets\df_tracker.ico"
$desktopPath = [Environment]::GetFolderPath("Desktop")
$shortcutPath = Join-Path $desktopPath "DF Companion.lnk"
$legacyShortcutPath = Join-Path $desktopPath "DF Tracker.lnk"

$wsh = New-Object -ComObject WScript.Shell
$shortcut = $wsh.CreateShortcut($shortcutPath)

if (Test-Path $portableExe) {
    $shortcut.TargetPath = $portableExe
    $shortcut.Arguments = ""
    $shortcut.WorkingDirectory = $rootDir
    $shortcut.IconLocation = "$portableExe,0"
    $mode = "portable"
} elseif (Test-Path $runPy) {
    if (-not (Test-Path $venvPyw)) {
        Write-Host "[DF Companion] Setting up virtual environment..."
        $launchBat = Join-Path $rootDir "launch.bat"
        if (Test-Path $launchBat) {
            & cmd /c "`"$launchBat`" --smoke-test"
        }
    }
    if (Test-Path $venvPyw) {
        $shortcut.TargetPath = $venvPyw
        $shortcut.Arguments = "`"$runPy`""
    } elseif (Test-Path $venvPy) {
        $shortcut.TargetPath = $venvPy
        $shortcut.Arguments = "`"$runPy`""
    } else {
        throw "Could not find DF Companion.exe or .venv\Scripts\pythonw.exe in $rootDir"
    }
    $shortcut.WorkingDirectory = $rootDir
    if (Test-Path $iconFile) {
        $shortcut.IconLocation = "$iconFile,0"
    }
    $mode = "source"
} else {
    throw "Could not locate DF Companion.exe or run.py in $rootDir"
}

$shortcut.Description = "DF Companion - Dead Frontier 1 OCR Overlay & Session Companion"
$shortcut.WindowStyle = 1
$shortcut.Save()

if (Test-Path $legacyShortcutPath) {
    Remove-Item $legacyShortcutPath -Force
}

Write-Host "[DF Companion] Created $mode Desktop shortcut: $shortcutPath"
