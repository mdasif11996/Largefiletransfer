$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "Building offline Folder Sync Tool installer..."
python build_release.py
if ($LASTEXITCODE -ne 0) {
    throw "Release build failed with exit code $LASTEXITCODE"
}
