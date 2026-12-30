# 🐱 猫粮守护一号 · 一键启动本机 7x24 常驻守护与 Windows 系统级自愈看门狗
$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonExe = (Get-Command python).Source
$DaemonScript = Join-Path $RepoDir "local_24x7_daemon.py"
$TaskName = "NekoCapital_Local_24x7_Watchdog"

Write-Host "[1/2] 正在注册 Windows 系统计划任务看门狗 (每 5 分钟自动巡检保活)..." -ForegroundColor Cyan
$CmdStr = "`"$PythonExe`" `"$DaemonScript`" --ensure-running"
schtasks /Create /TN $TaskName /TR $CmdStr /SC MINUTE /MO 5 /F | Out-Null

Write-Host "[2/2] 正在通过 Windows Task Scheduler 独立宿主服务拉起 7x24 常驻进程..." -ForegroundColor Cyan
schtasks /Run /TN $TaskName | Out-Null
Start-Sleep -Seconds 6

& $PythonExe $DaemonScript --status
