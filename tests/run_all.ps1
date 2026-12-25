# 全量回归测试入口（T-07）
# 用法：
#   powershell -ExecutionPolicy Bypass -File tests\run_all.ps1
#   powershell -ExecutionPolicy Bypass -File tests\run_all.ps1 -WithGui
# 退出码：0 全部通过；1 有失败。不会修改 data\app.db（各测试用临时库）。

param(
    [switch]$WithGui,
    [switch]$StopOnFail
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "找不到虚拟环境 Python：$python" -ForegroundColor Red
    exit 1
}

$tests = @(
    "tests\test_db_migration.py",
    "tests\test_netguard_gateway.py",
    "tests\test_lease_manager.py",
    "tests\test_browser_flow.py",
    "tests\test_download_lease.py",
    "tests\test_android_modules.py",
    "tests\test_netguard_policy.py",
    "tests\test_android_netlock.py",
    "tests\test_device_guard.py"
)
if ($WithGui) { $tests += "tests\smoke_gui.py" }

$failed = @()
$passed = @()
$started = Get-Date

foreach ($test in $tests) {
    $path = Join-Path $root $test
    if (-not (Test-Path $path)) {
        Write-Host "[SKIP] $test（文件不存在）" -ForegroundColor Yellow
        continue
    }
    Write-Host ""
    Write-Host "==== $test ====" -ForegroundColor Cyan
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    & $python $path
    $code = $LASTEXITCODE
    $sw.Stop()
    if ($code -eq 0) {
        Write-Host "[PASS] $test（$([math]::Round($sw.Elapsed.TotalSeconds,1))s）" -ForegroundColor Green
        $passed += $test
    } else {
        Write-Host "[FAIL] $test（exit=$code）" -ForegroundColor Red
        $failed += $test
        if ($StopOnFail) { break }
    }
}

$elapsed = [math]::Round(((Get-Date) - $started).TotalSeconds, 1)
Write-Host ""
Write-Host "======== 回归结果 ========" -ForegroundColor Cyan
Write-Host "通过 $($passed.Count) 项 / 失败 $($failed.Count) 项 / 用时 ${elapsed}s"
if ($failed.Count -gt 0) {
    Write-Host "失败：$($failed -join ', ')" -ForegroundColor Red
    exit 1
}
Write-Host "全部通过" -ForegroundColor Green
exit 0
