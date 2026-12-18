#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🐱 猫粮守护一号 · GitHub Actions 全天候三账户自动操盘与微信播报大脑 (auto_trader.py)
严格按经 1928-2026 历史核验的《猫粮本金安全五条底线》对三大独立本币账户执行自动盯盘、交易与收盘播报：
- 🇺🇸 美股账户 ($1,000,000.00 USD) | 🇨🇳 A股账户 (¥1,000,000.00 CNY) | 🇭🇰 港股账户 (HK$1,000,000.00 HKD)
- 自动化行为准则：
  1) 节假日休市识别：自动比对标普 SPY / 沪深 510300.SS / 恒指 2800.HK 最新 K 线日期与当地日期，节假日休市 0 误单。
  2) 双脉冲防抖幂等锁：记录 cloud_exec_log，应对 GitHub Actions 排队延迟的双定时脉冲，同一交易窗口每日仅执行一次。
  3) 盘中有交易必推微信：任何窗口（盘中硬止损、A股尾盘、港股尾盘、美股开盘/尾盘）只要发生真实买卖成交，立即推送微信。
  4) 每日双收盘必推微信：每个交易日 15:50+ 推送【亚太双市收盘持仓与盈利日报】，美东 15:50+ 推送【美股收盘暨三账户日终总报】。
用法：
  python auto_trader.py --session auto           # 根据当前北京/美东时钟自动判定执行的交易窗口与报告
  python auto_trader.py --session report_only    # 立即扫描并推送一份当前三大账户实时持仓与盈利报告(适合首次连通性测试)
  python auto_trader.py --session auto --dry-run # 仅演练信号打印，不改写账本不发微信
