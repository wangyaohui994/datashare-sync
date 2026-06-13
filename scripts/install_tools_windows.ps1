param(
    [switch]$InstallRsync
)

Write-Host "Installing rclone with winget..."
winget install --id Rclone.Rclone --accept-package-agreements --accept-source-agreements

if ($InstallRsync) {
    Write-Host "Installing MSYS2 with winget..."
    winget install --id MSYS2.MSYS2 --accept-package-agreements --accept-source-agreements

    $pacman = "C:\msys64\usr\bin\pacman.exe"
    if (Test-Path $pacman) {
        Write-Host "Installing rsync with MSYS2 pacman..."
        & $pacman -Sy --noconfirm rsync
    } else {
        Write-Warning "MSYS2 pacman was not found at $pacman. Open MSYS2 and install rsync manually with: pacman -Sy rsync"
    }
}

Write-Host "Done. Open a new terminal before running rclone or rsync."
