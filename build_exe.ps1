param(
    [ValidateSet("onefile", "onedir")]
    [string]$Mode = "onefile"
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectDir

$modeFlag = if ($Mode -eq "onedir") { "--onedir" } else { "--onefile" }
Write-Host "[1/3] 使用 PyInstaller ($Mode / --windowed 无控制台模式) 打包 PvZ-ESP-Overlay ..."

pyinstaller `
  $modeFlag `
  --windowed `
  --clean `
  --noconfirm `
  --name "PvZ-ESP-Overlay" `
  --icon "app.ico" `
  --version-file "version_info.txt" `
  --manifest "app.manifest" `
  --add-data "offsets.json;." `
  --add-data "app.ico;." `
  --hidden-import "win32api" `
  --hidden-import "win32con" `
  --hidden-import "win32gui" `
  --hidden-import "win32process" `
  --hidden-import "pymem" `
  --hidden-import "tkinter" `
  --hidden-import "tkinter.ttk" `
  main.py

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller 打包失败，退出码: $LASTEXITCODE"
}

Write-Host "[2/3] 复制 offsets.json 到输出目录 ..."
if ($Mode -eq "onedir") {
    $outDir = Join-Path $ProjectDir "dist\PvZ-ESP-Overlay"
    Copy-Item -Path (Join-Path $ProjectDir "offsets.json") -Destination (Join-Path $outDir "offsets.json") -Force
    Write-Host "[3/3] 打包完成 (onedir，推荐打包 ZIP 上传 GitHub Releases 以减少误报)："
    Get-Item (Join-Path $outDir "PvZ-ESP-Overlay.exe"), (Join-Path $outDir "offsets.json") |
        Select-Object Name, Length, FullName
} else {
    $outDir = Join-Path $ProjectDir "dist"
    Copy-Item -Path (Join-Path $ProjectDir "offsets.json") -Destination (Join-Path $outDir "offsets.json") -Force
    Write-Host "[3/3] 打包完成 (onefile 单文件)："
    Get-Item (Join-Path $outDir "PvZ-ESP-Overlay.exe"), (Join-Path $outDir "offsets.json") |
        Select-Object Name, Length, FullName
}
