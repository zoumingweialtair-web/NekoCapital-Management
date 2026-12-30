#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🐱 猫粮守护一号 · 本机 7×24 全时段零延迟常驻实盘模拟守护引擎 (local_24x7_daemon.py)
专为【本机不关机全天候运行】设计：
1. 0.0 秒排队延迟：彻底摆脱 GitHub 免费定时任务的数小时排队积压，在本机内存 7×24 连续值守：
   - 任何市场交易时段 / 美股盘前盘后时段：每 15 秒极速轮询腾讯五档 (Bid1/Ask1) + Yahoo 美股 5m 扩展盘口 (<0.2s/次)；
   - 休市空窗期与周末：自动切入 45 秒低功耗静默休眠 (CPU 占用 ~0.0%)，到点毫秒级自动唤醒！
2. 精准决算时点：
   - 14:35:05 CST -> A股尾盘决断窗 (CN_TAIL)
   - 15:35:05 HKT -> 港股尾盘决断窗 (HK_TAIL)
   - 16:08:20 CST -> 亚太(A+港)双市正式收市净值与三代赛马微信日报 (ASIA_CLOSE_REPORT)
   - 06:30-10:05 ET -> 美股盘前/开盘错杀缺口反转狙击 (GAP_FADE) + 全时段虚拟限价 MA5 止盈
   - 15:35:05 ET  -> 美股尾盘决断窗 (US_TAIL)
   - 16:05:20 ET  -> 美股正式收盘暨三账户日终赛马微信总报 (US_CLOSE_REPORT)
3. 自动云端备份 + 微信无缝送达：
   - 一旦发生任何盘中/尾盘成交或生成收盘日报，自动 git commit & push 同步至 GitHub 云端备份；
   - 若本机配置了 local_config.json 则本机秒级直推微信；否则通过 latest_notification.json 自动触发 GitHub Secrets 在 ~5 秒内送达微信！
4. 单实例互斥锁与自愈状态监控：
   - PID 进程互斥锁 (logs/local_daemon.pid) 杜绝双开重单；
   - 实时输出运行心跳至 local_daemon_status.json 与滚动日志 logs/local_daemon.log。
用法：
  python local_24x7_daemon.py                  # 前台或后台常驻运行 7x24 守护循环
  python local_24x7_daemon.py --status         # 查看本机守护进程实时存活状态、最新心跳与三大账户净值
  python local_24x7_daemon.py --ensure-running # 若未运行则后台静默拉起 (供 Windows 计划任务每5分钟看门狗自愈调用)
  python local_24x7_daemon.py --stop           # 安全停止当前运行中的本机守护进程
