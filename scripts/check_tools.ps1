$ErrorActionPreference = "Continue"

Write-Host "Checking Python..."
python --version

Write-Host ""
Write-Host "Checking rclone..."
if (Get-Command rclone -ErrorAction SilentlyContinue) {
    rclone version
} else {
    Write-Warning "rclone was not found in PATH."
}

Write-Host ""
Write-Host "Checking rsync..."
if (Get-Command rsync -ErrorAction SilentlyContinue) {
    rsync --version
} elseif (Test-Path "C:\msys64\usr\bin\rsync.exe") {
    & "C:\msys64\usr\bin\rsync.exe" --version
} else {
    Write-Warning "rsync was not found. This is only required for mounted-folder mode."
}
