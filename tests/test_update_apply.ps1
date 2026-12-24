# 更新替换实测：把 v1.0 的 onedir 目录当作旧安装目录，
# 用 v1.1.0 的解压目录作为新版本，走 --apply-update 完成替换并核对结果。
# 用法：pwsh -File tests\test_update_apply.ps1
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:TEMP 'mrd_apply_test'
if (Test-Path $root) { Remove-Item $root -Recurse -Force }
New-Item -ItemType Directory $root | Out-Null

Write-Output '[1/5] 解压 v1.0 作为旧安装目录'
Expand-Archive -LiteralPath 'D:\IP下载工具\MultiRegionDownloader_v1.0.zip' -DestinationPath (Join-Path $root 'old') -Force
$oldExe = Get-ChildItem (Join-Path $root 'old') -Recurse -Filter 'MultiRegionDownloader.exe' |
    Select-Object -First 1
if (-not $oldExe) { throw 'v1.0 包里没找到 exe' }
$install = $oldExe.Directory.FullName
$oldHash = (Get-FileHash $oldExe.FullName -Algorithm SHA256).Hash
$oldCount = (Get-ChildItem $install -Recurse -File).Count
Write-Output "      旧目录：$install"
Write-Output "      旧 exe SHA256：$oldHash  文件数：$oldCount"

Write-Output '[2/5] 解压 v1.1.0 作为待替换的新版本'
Expand-Archive -LiteralPath 'D:\IP下载工具\release\MultiRegionDownloader_v1.1.0.zip' -DestinationPath (Join-Path $root 'new') -Force
$newExe = Join-Path $root 'new\MultiRegionDownloader.exe'
$newHash = (Get-FileHash $newExe -Algorithm SHA256).Hash
Write-Output "      新 exe SHA256：$newHash"

Write-Output '[3/5] 用新 exe 执行 --apply-update'
$logFile = Join-Path $env:TEMP 'MultiRegionDownloader_update.log'
if (Test-Path $logFile) { Remove-Item $logFile -Force }
$sw = [Diagnostics.Stopwatch]::StartNew()
$p = Start-Process -FilePath $newExe -ArgumentList '--apply-update', $install, '0' -PassThru
if (-not $p.WaitForExit(180000)) { throw '--apply-update 进程 180 秒未退出' }
Write-Output "      退出码：$($p.ExitCode)  耗时：$([int]$sw.Elapsed.TotalSeconds)s"

Write-Output '[4/5] 核对替换结果'
if (-not (Test-Path $logFile)) { throw '没有生成更新日志' }
Get-Content $logFile | ForEach-Object { "      $_" }
$nowHash = (Get-FileHash (Join-Path $install 'MultiRegionDownloader.exe') -Algorithm SHA256).Hash
$nowCount = (Get-ChildItem $install -Recurse -File).Count
Write-Output "      替换后 exe SHA256：$nowHash  文件数：$nowCount"
if ($nowHash -ne $newHash) { throw '安装目录里的 exe 不是新版本' }

Write-Output '[5/5] 关闭替换后自动启动的程序'
Get-Process -Name 'MultiRegionDownloader' -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -and $_.Path.StartsWith($install) } |
    ForEach-Object { Write-Output "      结束进程 $($_.Id) $($_.Path)"; Stop-Process -Id $_.Id -Force }

Write-Output "PASS  旧 $oldHash -> 新 $nowHash（旧目录文件 $oldCount，新目录文件 $nowCount）"
