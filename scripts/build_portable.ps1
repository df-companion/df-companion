param(
    [string]$Version = "0.3.1"
)
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$rootDir = Split-Path -Parent $scriptDir
Set-Location $rootDir

$py = Join-Path $rootDir ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    throw "Virtual environment Python not found at $py"
}

Write-Host "[DF Companion] Ensuring icon exists..."
$env:PYTHONPATH = $rootDir
& $py "scripts\generate_icon.py"

Write-Host "[DF Companion] Building portable Windows bundle with PyInstaller..."
& $py -m PyInstaller `
    --noconfirm `
    --clean `
    --onedir `
    --windowed `
    --name "DF Companion" `
    --icon "df_tracker/ui/assets/df_tracker.ico" `
    --add-data "df_tracker/ui/fonts/BebasNeue-Regular.ttf;df_tracker/ui/fonts" `
    --add-data "df_tracker/ui/assets;df_tracker/ui/assets" `
    --add-data "df_tracker/data/df_items.json;df_tracker/data" `
    --collect-data rapidocr_onnxruntime `
    --collect-all onnxruntime `
    run.py

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed with exit code $LASTEXITCODE"
}

$distDir = Join-Path $rootDir "dist\DF Companion"
$scriptsOut = Join-Path $distDir "scripts"
New-Item -ItemType Directory -Force -Path $scriptsOut | Out-Null

Copy-Item (Join-Path $rootDir "install_desktop_shortcut.bat") $distDir -Force
Copy-Item (Join-Path $rootDir "scripts\install_desktop_shortcut.ps1") $scriptsOut -Force
Copy-Item (Join-Path $rootDir "README.md") $distDir -Force
Copy-Item (Join-Path $rootDir "LICENSE") $distDir -Force
Copy-Item (Join-Path $rootDir "CHANGELOG.md") $distDir -Force

$releaseDir = Join-Path $rootDir "release"
New-Item -ItemType Directory -Force -Path $releaseDir | Out-Null
$zipPath = Join-Path $releaseDir "DF-Companion-v$Version-win64-portable.zip"
if (Test-Path $zipPath) {
    Remove-Item $zipPath -Force
}

Write-Host "[DF Companion] Creating portable zip: $zipPath"
Compress-Archive -Path $distDir -DestinationPath $zipPath -CompressionLevel Optimal
$sha256Path = "$zipPath.sha256"
$hash = (Get-FileHash -Path $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
$zipFileName = Split-Path -Leaf $zipPath
"$hash  $zipFileName" | Set-Content -Path $sha256Path -Encoding ascii
Write-Host "[DF Companion] Wrote checksum: $sha256Path"
Write-Host "[DF Companion] Done! Portable zip size: $([math]::Round((Get-Item $zipPath).Length / 1MB, 1)) MB"
