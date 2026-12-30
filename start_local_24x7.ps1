# 🐱 猫粮守护一号 · 一键启动本机 7x24 常驻守护与 Windows 自愈看门狗
$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonExe = (Get-Command python).Source
$DaemonScript = Join-Path $RepoDir "local_24x7_daemon.py"

Write-Host "[1/2] 正在拉起本机无窗口 7x24 实盘模拟守护进程..." -ForegroundColor Cyan
& $PythonExe $DaemonScript --ensure-running

Write-Host "[2/2] 正在注册 Windows 计划任务每 5 分钟自愈看门狗 (NekoCapital_Local_24x7_Watchdog)..." -ForegroundColor Cyan
$TaskName = "NekoCapital_Local_24x7_Watchdog"
$CmdStr = "`"$PythonExe`" `"$DaemonScript`" --ensure-running"
schtasks /Create /TN $TaskName /TR $CmdStr /SC MINUTE /MO 5 /F | Out-Null
Write-Host "✅ 注册完成！即使关闭编辑器或系统重启登录，看门狗也会自动保活守护进程。" -ForegroundColor Green

& $PythonExe $DaemonScript --status