"""

import argparse
import ctypes
import datetime
import json
import os
import subprocess
import sys
import time
import traceback
from typing import Dict, List, Optional

import auto_trader as at
import notifier
import portfolio_engine as pe

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

LOG_DIR = os.path.join(pe.BASE_DIR, "logs")
PID_FILE = os.path.join(LOG_DIR, "local_daemon.pid")
LOG_FILE = os.path.join(LOG_DIR, "local_daemon.log")
STATUS_FILE = os.path.join(pe.BASE_DIR, "local_daemon_status.json")
MAX_LOG_BYTES = 5 * 1024 * 1024


def log_msg(msg: str) -> None:
    os.makedirs(LOG_DIR, exist_ok=True)
    ts = pe.get_beijing_now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts} CST] {msg}"
    print(line, flush=True)
    try:
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > MAX_LOG_BYTES:
            bak = LOG_FILE + ".1"
            if os.path.exists(bak):
                os.remove(bak)
            os.replace(LOG_FILE, bak)
        with open(LOG_FILE, "a", encoding="utf-8") as lf:
            lf.write(line + "\n")
    except Exception:
        pass


def is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        exit_code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return bool(ok and exit_code.value == STILL_ACTIVE)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def get_running_daemon_pid() -> Optional[int]:
    if not os.path.exists(PID_FILE):
        return None
    try:
        with open(PID_FILE, "r", encoding="utf-8") as pf:
            pid = int(pf.read().strip())
        if is_pid_running(pid):
            return pid
    except Exception:
        pass
    return None


def stop_running_daemon() -> bool:
    pid = get_running_daemon_pid()
    if not pid:
        print("[LOCAL_DAEMON] 当前没有正在运行的本机守护进程。")
        if os.path.exists(PID_FILE):
            os.remove(PID_FILE)
        return False
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], check=False, capture_output=True)
    else:
        os.kill(pid, 15)
    time.sleep(0.5)
    if os.path.exists(PID_FILE):
        try:
            os.remove(PID_FILE)
        except Exception:
            pass
    log_msg(f"已手动停止本机守护进程 (PID={pid})。")
    return True


def spawn_detached_daemon() -> int:
    existing = get_running_daemon_pid()
    if existing:
        print(f"[LOCAL_DAEMON] 守护进程已在稳定运行中 (PID={existing})，无需重复启动。")
        return existing

    os.makedirs(LOG_DIR, exist_ok=True)
    py_exe = sys.executable
    script_path = os.path.abspath(__file__)

    creationflags = 0
    if os.name == "nt":
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        CREATE_NO_WINDOW = 0x08000000
        creationflags = CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW

    devnull_out = open(os.devnull, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [py_exe, script_path, "--daemon-worker"],
        cwd=pe.BASE_DIR,
        stdin=subprocess.DEVNULL,
        stdout=devnull_out,
        stderr=devnull_out,
        creationflags=creationflags,
        close_fds=False,
    )
    # 等待最多 3 秒确认子进程写入 PID_FILE
    for _ in range(15):
        time.sleep(0.2)
        live_pid = get_running_daemon_pid()
        if live_pid:
            print(f"[LOCAL_DAEMON] 🚀 本机 7×24 零延迟守护进程已在后台成功启动 (PID={live_pid})！")
            return live_pid
    print(f"[LOCAL_DAEMON] 已拉起后台进程 PID={proc.pid}")
    return proc.pid


def git_sync_to_cloud(commit_reason: str) -> bool:
    """将本机最新成交账本、赛马账本、挂单簿及待推送微信信箱实时同步备份至 GitHub"""
    tracked = ["ledger.json", "open_orders.json", "arena"]
    if os.path.exists(notifier.RELAY_OUTBOX_PATH):
        tracked.append("latest_notification.json")
    try:
        subprocess.run(["git", "add", "--"] + tracked, cwd=pe.BASE_DIR, check=False, capture_output=True)
        diff_chk = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=pe.BASE_DIR, check=False)
        if diff_chk.returncode == 0:
            return False

        subprocess.run(["git", "config", "user.name", "NekoCapital-Local-24x7"], cwd=pe.BASE_DIR, check=False)
        subprocess.run(["git", "config", "user.email", "quant-bot@users.noreply.github.com"], cwd=pe.BASE_DIR, check=False)
        bj_ts = pe.get_beijing_now().strftime("%Y-%m-%d %H:%M:%S CST")
        msg = f"🖥️ [Local-24x7 v3.5] {commit_reason} ({bj_ts})"
        subprocess.run(["git", "commit", "-m", msg], cwd=pe.BASE_DIR, check=True, capture_output=True)
        subprocess.run(["git", "pull", "--rebase", "--autostash", "-X", "ours", "origin", "main"], cwd=pe.BASE_DIR, check=False, capture_output=True)
        push_res = subprocess.run(["git", "push", "origin", "HEAD:main"], cwd=pe.BASE_DIR, check=False, capture_output=True)
        if push_res.returncode == 0:
            log_msg(f"☁️ 已同步备份最新账本/通知至 GitHub: {msg}")
            return True
        err_txt = push_res.stderr.decode("utf-8", "ignore")[:220]
        log_msg(f"⚠️ GitHub 云备份推送告警 (code={push_res.returncode}): {err_txt}")
    except Exception as e:
        log_msg(f"⚠️ GitHub 云同步异常: {e}")
    return False


def write_daemon_status(
    started_at: str,
    tick_count: int,
    mode_label: str,
    poll_sec: int,
    quotes_sample: Dict[str, str],
    last_event: str,
) -> None:
    try:
        lg = pe.load_ledger(pe.LEDGER_PATH)
        oo = at.load_open_orders()
        bj_now = pe.get_beijing_now()
        et_now, et_tz = pe.get_us_eastern_now()
        wins = {m: pe.get_market_window_info(m)["phase"] for m in ("CN", "HK", "US")}
        acct_brief = {}
        for m in ("CN", "HK", "US"):
            ac = lg["accounts"][m]
            last_snap = ac["nav_snapshots"][-1] if ac.get("nav_snapshots") else {}
            acct_brief[m] = {
                "cash": ac["cash"],
                "holding_tickers": list(ac["positions"].keys()),
                "last_recorded_equity": last_snap.get("total_equity", ac["initial_capital"]),
                "last_recorded_nav": last_snap.get("nav", 1.0),
                "total_trades": len(ac.get("trade_history", [])),
            }
        payload = {
            "status": "RUNNING",
            "pid": os.getpid(),
            "engine_version": pe.ENGINE_VERSION,
            "started_at": started_at,
            "last_heartbeat_cst": bj_now.strftime("%Y-%m-%d %H:%M:%S CST"),
            "last_heartbeat_et": et_now.strftime(f"%Y-%m-%d %H:%M:%S {et_tz}"),
            "tick_count": tick_count,
            "loop_mode": mode_label,
            "current_poll_interval_sec": poll_sec,
            "market_phases": wins,
            "active_virtual_orders": oo.get("active_order_count", len(oo.get("orders", []))),
            "sample_5level_quotes": quotes_sample,
            "accounts_brief": acct_brief,
            "last_event": last_event,
        }
        with open(STATUS_FILE, "w", encoding="utf-8") as sf:
            json.dump(payload, sf, indent=2, ensure_ascii=False)
    except Exception:
        pass


def collect_watched_tickers(scan_data: Dict) -> List[str]:
    lg = pe.load_ledger(pe.LEDGER_PATH)
    tks: List[str] = []
    for m in ("US", "CN", "HK"):
        tks.extend(list(lg["accounts"][m]["positions"].keys()))
        m_info = scan_data["markets"][m]
        tks.extend([x["ticker"] for x in m_info["broad_benchmarks"]])
        tks.extend([x["ticker"] for x in m_info["dip_buy_signals"]])
        tks.extend([x["ticker"] for x in m_info["above_ma200_eligible_leaders"][:8]])
    oo = at.load_open_orders()
    for od in oo.get("orders", []):
        if od.get("ticker"):
            tks.append(od["ticker"])
    return list(dict.fromkeys(tks))


def run_24x7_forever(active_poll_seconds: int = 15, idle_poll_seconds: int = 45, scan_refresh_seconds: int = 600) -> None:
    existing = get_running_daemon_pid()
    if existing and existing != os.getpid():
        print(f"[ABORT] 已有运行中的本机守护进程 PID={existing}，自动退出防重单。")
        return

    os.makedirs(LOG_DIR, exist_ok=True)
    with open(PID_FILE, "w", encoding="utf-8") as pf:
        pf.write(str(os.getpid()))

    # Windows 防空闲睡眠保活 (允许显示器正常息屏节能，保持后台 CPU 与网络 7x24 唤醒不掉线)
    if os.name == "nt":
        try:
            ES_CONTINUOUS = 0x80000000
            ES_SYSTEM_REQUIRED = 0x00000001
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
        except Exception:
            pass

    started_at = pe.get_beijing_now().strftime("%Y-%m-%d %H:%M:%S CST")
    last_event = f"守护进程启动于 {started_at}"
    log_msg(f"🚀 猫粮守护一号 · 本机 7×24 全时段零延迟守护进程已启动 (PID={os.getpid()}, 交易轮询={active_poll_seconds}s)！")

    # 启动时先拉取一次远端最新账本，完成首轮全市场技术扫描与挂单簿对齐
    try:
        subprocess.run(["git", "pull", "--rebase", "--autostash", "-X", "ours", "origin", "main"], cwd=pe.BASE_DIR, check=False, capture_output=True)
    except Exception:
        pass

    cached_scan: Optional[Dict] = None
    last_scan_ts = 0.0
    tick_count = 0

    while True:
        loop_t0 = time.time()
        tick_count += 1
        try:
            bj_now = pe.get_beijing_now()
            et_now, _ = pe.get_us_eastern_now()
            bj_date = bj_now.strftime("%Y-%m-%d")
            et_date = et_now.strftime("%Y-%m-%d")

            win_cn = pe.get_market_window_info("CN")
            win_hk = pe.get_market_window_info("HK")
            win_us = pe.get_market_window_info("US")

            any_active_market = (
                win_cn["is_open"]
                or win_cn.get("is_pre_market", False)
                or win_hk["is_open"]
                or win_hk.get("is_pre_market", False)
                or win_us["is_open"]
                or win_us.get("is_extended_hours", False)
            )

            exec_log = pe.load_ledger(pe.LEDGER_PATH).get("cloud_exec_log", {})

            # 判断是否刚进入尚未执行的尾盘决算窗或正式收盘日报时点 (精确区分尾盘决算与收盘后日报，杜绝重复触发！)
            need_tail_or_report = (
                (win_cn["is_tail_window"] and f"CN_TAIL_{bj_date}" not in exec_log)
                or (win_hk["is_tail_window"] and f"HK_TAIL_{bj_date}" not in exec_log)
                or (win_us["is_tail_window"] and f"US_TAIL_{et_date}" not in exec_log)
                or (
                    win_hk.get("is_close_report_window")
                    and f"ASIA_CLOSE_REPORT_{bj_date}" not in exec_log
                    and cached_scan is not None
                    and (at.is_real_trading_day(cached_scan, "CN") or at.is_real_trading_day(cached_scan, "HK"))
                )
                or (
                    win_us.get("is_close_report_window")
                    and f"US_CLOSE_REPORT_{et_date}" not in exec_log
                    and cached_scan is not None
                    and at.is_real_trading_day(cached_scan, "US")
                )
            )

            if cached_scan is None or need_tail_or_report:
                reason_tag = "Startup init" if cached_scan is None else "Tail / Close Report milestone"
                log_msg(f"📡 触发全量扫描与窗口决算 ({reason_tag})...")
                exec_trades, pushed_rep = at.run_single_pass(session="auto", dry_run=False)
                scan_file = os.path.join(pe.BASE_DIR, "latest_scan.json")
                if os.path.exists(scan_file):
                    with open(scan_file, "r", encoding="utf-8") as sf:
                        cached_scan = json.load(sf)
                last_scan_ts = time.time()
                if exec_trades or pushed_rep:
                    last_event = f"{bj_now.strftime('%H:%M:%S')} 窗口决算完成: 成交 {len(exec_trades)} 笔, 日报推送={pushed_rep}"
                    log_msg(f"✅ {last_event}")
                    git_sync_to_cloud(f"Milestone ({len(exec_trades)} trades, report={pushed_rep})")
                else:
                    git_sync_to_cloud("Sync orderbook & arena init")

            elif any_active_market and (time.time() - last_scan_ts >= scan_refresh_seconds):
                cached_scan = pe.cmd_scan(include_live_quotes=True)
                with open(os.path.join(pe.BASE_DIR, "latest_scan.json"), "w", encoding="utf-8") as sf:
                    json.dump(cached_scan, sf, indent=2, ensure_ascii=False)
                at.rebuild_virtual_resting_orders(cached_scan, dry_run=False)
                at.update_shadow_attribution(cached_scan, dry_run=False)
                last_scan_ts = time.time()

            # 活跃市场时段：每 15 秒刷实时五档 Bid1/Ask1 盘口执行风控、保本棘轮、限价分批止盈与美股盘前缺口接针
            quotes_sample: Dict[str, str] = {}
            if any_active_market and cached_scan is not None:
                watched = collect_watched_tickers(cached_scan)
                live_quotes = pe.fetch_realtime_quotes(watched)
                for k in list(live_quotes.keys())[:6]:
                    qv = live_quotes[k]
                    quotes_sample[k] = f"Last:{qv['last']} (Bid1:{qv['bid1']}/Ask1:{qv['ask1']})"

                tick_executed: List[Dict] = []
                at.run_realtime_quote_tick(cached_scan, live_quotes, dry_run=False, executed=tick_executed)

                if tick_executed:
                    at.rebuild_virtual_resting_orders(cached_scan, dry_run=False)
                    status_all = pe.cmd_status("ALL", record_snapshot_note=f"本机15s盘口成交x{len(tick_executed)}")
                    title = f"🚨 猫粮守护一号(本机实时) · 五档盘口成交通知 ({bj_now.strftime('%m-%d %H:%M:%S')})"
                    body = at.format_markdown_report(title, status_all, cached_scan, tick_executed, ("CN", "HK", "US"))
                    noti_res = notifier.send_wechat_notification(title, body)
                    tks_str = ",".join(t.get("ticker", "") for t in tick_executed)
                    last_event = f"{bj_now.strftime('%H:%M:%S')} 实时盘口成交: {tks_str} | 微信={noti_res}"
                    log_msg(f"🚨 {last_event}")
                    git_sync_to_cloud(f"Realtime fill: {tks_str}")

                if tick_count % 20 == 0:
                    log_msg(f"💓 盘中15秒盯盘心跳 #{tick_count} | 监控标的={len(watched)} | 盘口样本={quotes_sample}")

            poll_sec = active_poll_seconds if any_active_market else idle_poll_seconds
            mode_lbl = "🟢活跃盘口15秒高频监听中" if any_active_market else "🌙休市空窗低功耗待命(到点秒醒)"
            write_daemon_status(started_at, tick_count, mode_lbl, poll_sec, quotes_sample, last_event)

        except KeyboardInterrupt:
            log_msg("收到退出信号，本机守护进程正常停止。")
            break
        except Exception as err:
            log_msg(f"⚠️ 守护循环异常(已自动捕获继续运行): {err}\n{traceback.format_exc()[-400:]}")
            poll_sec = active_poll_seconds

        elapsed = time.time() - loop_t0
        time.sleep(max(2.0, poll_sec - elapsed))


def print_status() -> None:
    pid = get_running_daemon_pid()
    if os.path.exists(STATUS_FILE):
        with open(STATUS_FILE, "r", encoding="utf-8") as sf:
            st = json.load(sf)
        st["process_alive_now"] = bool(pid and pid == st.get("pid"))
        st["detected_pid"] = pid
        print(json.dumps(st, indent=2, ensure_ascii=False))
    else:
        print(json.dumps({"process_alive_now": bool(pid), "detected_pid": pid, "note": "status file not created yet"}, indent=2, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description="NekoCapital Local 24x7 Zero-Delay Trading Daemon")
    parser.add_argument("--status", action="store_true", help="Print live daemon heartbeat & status JSON")
    parser.add_argument("--ensure-running", action="store_true", help="Spawn detached background daemon if not running")
    parser.add_argument("--stop", action="store_true", help="Stop currently running background daemon")
    parser.add_argument("--restart", action="store_true", help="Restart detached background daemon")
    parser.add_argument("--daemon-worker", action="store_true", help="Internal flag for foreground/detached worker loop")
    parser.add_argument("--poll-seconds", type=int, default=15, help="Active market orderbook polling interval (default 15s)")
    args = parser.parse_args()

    if args.status:
        print_status()
    elif args.stop:
        stop_running_daemon()
    elif args.restart:
        stop_running_daemon()
        spawn_detached_daemon()
    elif args.ensure_running:
        spawn_detached_daemon()
    else:
        run_24x7_forever(active_poll_seconds=args.poll_seconds)


if __name__ == "__main__":
    main()
