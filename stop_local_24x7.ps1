# 🐱 猫粮守护一号 · 一键安全停止本机 7x24 常驻守护与看门狗任务
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonExe = (Get-Command python).Source
$DaemonScript = Join-Path $RepoDir "local_24x7_daemon.py"
$TaskName = "NekoCapital_Local_24x7_Watchdog"

Write-Host "[1/2] 正在移除 Windows 自动自愈计划任务 ($TaskName)..." -ForegroundColor Yellow
schtasks /Delete /TN $TaskName /F 2>$null | Out-Null

Write-Host "[2/2] 正在安全停止本机守护进程..." -ForegroundColor Yellow
& $PythonExe $DaemonScript --stop
Write-Host "✅ 本机守护进程已完全停止。" -ForegroundColor Green
