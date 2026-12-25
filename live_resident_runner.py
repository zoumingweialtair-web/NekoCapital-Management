#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🐱 猫粮守护一号 · GitHub Actions / 云主机盘中 15 秒驻留实时监听与五班接力引擎 (live_resident_runner.py)
设计目标：
- 彻底突破传统 GitHub Actions 定时任务“只能几十分钟跑一次快照”的局限！
- 每个班次启动后在容器内存中常驻运行 (最长 5.2 小时 < GitHub 单 Job 6 小时上限)，每 15 秒直连腾讯五档盘口 + Yahoo 美股盘前盘后扩展价：
  1) 亚太早盘班 (asia_am): 北京 09:15 - 12:05 (覆盖港股POS竞价、A股/港股整个上午连续竞价)
  2) 亚太午盘及双收盘决算班 (asia_pm): 北京 12:55 - 16:20 (覆盖 A股午盘、14:35-15:00 A股尾盘决算、15:35-16:08 港股尾盘决算与亚太收盘微信日报)
  3) 美股盘前错杀狙击班 (us_pre): 美东 04:05 - 09:28 (覆盖美股盘前 5.4 小时扩展交易、盘前 MA5 限价止盈与 GAP_FADE 错杀接针)
  4) 美股常规早午盘班 (us_rth1): 美东 09:28 - 14:30 (覆盖美股开盘跳空窗与早午盘连续盯盘)
  5) 美股尾盘决算及盘后监听班 (us_rth2_post): 美东 14:30 - 19:55 (覆盖 15:35-16:00 ET 美股尾盘决算、日终赛马总报推送与盘后财报异动止盈)
- 关键工程特性：
  * 防限流双层架构：每 10 分钟刷新一次日线技术算子 (MA200/MA5/RSI2/ATR/状态分)；每 15 秒仅批量请求一次轻量级实时五档盘口 (<0.2s)！
  * 秒级落盘与微信直推：驻留循环中任何一秒只要发生真实买卖成交，当场推送微信成交通知，并立即调用 git commit & push 实时落库防丢单！
  * 节假日智能早退：若检测到当前班次负责的所有市场均处于节假日休市且无待补推日报，完成一次巡检后自动优雅退出，零算力浪费！