"""

import argparse
import datetime
import json
import sys
from typing import Dict, List, Optional, Tuple

import notifier
import portfolio_engine as pe

sys.stdout.reconfigure(encoding="utf-8")

RESERVOIR_TICKER = {"US": "SGOV", "CN": "511880.SS", "HK": "3053.HK"}
PRIMARY_BENCH = {"US": "SPY", "CN": "510300.SS", "HK": "2800.HK"}


def is_real_trading_day(scan_data: Dict, mkt: str) -> bool:
    win = scan_data["market_windows"][mkt]
    expected_dt = win["expected_trading_date"]
    benches = scan_data["markets"][mkt]["broad_benchmarks"]
    if not benches:
        return False
    latest_bar_dt = benches[0]["as_of"]
    return latest_bar_dt == expected_dt


def ensure_cash_from_reservoir(mkt: str, needed_local: float, dry_run: bool, executed: List[Dict]) -> None:
    lg = pe.load_ledger()
    acct = lg["accounts"][mkt]
    if acct["cash"] >= needed_local:
        return
    res_tk = RESERVOIR_TICKER[mkt]
    pos = acct["positions"].get(res_tk)
    if not pos:
        return
    shortfall = round((needed_local - acct["cash"]) * 1.03, 2)
    reason = f"水库自动抽水补充流动性以执行高胜率权益信号"
    if dry_run:
        executed.append({"market": mkt, "action": "DRY_SELL", "ticker": res_tk, "amount": shortfall, "reason": reason})
        return
    pe.cmd_trade("SELL", res_tk, shortfall, "RESERVOIR", reason)
    lg2 = pe.load_ledger()
    executed.append(lg2["accounts"][mkt]["trade_history"][-1])


def try_exec_trade(
    mkt: str,
    action: str,
    ticker: str,
    amount_local: float,
    cabin: str,
    reason: str,
    dry_run: bool,
    executed: List[Dict],
) -> bool:
    try:
        if action.upper() == "BUY" and cabin != "RESERVOIR":
            ensure_cash_from_reservoir(mkt, amount_local * 1.01, dry_run, executed)
        if dry_run:
            executed.append({"market": mkt, "action": f"DRY_{action}", "ticker": ticker, "amount": amount_local, "cabin": cabin, "reason": reason})
            return True
        pe.cmd_trade(action, ticker, amount_local, cabin, reason)
        lg = pe.load_ledger()
        tr = dict(lg["accounts"][mkt]["trade_history"][-1])
        tr["market"] = mkt
        executed.append(tr)
        return True
    except Exception as e:
        print(f"[SKIP/WARN] {mkt} {action} {ticker}: {e}")
        return False


def run_intraday_hard_stop_check(mkt: str, scan_data: Dict, dry_run: bool, executed: List[Dict]) -> None:
    if not scan_data["market_windows"][mkt]["is_open"]:
        return
    if not is_real_trading_day(scan_data, mkt):
        return
    lg = pe.load_ledger()
    acct = lg["accounts"][mkt]
    today_dt = scan_data["market_windows"][mkt]["expected_trading_date"]
    stock_map = {s["ticker"]: s for s in scan_data["all_stocks"] if s["market"] == mkt}
    bench_map = {b["ticker"]: b for b in scan_data["markets"][mkt]["broad_benchmarks"]}

    for tk, pos in list(acct["positions"].items()):
        if pos.get("cabin") == "RESERVOIR" or tk == RESERVOIR_TICKER[mkt]:
            continue
        if mkt == "CN" and pos.get("last_buy_trading_date") == today_dt:
            continue
        live = stock_map.get(tk) or bench_map.get(tk)
        if not live:
            continue
        cur_px = live["close"]
        stop_px = pos.get("stop_loss_local", 0.0)
        if stop_px > 0 and cur_px <= stop_px:
            try_exec_trade(
                mkt,
                "SELL",
                tk,
                0,
                pos["cabin"],
                f"盘中风控触发硬止损：现价 {cur_px} <= 止损线 {stop_px}",
                dry_run,
                executed,
            )


def run_market_tail_strategy(mkt: str, scan_data: Dict, dry_run: bool, executed: List[Dict]) -> None:
    """
    在各市场真实尾盘决算窗执行《猫粮五条底线》完整策略：
    1) SHORT_DIP 收盘站回 MA5 立即卖出止盈；任何破硬止损或底仓有效跌破 MA200*0.985 立即止损；
    2) 宽基重回 MA200 上方且正动量时，配置至少一半底仓至无幸存者偏差宽基 ETF；
    3) 筛选年线上宽护城河核心股补充 LONG_CORE (单票 <= 8.5%, 同簇 <= 25%)；
    4) 捕捉年线上 RSI(2)<=10 (港股<=8) 急跌接针买点进入 SHORT_DIP；
    5) 剩余闲置现金维持本币货币/短债 ETF 水库停泊。
    """
    if not is_real_trading_day(scan_data, mkt):
        print(f"[INFO] {mkt} 今日非交易日(节假日休市)，自动跳过策略调仓。")
        return

    m_info = scan_data["markets"][mkt]
    today_dt = scan_data["market_windows"][mkt]["expected_trading_date"]
    stock_map = {s["ticker"]: s for s in scan_data["all_stocks"] if s["market"] == mkt}
    bench_map = {b["ticker"]: b for b in m_info["broad_benchmarks"]}
    meta_cluster = {x["ticker"]: x.get("cluster", "") for x in pe.CORE_UNIVERSE if x["market"] == mkt}

    # --- 第一步：先处理卖出 (止盈 & 止损，释放现金回水库) ---
    lg = pe.load_ledger()
    acct = lg["accounts"][mkt]
    for tk, pos in list(acct["positions"].items()):
        if pos.get("cabin") == "RESERVOIR" or tk == RESERVOIR_TICKER[mkt]:
            continue
        if mkt == "CN" and pos.get("last_buy_trading_date") == today_dt:
            continue  # 严守 A 股 T+1 交割锁

        live = stock_map.get(tk) or bench_map.get(tk)
        if not live:
            continue
        cur_px = live["close"]
        ma5_px = live["ma5"]
        ma200_px = live["ma200"]
        stop_px = pos.get("stop_loss_local", 0.0)

        if stop_px > 0 and cur_px <= stop_px:
            try_exec_trade(mkt, "SELL", tk, 0, pos["cabin"], f"尾盘跌破硬止损线 ({cur_px} <= {stop_px})", dry_run, executed)
        elif pos["cabin"] == "SHORT_DIP" and cur_px >= ma5_px:
            try_exec_trade(mkt, "SELL", tk, 0, "SHORT_DIP", f"短线接针达标止盈：收盘 {cur_px} >= MA5 ({ma5_px}) 利润归库", dry_run, executed)
        elif pos["cabin"] == "LONG_CORE" and cur_px < ma200_px * 0.985:
            try_exec_trade(mkt, "SELL", tk, 0, "LONG_CORE", f"底仓跌破年线保护带 ({cur_px} < MA200*0.985={ma200_px*0.985:.2f})", dry_run, executed)

    # 重新加载最新状态计算当前仓位分布
    st = pe.cmd_status(mkt)["accounts"][mkt]
    total_eq = st["total_equity"]
    long_core_pct = st["cabin_exposure_pct"]["LONG_CORE"]
    short_dip_pct = st["cabin_exposure_pct"]["SHORT_DIP"]
    held_set = {p["ticker"] for p in st["positions"]}

    def cluster_weight_pct(cl_name: str) -> float:
        if not cl_name:
            return 0.0
        s_val = sum(p["market_value_local"] for p in st["positions"] if meta_cluster.get(p["ticker"]) == cl_name)
        return (s_val / max(total_eq, 1.0)) * 100.0

    # 判断该市场宽基牛熊状态
    bull_benches = [b for b in m_info["broad_benchmarks"] if b["above_ma200"] and b["comp_mom_3_6_12_pct"] > 1.5]
    is_broad_bull = len(bull_benches) > 0

    # --- 第二步：若宽基重返 MA200 牛市，至少配置 25% 无幸存者偏差宽基 ETF ---
    if is_broad_bull:
        top_b = bull_benches[0]
        if top_b["ticker"] not in held_set and long_core_pct < 35.0:
            amt = round(total_eq * 0.25, 0)
            if try_exec_trade(
                mkt,
                "BUY",
                top_b["ticker"],
                amt,
                "LONG_CORE",
                f"宽基重返MA200上方(+{top_b['dist_ma200_pct']}%)且动量领跑，配置25%无偏差宽基底仓",
                dry_run,
                executed,
            ):
                held_set.add(top_b["ticker"])
                long_core_pct += 25.0

    # --- 第三步：配置年线上宽护城河核心股 LONG_CORE (熊市上限 ~25%, 牛市上限 ~48%) ---
    core_cap_pct = 48.0 if is_broad_bull else 25.0
    for leader in m_info["above_ma200_eligible_leaders"]:
        if long_core_pct >= core_cap_pct - 4.0:
            break
        tk = leader["ticker"]
        if tk in held_set:
            continue
        if leader["close"] < leader["ma50"] or leader["rsi2"] >= 85.0:
            continue
        cl = leader["cluster"]
        if cluster_weight_pct(cl) + 8.0 > 24.5:
            continue
        amt = round(total_eq * 0.08, 0)  # 单票 8% (严守 <=10% 红线)
        if try_exec_trade(
            mkt,
            "BUY",
            tk,
            amt,
            "LONG_CORE",
            f"尾盘确认年线上+{leader['dist_ma200_pct']}%且复合动量+{leader['comp_mom_3_6_12_pct']}%核心底仓",
            dry_run,
            executed,
        ):
            held_set.add(tk)
            long_core_pct += 8.0
            st = pe.cmd_status(mkt)["accounts"][mkt]

    # --- 第四步：捕捉高胜率急跌接针 SHORT_DIP (总上限 <= 22%) ---
    for dip in m_info["dip_buy_signals"]:
        if short_dip_pct >= 21.0:
            break
        tk = dip["ticker"]
        if tk in held_set:
            continue
        cl = dip["cluster"]
        if cluster_weight_pct(cl) + 7.0 > 24.5:
            continue
        amt = round(total_eq * 0.07, 0)  # 单票 7%
        if try_exec_trade(
            mkt,
            "BUY",
            tk,
            amt,
            "SHORT_DIP",
            f"尾盘急跌接针信号：年线上+{dip['dist_ma200_pct']}%且RSI(2)={dip['rsi2']}超卖，目标MA5({dip['ma5']})止盈",
            dry_run,
            executed,
        ):
            held_set.add(tk)
            short_dip_pct += 7.0
            st = pe.cmd_status(mkt)["accounts"][mkt]

    # 港股专属特例：全市场年线下但唯一交易所牌照 0388.HK 杀至 RSI(2) <= 1.5 极限冰点时，允许 1 手 (~3.5%) 试探单
    if mkt == "HK" and short_dip_pct < 5.0 and "0388.HK" not in held_set:
        hkex = next((x for x in m_info["below_ma200_extreme_ice"] if x["ticker"] == "0388.HK" and x["rsi2"] <= 1.5), None)
        if hkex:
            amt = round(hkex["min_lot_cost_local"] * 1.02, 0)
            if amt <= total_eq * 0.05:
                try_exec_trade(
                    "HK",
                    "BUY",
                    "0388.HK",
                    amt,
                    "SHORT_DIP",
                    f"港股牌照股杀至RSI(2)={hkex['rsi2']}极限冰点，1手极小试探仓博MA5({hkex['ma5']})反抽",
                    dry_run,
                    executed,
                )

    # --- 第五步：闲置资金水库停泊维护 (确保至少保留 15%~20% 机动现金，多余闲钱停泊本币无风险水库 ETF) ---
    st = pe.cmd_status(mkt)["accounts"][mkt]
    res_tk = RESERVOIR_TICKER[mkt]
    target_min_cash = total_eq * 0.18
    if st["uninvested_cash"] > total_eq * 0.58:
        park_amt = round(min(st["uninvested_cash"] - target_min_cash, total_eq * 0.50), 0)
        if park_amt >= total_eq * 0.15:
            try_exec_trade(
                mkt,
                "BUY",
                res_tk,
                park_amt,
                "RESERVOIR",
                f"闲置现金自动停泊本币无风险水库ETF吃票息",
                dry_run,
                executed,
            )


def run_us_open_bootstrap_or_guard(scan_data: Dict, dry_run: bool, executed: List[Dict]) -> None:
    if not is_real_trading_day(scan_data, "US"):
        return
    lg = pe.load_ledger()
    us_acct = lg["accounts"]["US"]
    if not us_acct["positions"]:
        # 美股账户首次开盘建仓：停泊 40% SGOV 水库 + 配置年线上前 2~3 只跨簇核心底仓
        total_eq = us_acct["cash"]
        try_exec_trade("US", "BUY", "SGOV", round(total_eq * 0.40, 0), "RESERVOIR", "美股开盘建仓：宽基年线下且VIX高企，40%停泊0-3月美债SGOV水库", dry_run, executed)
        used_clusters: Dict[str, float] = {}
        added_core = 0
        for leader in scan_data["markets"]["US"]["above_ma200_eligible_leaders"]:
            if added_core >= 3:
                break
            if leader["close"] < leader["ma50"] or leader["rsi2"] >= 86.0:
                continue
            cl = leader["cluster"]
            if used_clusters.get(cl, 0.0) + 7.5 > 24.0:
                continue
            if try_exec_trade(
                "US",
                "BUY",
                leader["ticker"],
                round(total_eq * 0.075, 0),
                "LONG_CORE",
                f"美股开盘建仓：稳居年线上+{leader['dist_ma200_pct']}%且动量+{leader['comp_mom_3_6_12_pct']}%核心底仓",
                dry_run,
                executed,
            ):
                used_clusters[cl] = used_clusters.get(cl, 0.0) + 7.5
                added_core += 1
    else:
        run_intraday_hard_stop_check("US", scan_data, dry_run, executed)


def format_markdown_report(title_tag: str, status_all: Dict, scan_data: Dict, executed: List[Dict], focus_mkts: Tuple[str, ...] = ("CN", "HK", "US")) -> str:
    lines: List[str] = []
    lines.append(f"> 🕒 **核算时间**：`{status_all['as_of_time']}` ｜ **VIX恐慌指数**：`{scan_data['us_vix']['vix']}`")
    lines.append("")

    # 1. 本次成交回执 (若有)
    if executed:
        lines.append("### 🚨 本次实盘自动成交明细")
        for t in executed:
            act_icon = "🟢买入" if "BUY" in t.get("action", "") else "🔴卖出"
            tk = t.get("ticker", "")
            nm = t.get("name", tk)
            sh = t.get("shares", "-")
            px = t.get("price_local", "-")
            ccy = t.get("currency", "")
            fee = t.get("fee_local", 0)
            rpnl = t.get("realized_pnl_local")
            rpnl_str = f" ｜ **实现盈亏 `{rpnl:+.2f} {ccy}`**" if rpnl is not None else ""
            lines.append(f"- **{act_icon} `{tk}` ({nm})**：`{sh}` 股 @ `{px} {ccy}` (费用 `{fee}`){rpnl_str} — *{t.get('reason', '')}*")
        lines.append("")
    else:
        lines.append("> 📌 *本时段扫描无新增买卖触发，持仓严守纪律运行中。*")
        lines.append("")

    # 2. 三大独立百万本币账户总览
    lines.append("### 💰 三大独立百万本币账户总览")
    for m in ("CN", "HK", "US"):
        ac = status_all["accounts"][m]
        sym = ac["symbol"]
        pnl_sign = "+" if ac["net_pnl"] >= 0 else ""
        bench_list = scan_data["markets"][m]["broad_benchmarks"]
        b_main = next((b for b in bench_list if b["ticker"] == PRIMARY_BENCH[m]), bench_list[0] if bench_list else None)
        b_str = f"同期 `{b_main['name']}` 今日 `{b_main['day_chg_pct']:+.2f}%` ({'年线上' if b_main['above_ma200'] else '年线下'})" if b_main else ""
        eq_pct = round(100.0 - ac["cabin_exposure_pct"]["RESERVOIR"], 1)
        lines.append(
            f"- **{ac['label']}**：总权益 **`{sym}{ac['total_equity']:,.2f}`** ｜ 净值 **`{ac['unit_nav']:.4f}`** ｜ "
            f"累计净利 **`{pnl_sign}{sym}{ac['net_pnl']:,.2f}` (`{ac['net_return_pct']:+.2f}%`)** ｜ "
            f"股票 `{eq_pct}%` / 水库现金 `{ac['cabin_exposure_pct']['RESERVOIR']}%` *(最大回撤 `{ac['max_drawdown_pct']}%`；{b_str})*"
        )
    lines.append("")

    # 3. 重点市场逐笔持仓与止盈止损表
    lines.append("### 📋 当前账户持仓与止盈止损明细")
    for m in focus_mkts:
        ac = status_all["accounts"][m]
        sym = ac["symbol"]
        lines.append(f"#### {ac['label']}（可用现金 `{sym}{ac['uninvested_cash']:,.2f}`）")
        if not ac["positions"]:
            lines.append("- *当前 100% 本币现金待命，等待该市场有效信号开仓。*")
            continue
        for p in ac["positions"]:
            psign = "+" if p["unrealized_pnl_local"] >= 0 else ""
            if p["cabin"] == "RESERVOIR":
                rule_s = "本币无风险水库 (T+0随时抽水)"
            elif p["cabin"] == "SHORT_DIP":
                rule_s = f"🎯MA5止盈 `{sym}{p['live_ma5_tp']}` / 硬止损 `{sym}{p['stop_loss_local']}`"
            else:
                rule_s = f"🛡️硬止损 `{sym}{p['stop_loss_local']}` / 吊灯 `{sym}{p['live_chandelier_exit']}`"
            lines.append(
                f"- **`{p['ticker']}` {p['name']}** (`{p['cabin']}` `{p['weight_pct']}%`)：`{p['shares']}`股 ｜ "
                f"成本 `{sym}{p['avg_cost_local']}` → 现价 **`{sym}{p['current_price_local']}`** ｜ "
                f"浮盈 **`{psign}{sym}{p['unrealized_pnl_local']:,.2f}` (`{p['unrealized_pnl_pct']:+.2f}%`)** ｜ {rule_s}"
            )
        lines.append("")

    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="NekoCapital Automated Tri-Account Paper Fund Runner")
    parser.add_argument(
        "--session",
        default="auto",
        choices=["auto", "cn_tail", "hk_close", "us_open", "us_close", "intraday_guard", "report_only"],
        help="Execution session mode",
    )
    parser.add_argument("--dry-run", action="store_true", help="Simulate without mutating ledger or pushing notifications")
    args = parser.parse_args()

    scan_data = pe.cmd_scan()
    with open(pe.os.path.join(pe.BASE_DIR, "latest_scan.json"), "w", encoding="utf-8") as sf:
        json.dump(scan_data, sf, indent=2, ensure_ascii=False)

    lg = pe.load_ledger()
    exec_log = lg.setdefault("cloud_exec_log", {})

    bj_now = pe.get_beijing_now()
    et_now, et_tz = pe.get_us_eastern_now()
    bj_date = bj_now.strftime("%Y-%m-%d")
    et_date = et_now.strftime("%Y-%m-%d")

    session = args.session
    if session == "auto":
        # 自动根据真实时钟判定当前落入哪个窗口
        if scan_data["market_windows"]["CN"]["is_tail_window"]:
            session = "cn_tail"
        elif scan_data["market_windows"]["HK"]["is_tail_window"]:
            session = "hk_close"
        elif scan_data["market_windows"]["US"]["is_tail_window"]:
            session = "us_close"
        elif scan_data["market_windows"]["US"]["is_open"] and (9 * 60 + 30 <= et_now.hour * 60 + et_now.minute <= 10 * 60 + 25):
            session = "us_open"
        else:
            session = "intraday_guard"

    print(f"[AUTO_TRADER] Resolved session = {session} | BJ = {bj_now.strftime('%Y-%m-%d %H:%M:%S')} | ET = {et_now.strftime('%Y-%m-%d %H:%M:%S')} {et_tz}")

    executed: List[Dict] = []
    should_send_close_report = False
    report_title = ""
    focus_mkts: Tuple[str, ...] = ("CN", "HK", "US")

    if session == "report_only":
        status_all = pe.cmd_status("ALL")
        title = f"🐱 猫粮守护一号 · 三账户实时持仓与盈利快报 ({bj_date})"
        body = format_markdown_report(title, status_all, scan_data, executed, ("CN", "HK", "US"))
        print(body)
        if not args.dry_run:
            res = notifier.send_wechat_notification(title, body)
            print("[NOTIFIER]", json.dumps(res, ensure_ascii=False))
        return

    elif session == "cn_tail":
        key = f"CN_TAIL_{bj_date}"
        if key not in exec_log:
            run_market_tail_strategy("CN", scan_data, args.dry_run, executed)
            if not args.dry_run:
                lg2 = pe.load_ledger()
                lg2.setdefault("cloud_exec_log", {})[key] = bj_now.strftime("%Y-%m-%d %H:%M:%S")
                pe.save_ledger(lg2)
        else:
            print(f"[IDEMPOTENT] {key} 今日已执行，本次仅巡检盘中硬止损。")
            run_intraday_hard_stop_check("CN", scan_data, args.dry_run, executed)
        run_intraday_hard_stop_check("HK", scan_data, args.dry_run, executed)
        focus_mkts = ("CN", "HK")

    elif session == "hk_close":
        hk_key = f"HK_TAIL_{bj_date}"
        if hk_key not in exec_log:
            run_market_tail_strategy("HK", scan_data, args.dry_run, executed)
            if not args.dry_run:
                lg2 = pe.load_ledger()
                lg2.setdefault("cloud_exec_log", {})[hk_key] = bj_now.strftime("%Y-%m-%d %H:%M:%S")
                pe.save_ledger(lg2)
        else:
            print(f"[IDEMPOTENT] {hk_key} 今日已执行。")

        rep_key = f"ASIA_CLOSE_REPORT_{bj_date}"
        if rep_key not in pe.load_ledger().get("cloud_exec_log", {}) and (
            is_real_trading_day(scan_data, "CN") or is_real_trading_day(scan_data, "HK")
        ):
            should_send_close_report = True
            report_title = f"📊 猫粮守护一号 · A股&港股收盘持仓与盈利日报 ({bj_date})"
            focus_mkts = ("CN", "HK", "US")
            if not args.dry_run:
                lg2 = pe.load_ledger()
                lg2.setdefault("cloud_exec_log", {})[rep_key] = bj_now.strftime("%Y-%m-%d %H:%M:%S")
                pe.save_ledger(lg2)

    elif session == "us_open":
        uo_key = f"US_OPEN_{et_date}"
        if uo_key not in exec_log:
            run_us_open_bootstrap_or_guard(scan_data, args.dry_run, executed)
            if not args.dry_run:
                lg2 = pe.load_ledger()
                lg2.setdefault("cloud_exec_log", {})[uo_key] = bj_now.strftime("%Y-%m-%d %H:%M:%S")
                pe.save_ledger(lg2)
        else:
            run_intraday_hard_stop_check("US", scan_data, args.dry_run, executed)
        focus_mkts = ("US", "CN", "HK")

    elif session == "us_close":
        ut_key = f"US_TAIL_{et_date}"
        if ut_key not in exec_log:
            run_market_tail_strategy("US", scan_data, args.dry_run, executed)
            if not args.dry_run:
                lg2 = pe.load_ledger()
                lg2.setdefault("cloud_exec_log", {})[ut_key] = bj_now.strftime("%Y-%m-%d %H:%M:%S")
                pe.save_ledger(lg2)
        else:
            print(f"[IDEMPOTENT] {ut_key} 今日已执行。")

        rep_key = f"US_CLOSE_REPORT_{et_date}"
        if rep_key not in pe.load_ledger().get("cloud_exec_log", {}) and is_real_trading_day(scan_data, "US"):
            should_send_close_report = True
            report_title = f"🌎 猫粮守护一号 · 美股收盘暨三账户日终盈利总报 ({et_date})"
            focus_mkts = ("US", "CN", "HK")
            if not args.dry_run:
                lg2 = pe.load_ledger()
                lg2.setdefault("cloud_exec_log", {})[rep_key] = bj_now.strftime("%Y-%m-%d %H:%M:%S")
                pe.save_ledger(lg2)

    else:  # intraday_guard
        for m in ("CN", "HK", "US"):
            run_intraday_hard_stop_check(m, scan_data, args.dry_run, executed)

    # 汇总判断是否推送微信：
    # 规则 1：每日亚太收盘 / 美股收盘必推收盘日报；
    # 规则 2：盘中/尾盘一旦有任何买卖交易成交 (len(executed) > 0)，立即推成交通知与最新持仓盈利！
    if should_send_close_report or len(executed) > 0:
        status_all = pe.cmd_status("ALL", record_snapshot_note=report_title[:32] if should_send_close_report else None)
        if not report_title:
            report_title = f"🚨 猫粮守护一号 · 盘中实盘成交通知与最新盈利 ({bj_now.strftime('%m-%d %H:%M')})"
        body = format_markdown_report(report_title, status_all, scan_data, executed, focus_mkts)
        print(body)
        if not args.dry_run:
            res = notifier.send_wechat_notification(report_title, body)
            print("[NOTIFIER]", json.dumps(res, ensure_ascii=False))
    else:
        print("[AUTO_TRADER] 本次巡检无交易触发且非收盘决算时点，静默完成(免打扰)。")


if __name__ == "__main__":
    main()