"""

import argparse
import datetime
import json
import os
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple

import auto_trader as at
import notifier
import portfolio_engine as pe

sys.stdout.reconfigure(encoding="utf-8")


def git_commit_and_push_if_changed(commit_reason: str, dry_run: bool = False) -> bool:
    """
    仅当真实账本/赛马账本/虚拟挂单簿发生变化时才执行 git commit & push (忽略纯时间戳变化的 latest_scan.json，保持提交历史干净)。
    仅在设置了 --git-sync (例如 GitHub Actions 容器内) 时启用。
    """
    if dry_run:
        return False
    tracked = ["ledger.json", "open_orders.json", "arena"]
    try:
        subprocess.run(["git", "add", "--"] + tracked, cwd=pe.BASE_DIR, check=False, capture_output=True)
        diff_chk = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=pe.BASE_DIR, check=False)
        if diff_chk.returncode == 0:
            return False  # 无真实账本或挂单变化，不产生空提交

        subprocess.run(["git", "config", "user.name", "NekoCapital-Quant-Bot"], cwd=pe.BASE_DIR, check=False)
        subprocess.run(["git", "config", "user.email", "quant-bot@users.noreply.github.com"], cwd=pe.BASE_DIR, check=False)
        bj_ts = pe.get_beijing_now().strftime("%Y-%m-%d %H:%M:%S CST")
        msg = f"⚡ [Live-v3.5] {commit_reason} ({bj_ts})"
        subprocess.run(["git", "commit", "-m", msg], cwd=pe.BASE_DIR, check=True, capture_output=True)
        subprocess.run(["git", "pull", "--rebase", "origin", "main"], cwd=pe.BASE_DIR, check=False, capture_output=True)
        push_res = subprocess.run(["git", "push", "origin", "HEAD:main"], cwd=pe.BASE_DIR, check=False, capture_output=True)
        if push_res.returncode == 0:
            print(f"[GIT_SYNC] 已实时推送最新账本至 GitHub: {msg}")
            return True
        print(f"[GIT_SYNC_WARN] git push 返回码 {push_res.returncode}: {push_res.stderr.decode('utf-8', 'ignore')[:200]}")
    except Exception as e:
        print(f"[GIT_SYNC_ERR] {e}")
    return False


def resolve_shift_end_utc(shift: str, max_minutes: float) -> Tuple[str, datetime.datetime]:
    """
    根据当前真实北京/美东时钟自动识别所属班次与该班次的自然收工时间 (绝不超过 max_minutes 安全上限)。
    """
    utc_now = datetime.datetime.now(datetime.timezone.utc)
    hard_deadline = utc_now + datetime.timedelta(minutes=max_minutes)
    bj = pe.get_beijing_now(utc_now)
    et, _ = pe.get_us_eastern_now(utc_now)
    bj_hm = bj.hour * 60 + bj.minute
    et_hm = et.hour * 60 + et.minute

    if shift == "auto":
        if bj.weekday() < 5 and (9 * 60 <= bj_hm < 12 * 60 + 10):
            shift = "asia_am"
        elif bj.weekday() < 5 and (12 * 60 + 10 <= bj_hm < 16 * 60 + 16):
            shift = "asia_pm"
        elif et.weekday() < 5 and (3 * 60 + 50 <= et_hm < 9 * 60 + 27):
            shift = "us_pre"
        elif et.weekday() < 5 and (9 * 60 + 27 <= et_hm < 14 * 60 + 25):
            shift = "us_rth1"
        elif et.weekday() < 5 and (14 * 60 + 25 <= et_hm <= 20 * 60 + 10):
            shift = "us_rth2_post"
        else:
            shift = "catchup_once"

    if shift == "asia_am":
        target_bj = bj.replace(hour=12, minute=5, second=0, microsecond=0)
        nat_end = target_bj.astimezone(datetime.timezone.utc)
    elif shift == "asia_pm":
        target_bj = bj.replace(hour=16, minute=18, second=0, microsecond=0)
        nat_end = target_bj.astimezone(datetime.timezone.utc)
    elif shift == "us_pre":
        target_et = et.replace(hour=9, minute=27, second=0, microsecond=0)
        nat_end = target_et.astimezone(datetime.timezone.utc)
    elif shift == "us_rth1":
        target_et = et.replace(hour=14, minute=28, second=0, microsecond=0)
        nat_end = target_et.astimezone(datetime.timezone.utc)
    elif shift == "us_rth2_post":
        target_et = et.replace(hour=19, minute=55, second=0, microsecond=0)
        nat_end = target_et.astimezone(datetime.timezone.utc)
    else:
        nat_end = utc_now + datetime.timedelta(seconds=5)

    if nat_end <= utc_now:
        nat_end = utc_now + datetime.timedelta(seconds=5)
    return shift, min(hard_deadline, nat_end)


def collect_watched_tickers(scan_data: Dict) -> List[str]:
    """收集需要每 15 秒高频拉取五档盘口的核心关注标的 (所有当前持仓 + 虚拟条件挂单标的 + 急跌/缺口候选)"""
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


def run_resident_loop(
    shift: str = "auto",
    max_minutes: float = 310.0,
    poll_seconds: int = 15,
    scan_refresh_seconds: int = 600,
    git_sync: bool = False,
    dry_run: bool = False,
) -> None:
    resolved_shift, deadline_utc = resolve_shift_end_utc(shift, max_minutes)
    bj_start = pe.get_beijing_now()
    et_start, et_tz = pe.get_us_eastern_now()
    print(
        f"[RESIDENT_START] Shift={resolved_shift} | Poll={poll_seconds}s | "
        f"BJ={bj_start.strftime('%Y-%m-%d %H:%M:%S')} | ET={et_start.strftime('%Y-%m-%d %H:%M:%S')} {et_tz} | "
        f"DeadlineUTC={deadline_utc.strftime('%Y-%m-%d %H:%M:%S')}"
    )

    # 启动首轮：执行一次完整全市场日线指标扫描 + 尾盘/补结算检查 + 初始化平行赛马场与虚拟挂单簿
    executed_init, _ = at.run_single_pass(session="auto", dry_run=dry_run)
    if git_sync:
        reason_init = f"Trade fill ({len(executed_init)})" if executed_init else f"Shift {resolved_shift} init sync"
        git_commit_and_push_if_changed(reason_init, dry_run=dry_run)

    if resolved_shift == "catchup_once" or max_minutes <= 0.2:
        print("[RESIDENT_EXIT] 非驻留时段或单次巡检完成，优雅退出。")
        return

    with open(os.path.join(pe.BASE_DIR, "latest_scan.json"), "r", encoding="utf-8") as sf:
        cached_scan = json.load(sf)
    last_scan_ts = time.time()

    # 节假日休市智能检测：若该班次对应市场今日均非交易日，直接早退节省 GitHub Actions 额度
    if resolved_shift in ("asia_am", "asia_pm"):
        if (not at.is_real_trading_day(cached_scan, "CN")) and (not at.is_real_trading_day(cached_scan, "HK")):
            # 注意：若仍在 09:30 开盘前，Yahoo 当日 bar 可能尚未刷出，等到 09:36 后再判断节假日早退
            bj_hm = bj_start.hour * 60 + bj_start.minute
            if bj_hm >= 9 * 60 + 38:
                print("[RESIDENT_HOLIDAY] 检测到今日 A股 与 港股 均无当日交易 K 线(节假日休市)，智能早退！")
                return
    elif resolved_shift in ("us_rth1", "us_rth2_post"):
        et_hm = et_start.hour * 60 + et_start.minute
        if (not at.is_real_trading_day(cached_scan, "US")) and et_hm >= 9 * 60 + 38:
            print("[RESIDENT_HOLIDAY] 检测到今日 美股 无当日交易 K 线(节假日休市)，智能早退！")
            return
    elif resolved_shift == "us_pre":
        if not at.is_real_trading_day(cached_scan, "US"):
            print("[RESIDENT_HOLIDAY] 检测到今日为美股法定假日，盘前驻留智能早退！")
            return

    tick_idx = 0
    while datetime.datetime.now(datetime.timezone.utc) < deadline_utc:
        time.sleep(max(3, poll_seconds))
        tick_idx += 1
        now_ts = time.time()
        bj_now = pe.get_beijing_now()
        et_now, _ = pe.get_us_eastern_now()
        bj_date = bj_now.strftime("%Y-%m-%d")
        et_date = et_now.strftime("%Y-%m-%d")

        try:
            # 1. 每 10 分钟 (或刚踏入任意市场尾盘决算窗且尚未执行当日尾盘决算时) 刷新一次完整技术指标扫描
            win_cn = pe.get_market_window_info("CN")
            win_hk = pe.get_market_window_info("HK")
            win_us = pe.get_market_window_info("US")
            exec_log = pe.load_ledger(pe.LEDGER_PATH).get("cloud_exec_log", {})

            entering_unrun_tail = (
                (win_cn["is_tail_window"] and f"CN_TAIL_{bj_date}" not in exec_log)
                or (win_hk["is_tail_window"] and (f"HK_TAIL_{bj_date}" not in exec_log or f"ASIA_CLOSE_REPORT_{bj_date}" not in exec_log))
                or (win_us["is_tail_window"] and (f"US_TAIL_{et_date}" not in exec_log or f"US_CLOSE_REPORT_{et_date}" not in exec_log))
            )

            if entering_unrun_tail:
                print(f"[RESIDENT_TAIL] 踏入尾盘决算窗口，执行三代策略尾盘决算与收盘报告...")
                exec_tail, _ = at.run_single_pass(session="auto", dry_run=dry_run)
                if not dry_run and os.path.exists(os.path.join(pe.BASE_DIR, "latest_scan.json")):
                    with open(os.path.join(pe.BASE_DIR, "latest_scan.json"), "r", encoding="utf-8") as sf:
                        cached_scan = json.load(sf)
                last_scan_ts = time.time()
                if git_sync:
                    git_commit_and_push_if_changed(f"Tail decision & close report ({len(exec_tail)} trades)", dry_run=dry_run)
                continue

            if now_ts - last_scan_ts >= scan_refresh_seconds:
                cached_scan = pe.cmd_scan(include_live_quotes=True)
                if not dry_run:
                    with open(os.path.join(pe.BASE_DIR, "latest_scan.json"), "w", encoding="utf-8") as sf:
                        json.dump(cached_scan, sf, indent=2, ensure_ascii=False)
                at.rebuild_virtual_resting_orders(cached_scan, dry_run=dry_run)
                last_scan_ts = now_ts
                # 09:38 后复核节假日早退
                if resolved_shift in ("asia_am", "asia_pm") and (bj_now.hour * 60 + bj_now.minute >= 9 * 60 + 38):
                    if (not at.is_real_trading_day(cached_scan, "CN")) and (not at.is_real_trading_day(cached_scan, "HK")):
                        print("[RESIDENT_HOLIDAY] 开盘后复核确认亚太双市今日休市，优雅结束驻留。")
                        break
                if resolved_shift in ("us_rth1", "us_rth2_post") and (et_now.hour * 60 + et_now.minute >= 9 * 60 + 38):
                    if not at.is_real_trading_day(cached_scan, "US"):
                        print("[RESIDENT_HOLIDAY] 开盘后复核确认美股今日休市，优雅结束驻留。")
                        break

            # 2. 高频 15 秒轻量级五档盘口巡检 (Bid1 硬止损 / +2.2xATR 保本棘轮 / MA5 65%限价止盈 / 美股盘前错杀缺口买入)
            watched = collect_watched_tickers(cached_scan)
            live_quotes = pe.fetch_realtime_quotes(watched)
            tick_executed: List[Dict] = []
            at.run_realtime_quote_tick(cached_scan, live_quotes, dry_run, tick_executed)

            if tick_executed:
                at.rebuild_virtual_resting_orders(cached_scan, dry_run=dry_run)
                status_all = pe.cmd_status("ALL", record_snapshot_note=f"盘中实时成交x{len(tick_executed)}")
                title = f"🚨 猫粮守护一号(v3.5) · 15秒盘口实时成交通知 ({bj_now.strftime('%m-%d %H:%M:%S')})"
                body = at.format_markdown_report(title, status_all, cached_scan, tick_executed, ("CN", "HK", "US"))
                print(body)
                if not dry_run:
                    res = notifier.send_wechat_notification(title, body)
                    print("[NOTIFIER]", json.dumps(res, ensure_ascii=False))
                if git_sync:
                    tks_str = ",".join(t.get("ticker", "") for t in tick_executed)
                    git_commit_and_push_if_changed(f"Intraday fill: {tks_str}", dry_run=dry_run)
            elif tick_idx % 20 == 0:
                # 每 ~5 分钟打印一行极简心跳日志，便于在 GitHub Actions 实时控制台查看运行状态
                sample_q = {k: f"{v['bid1']}/{v['ask1']}" for k, v in list(live_quotes.items())[:5]}
                print(f"[HEARTBEAT #{tick_idx}] BJ {bj_now.strftime('%H:%M:%S')} | Watched={len(watched)} | Quotes={sample_q}")

        except Exception as err:
            print(f"[RESIDENT_TICK_WARN] {err}")

    # 班次结束前最后同步一次挂单簿与账本变更
    if git_sync:
        git_commit_and_push_if_changed(f"Shift {resolved_shift} end sync", dry_run=dry_run)
    print(f"[RESIDENT_END] Shift {resolved_shift} 正常收工 @ BJ {pe.get_beijing_now().strftime('%Y-%m-%d %H:%M:%S')}")


def main() -> None:
    parser = argparse.ArgumentParser(description="NekoCapital v3.5 15s Resident Intraday & Extended-Hours Listener")
    parser.add_argument(
        "--shift",
        default="auto",
        choices=["auto", "asia_am", "asia_pm", "us_pre", "us_rth1", "us_rth2_post", "catchup_once", "report_only"],
        help="Shift name or auto-detect",
    )
    parser.add_argument("--max-minutes", type=float, default=310.0, help="Max resident runtime in minutes (<360m GitHub limit)")
    parser.add_argument("--poll-seconds", type=int, default=15, help="Real-time orderbook polling interval in seconds")
    parser.add_argument("--git-sync", action="store_true", help="Auto git commit & push immediately on ledger/order changes")
    parser.add_argument("--dry-run", action="store_true", help="Simulate without mutating files or sending WeChat alerts")
    args = parser.parse_args()

    if args.shift == "report_only":
        at.run_single_pass(session="report_only", dry_run=args.dry_run)
        return

    run_resident_loop(
        shift=args.shift,
        max_minutes=args.max_minutes,
        poll_seconds=args.poll_seconds,
        git_sync=args.git_sync,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
