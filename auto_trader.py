#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🐱 猫粮守护一号 · v3.5 全时段自动操盘、虚拟条件挂单簿与三代模型平行赛马大脑 (auto_trader.py)
核心特性：
1) 主账本 (ledger.json) 运行经 15 年跨周期实证最优的 v3.5 全时段五层风控模型：
   - Layer 1: 0-100 连续市场状态评分动态调整风险总仓位上限 + 宽基趋势底仓
   - Layer 2: 本币跨资产全天候对冲舱 (HEDGE: 黄金/国债/高股息低波 ETF，单只 18% / 总上限 36%)
   - Layer 3: 四因子夏普动量选股 (sharpe_score) + 断头台防飞刀过滤 (>3.2xATR 单日暴跌禁接) + 温和月末轮动
   - Layer 4: 分市场 1/ATR 风险平价 + 60日相关系数去重 + 账户 20日波动率目标缩放 (<=13.5%)
   - Layer 5 & 全时段扩展:
     * 美股盘前/开盘错杀缺口反转 (GAP_FADE: -2.80*ATR ~ -1.15*ATR 且点差 <= 0.25%，Ask1 买入)
     * 盘前/盘中虚拟限价挂单簿 (open_orders.json): 美/港 Bid1 >= MA5 (A股盘中冲高 >= MA5+0.8*ATR 或尾盘 >= MA5) 执行 65% 分批止盈 + 35% 移至保本追踪
     * +2.2*ATR 保本棘轮 (浮盈达 2.2*ATR 自动将硬止损锁死至成本+0.20%)
     * 跨时区美股隔夜风暴护盾 (SPY <= -2.0% 或 VIX>23 且飙升>=16% 时冻结当日 A/港新开股票多单)
     * 盘后排队延迟 MOC 官方收盘价补结算兜底 (消除 GitHub 免费 Cron 排队漏单与漏发日报问题)
2) 三代策略同台实盘赛马场 (arena/):
   - v3.5 Champion (主账本 ledger.json): 全时段 + 五层风控
   - v3.0 Challenger (arena/ledger_v30_regular.json): 仅常规盘五层风控 (无盘前盘后/无盘中挂单分批/无隔夜熔断盾)
   - v2.0 Baseline (arena/ledger_v20_baseline.json): 初代猫粮二元均线等权基准模型
3) 卖出后影子反事实追踪归因 (arena/arena_state.json):
   - 自动记录主账本每笔卖出后的 1~15 交易日最高/最低价变化，量化诊断“止损规避回撤贡献”与“卖飞率”。
"""

import argparse
import copy
import datetime
import json
import os
import sys
from typing import Dict, List, Optional, Tuple

import notifier
import portfolio_engine as pe

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

OPEN_ORDERS_PATH = os.path.join(pe.BASE_DIR, "open_orders.json")
ARENA_DIR = os.path.join(pe.BASE_DIR, "arena")
LEDGER_V30_PATH = os.path.join(ARENA_DIR, "ledger_v30_regular.json")
LEDGER_V20_PATH = os.path.join(ARENA_DIR, "ledger_v20_baseline.json")
ARENA_STATE_PATH = os.path.join(ARENA_DIR, "arena_state.json")

RESERVOIR_TICKER = {"US": "SGOV", "CN": "511880.SS", "HK": "3053.HK"}
PRIMARY_BENCH = {"US": "SPY", "CN": "510300.SS", "HK": "2800.HK"}


# ==================== 1. 平行赛马场与虚拟挂单簿持久化管理 ====================

def ensure_arena_initialized(dry_run: bool = False) -> Dict:
    """
    确保三代平行赛马账本 (v3.5 主账本 vs v3.0 常规盘五层 vs v2.0 初代基准) 与影子归因状态已从同一起跑线克隆就绪。
    """
    os.makedirs(ARENA_DIR, exist_ok=True)
    main_lg = pe.load_ledger(pe.LEDGER_PATH)
    now_str = pe.get_beijing_now().strftime("%Y-%m-%d %H:%M:%S")

    if not os.path.exists(LEDGER_V30_PATH) and not dry_run:
        lg30 = copy.deepcopy(main_lg)
        lg30["version"] = "3.0-regular-5layer-challenger"
        lg30["fund_name"] = "🥈 对照组A：v3.0 常规盘五层风控模型 (无盘前盘后/无盘中分批挂单)"
        pe.save_ledger(lg30, LEDGER_V30_PATH)

    if not os.path.exists(LEDGER_V20_PATH) and not dry_run:
        lg20 = copy.deepcopy(main_lg)
        lg20["version"] = "2.0-original-baseline"
        lg20["fund_name"] = "🥉 对照组B：v2.0 初代猫粮二元均线基准模型"
        pe.save_ledger(lg20, LEDGER_V20_PATH)

    if os.path.exists(ARENA_STATE_PATH):
        with open(ARENA_STATE_PATH, "r", encoding="utf-8") as f:
            st = json.load(f)
    else:
        st = {
            "initialized_at": now_str,
            "note": "v3.5 vs v3.0 vs v2.0 自同一起跑线持仓与现金实时同盘口平行赛马",
            "shadow_exits": [],
        }
        if not dry_run:
            save_arena_state(st)
    return st


def save_arena_state(st: Dict) -> None:
    os.makedirs(ARENA_DIR, exist_ok=True)
    with open(ARENA_STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=2, ensure_ascii=False)


def load_open_orders() -> Dict:
    if not os.path.exists(OPEN_ORDERS_PATH):
        return {"updated_at": "", "orders": []}
    try:
        with open(OPEN_ORDERS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"updated_at": "", "orders": []}


def save_open_orders(orders_obj: Dict, dry_run: bool = False) -> None:
    if dry_run:
        return
    existing = load_open_orders()
    if existing.get("orders") == orders_obj.get("orders") and os.path.exists(OPEN_ORDERS_PATH):
        return  # 挂单内容完全一致时不刷新时间戳，彻底杜绝空 git diff
    with open(OPEN_ORDERS_PATH, "w", encoding="utf-8") as f:
        json.dump(orders_obj, f, indent=2, ensure_ascii=False)


def rebuild_virtual_resting_orders(scan_data: Dict, dry_run: bool = False) -> Dict:
    """
    根据主账本当前真实持仓 + 最新扫描技术位，自动生成/刷新持久化虚拟条件限价挂单簿 (open_orders.json)，
    供 15 秒驻留监听器跨班次无缝盯盘触发：
    1) RESTING_HARD_STOP: 所有非水库持仓的硬止损单 (含 +2.2*ATR 保本棘轮上移后的止损线)
    2) RESTING_LIMIT_TP:
       - 美/港 SHORT_DIP & GAP_FADE: Bid1 >= MA5 限价止盈单 (支持美股盘前盘后扩展时段)
       - A股 T+1 解锁后的 SHORT_DIP: 盘中冲高 Bid1 >= MA5 + 0.8*ATR 限价锁盈单 + 尾盘 MA5 止盈单
    3) RESTING_PREMARKET_GAP_FADE: 美股年线上高夏普龙头的盘前/开盘错杀接针监控区间 [-2.80*ATR, -1.15*ATR]
    """
    lg = pe.load_ledger(pe.LEDGER_PATH)
    stock_map = {s["ticker"]: s for s in scan_data["all_stocks"]}
    bench_map = {}
    for m in ("US", "CN", "HK"):
        for b in scan_data["markets"][m]["broad_benchmarks"] + scan_data["markets"][m]["hedge_etfs"]:
            bench_map[b["ticker"]] = b

    orders: List[Dict] = []
    for mkt in ("US", "CN", "HK"):
        acct = lg["accounts"][mkt]
        today_dt = scan_data["market_windows"][mkt]["expected_trading_date"]
        for tk, pos in acct["positions"].items():
            cb = pos.get("cabin", "LONG_CORE")
            if cb == "RESERVOIR" or tk == RESERVOIR_TICKER[mkt]:
                continue
            t1_locked = (mkt == "CN") and (tk not in pe.CN_T0_ETFS) and (pos.get("last_buy_trading_date") == today_dt)
            live = stock_map.get(tk) or bench_map.get(tk)
            ma5_px = live["ma5"] if live else pos.get("take_profit_ma5_local", 0.0)
            atr_px = live["atr14"] if live else max((pos["avg_price_local"] - pos.get("stop_25atr_local", pos["avg_price_local"])) / 2.5, 0.01)
            stop_px = pos.get("stop_loss_local", 0.0)

            if stop_px > 0:
                orders.append({
                    "order_id": f"STOP_{mkt}_{tk}",
                    "type": "RESTING_HARD_STOP",
                    "market": mkt,
                    "ticker": tk,
                    "cabin": cb,
                    "action": "SELL",
                    "trigger_cond": f"Bid1 <= {stop_px}",
                    "trigger_price": round(stop_px, 4),
                    "sell_fraction": 1.0,
                    "allow_extended_hours": mkt == "US",
                    "t1_locked_today": t1_locked,
                })

            if cb in ("SHORT_DIP", "GAP_FADE") and ma5_px > 0:
                if cb == "GAP_FADE":
                    orders.append({
                        "order_id": f"TP_GAP_{mkt}_{tk}",
                        "type": "RESTING_LIMIT_TP",
                        "market": mkt,
                        "ticker": tk,
                        "cabin": cb,
                        "action": "SELL",
                        "trigger_cond": f"Bid1 >= {ma5_px}",
                        "trigger_price": round(ma5_px, 4),
                        "sell_fraction": 1.0,
                        "allow_extended_hours": mkt == "US",
                        "t1_locked_today": t1_locked,
                    })
                elif not pos.get("partial_tp_done", False):
                    # A股盘中要求冲高 MA5 + 0.8*ATR 才提前止盈，尾盘回到 MA5 即可；美/港全天 Bid1 >= MA5 即刻锁盈 65%
                    intraday_tp = round(ma5_px + 0.80 * atr_px, 2) if mkt == "CN" else round(ma5_px, 4)
                    orders.append({
                        "order_id": f"TP65_{mkt}_{tk}",
                        "type": "RESTING_LIMIT_TP_65",
                        "market": mkt,
                        "ticker": tk,
                        "cabin": cb,
                        "action": "SELL",
                        "trigger_cond": f"Bid1 >= {intraday_tp}" + (f" (尾盘>={ma5_px})" if mkt == "CN" else ""),
                        "trigger_price": intraday_tp,
                        "tail_trigger_price": round(ma5_px, 4),
                        "sell_fraction": 0.65,
                        "allow_extended_hours": mkt == "US",
                        "t1_locked_today": t1_locked,
                    })
                else:
                    trail_floor = round(ma5_px * 0.993, 4)
                    orders.append({
                        "order_id": f"TP35_TRAIL_{mkt}_{tk}",
                        "type": "RESTING_TRAIL_35",
                        "market": mkt,
                        "ticker": tk,
                        "cabin": cb,
                        "action": "SELL",
                        "trigger_cond": f"RSI2 >= 86 or Bid1 <= {trail_floor}",
                        "trigger_price": trail_floor,
                        "sell_fraction": 1.0,
                        "allow_extended_hours": mkt == "US",
                        "t1_locked_today": t1_locked,
                    })

    # 为美股前 6 只高夏普年线上龙头预挂盘前/开盘错杀缺口监控单
    us_held = set(lg["accounts"]["US"]["positions"].keys())
    us_leaders = [
        s for s in scan_data["markets"]["US"]["above_ma200_eligible_leaders"]
        if s["sharpe_score"] > 0.15 and s["ticker"] not in us_held
    ][:6]
    for s in us_leaders:
        prev_base = s["prev_close"] if (scan_data["market_windows"]["US"]["is_open"] or scan_data["market_windows"]["US"].get("is_pre_market")) else s["close"]
        atr = s["atr14"]
        hi_buy = round(prev_base - 1.15 * atr, 2)
        lo_guard = round(prev_base - 2.80 * atr, 2)
        orders.append({
            "order_id": f"GAP_WATCH_US_{s['ticker']}",
            "type": "PREMARKET_GAP_FADE_WATCH",
            "market": "US",
            "ticker": s["ticker"],
            "cabin": "GAP_FADE",
            "action": "BUY",
            "trigger_cond": f"{lo_guard} <= Ask1 <= {hi_buy} & Spread<=0.25%",
            "buy_zone_low": lo_guard,
            "buy_zone_high": hi_buy,
            "ref_prev_close": round(prev_base, 2),
            "ref_atr14": atr,
            "allow_extended_hours": True,
        })

    payload = {
        "updated_at": pe.get_beijing_now().strftime("%Y-%m-%d %H:%M:%S CST"),
        "active_order_count": len(orders),
        "orders": orders,
    }
    save_open_orders(payload, dry_run=dry_run)
    return payload


def record_shadow_exit(trade_rec: Dict, mkt: str, dry_run: bool = False) -> None:
    if dry_run or trade_rec.get("cabin") == "RESERVOIR":
        return
    st = ensure_arena_initialized(dry_run=False)
    st.setdefault("shadow_exits", []).append({
        "market": mkt,
        "ticker": trade_rec["ticker"],
        "name": trade_rec.get("name", trade_rec["ticker"]),
        "cabin": trade_rec.get("cabin", ""),
        "exit_time": trade_rec["time"],
        "exit_date": trade_rec["trading_date"],
        "exit_price": trade_rec["price_local"],
        "realized_pnl_local": trade_rec.get("realized_pnl_local", 0.0),
        "reason": trade_rec.get("reason", ""),
        "max_price_after": trade_rec["price_local"],
        "min_price_after": trade_rec["price_local"],
        "latest_price": trade_rec["price_local"],
        "post_exit_chg_pct": 0.0,
        "mfe_missed_upside_pct": 0.0,
        "mae_avoided_drop_pct": 0.0,
        "days_tracked": 0,
    })
    # 仅保留最近 40 笔离场追踪
    st["shadow_exits"] = st["shadow_exits"][-40:]
    save_arena_state(st)


def update_shadow_attribution(scan_data: Dict, dry_run: bool = False) -> Dict:
    st = ensure_arena_initialized(dry_run=dry_run)
    exits = st.get("shadow_exits", [])
    if not exits:
        return st
    px_map = {s["ticker"]: s["close"] for s in scan_data["all_stocks"]}
    for m in ("US", "CN", "HK"):
        for b in scan_data["markets"][m]["broad_benchmarks"] + scan_data["markets"][m]["hedge_etfs"]:
            px_map[b["ticker"]] = b["close"]

    today_d = pe.get_beijing_now().date()
    changed = False
    for rec in exits:
        tk = rec["ticker"]
        cur = px_map.get(tk)
        if not cur or cur <= 0:
            continue
        try:
            ex_d = datetime.date.fromisoformat(rec["exit_date"])
            days_el = max(0, (today_d - ex_d).days)
        except Exception:
            days_el = 0
        if days_el > 21:
            continue
        ep = max(float(rec["exit_price"]), 1e-6)
        rec["latest_price"] = cur
        rec["max_price_after"] = max(float(rec.get("max_price_after", cur)), cur)
        rec["min_price_after"] = min(float(rec.get("min_price_after", cur)), cur)
        rec["post_exit_chg_pct"] = round(((cur / ep) - 1.0) * 100.0, 2)
        rec["mfe_missed_upside_pct"] = round(((rec["max_price_after"] / ep) - 1.0) * 100.0, 2)
        rec["mae_avoided_drop_pct"] = round(((rec["min_price_after"] / ep) - 1.0) * 100.0, 2)
        rec["days_tracked"] = days_el
        changed = True

    if changed and not dry_run:
        save_arena_state(st)
    return st


# ==================== 2. 通用下单辅助器 (支持主账本与平行赛马账本) ====================

def is_real_trading_day(scan_data: Dict, mkt: str) -> bool:
    win = scan_data["market_windows"][mkt]
    expected_dt = win["expected_trading_date"]
    benches = scan_data["markets"][mkt]["broad_benchmarks"]
    if not benches:
        return False
    latest_bar_dt = benches[0]["as_of"]
    if latest_bar_dt == expected_dt:
        return True
    # 美股盘前阶段 (04:00-09:30 ET) 日线 K 线尚未生成当日 bar，只要非美股法定假日周末且有实时盘口即放行盘前监控
    if mkt == "US" and win.get("is_pre_market"):
        us_holidays = {"2026-12-25", "2027-01-01", "2027-01-18", "2027-02-15"}
        return expected_dt not in us_holidays
    return False


def ensure_cash_from_reservoir(
    mkt: str,
    needed_local: float,
    dry_run: bool,
    executed: List[Dict],
    ledger_path: str = pe.LEDGER_PATH,
    allow_extended_hours: bool = False,
    allow_moc_catchup: bool = False,
    quote_map: Optional[Dict[str, Dict]] = None,
) -> None:
    lg = pe.load_ledger(ledger_path)
    acct = lg["accounts"][mkt]
    if acct["cash"] >= needed_local:
        return
    res_tk = RESERVOIR_TICKER[mkt]
    pos = acct["positions"].get(res_tk)
    if not pos:
        return
    shortfall = round((needed_local - acct["cash"]) * 1.025, 2)
    reason = "水库自动抽水补充流动性以执行高胜率策略信号"
    if dry_run:
        if ledger_path == pe.LEDGER_PATH:
            executed.append({"market": mkt, "action": "DRY_SELL", "ticker": res_tk, "amount": shortfall, "reason": reason})
        return
    pe.cmd_trade(
        "SELL",
        res_tk,
        shortfall,
        "RESERVOIR",
        reason,
        allow_extended_hours=allow_extended_hours,
        allow_moc_catchup=allow_moc_catchup,
        quote_override=(quote_map or {}).get(res_tk),
        ledger_path=ledger_path,
    )
    if ledger_path == pe.LEDGER_PATH:
        lg2 = pe.load_ledger(ledger_path)
        tr = dict(lg2["accounts"][mkt]["trade_history"][-1])
        tr["market"] = mkt
        executed.append(tr)


def try_exec_trade(
    mkt: str,
    action: str,
    ticker: str,
    amount_local: float,
    cabin: str,
    reason: str,
    dry_run: bool,
    executed: List[Dict],
    ledger_path: str = pe.LEDGER_PATH,
    allow_extended_hours: bool = False,
    allow_moc_catchup: bool = False,
    sell_fraction: float = 1.0,
    quote_map: Optional[Dict[str, Dict]] = None,
) -> bool:
    try:
        if action.upper() == "BUY" and cabin != "RESERVOIR":
            ensure_cash_from_reservoir(
                mkt,
                amount_local * 1.01,
                dry_run,
                executed,
                ledger_path=ledger_path,
                allow_extended_hours=allow_extended_hours,
                allow_moc_catchup=allow_moc_catchup,
                quote_map=quote_map,
            )
        if dry_run:
            if ledger_path == pe.LEDGER_PATH:
                executed.append({
                    "market": mkt,
                    "action": f"DRY_{action}",
                    "ticker": ticker,
                    "amount": amount_local,
                    "sell_fraction": sell_fraction,
                    "cabin": cabin,
                    "reason": reason,
                })
            return True

        pe.cmd_trade(
            action,
            ticker,
            amount_local,
            cabin,
            reason,
            use_orderbook=True,
            allow_extended_hours=allow_extended_hours,
            allow_moc_catchup=allow_moc_catchup,
            sell_fraction=sell_fraction,
            quote_override=(quote_map or {}).get(ticker),
            ledger_path=ledger_path,
        )
        lg = pe.load_ledger(ledger_path)
        tr = dict(lg["accounts"][mkt]["trade_history"][-1])
        tr["market"] = mkt
        if ledger_path == pe.LEDGER_PATH:
            executed.append(tr)
            if action.upper() == "SELL" and cabin != "RESERVOIR":
                record_shadow_exit(tr, mkt, dry_run=False)
        return True
    except Exception as e:
        tag = "MAIN_v3.5" if ledger_path == pe.LEDGER_PATH else os.path.basename(ledger_path)
        print(f"[SKIP/WARN][{tag}] {mkt} {action} {ticker}: {e}")
        return False


# ==================== 3. 秒级/盘中/盘前盘后实时盘口监听核心 (15秒驻留每秒调用) ====================

def run_realtime_quote_tick(
    scan_data: Dict,
    live_quotes: Dict[str, Dict],
    dry_run: bool,
    executed: List[Dict],
) -> None:
    """
    轻量级高频盘口触发器 (由 live_resident_runner 每 10~15 秒传入最新腾讯五档+Yahoo扩展盘口调用)：
    1) 检查所有开盘/盘前盘后持仓的 +2.2*ATR 保本棘轮上移；
    2) 检查 Bid1 <= stop_loss_local 秒级硬止损 (含保本止损线)；
    3) 检查美/港 (含美股盘前盘后) Bid1 >= MA5 与 A股盘中冲高 Bid1 >= MA5+0.8*ATR 的 65% 分批限价止盈；
    4) 检查美股盘前 (06:30-09:30 ET) 与开盘首35分钟 (09:30-10:05 ET) 的 GAP_FADE 错杀缺口买点！
    """
    lg = pe.load_ledger(pe.LEDGER_PATH)
    stock_map = {s["ticker"]: s for s in scan_data["all_stocks"]}
    bench_map = {}
    for m in ("US", "CN", "HK"):
        for b in scan_data["markets"][m]["broad_benchmarks"] + scan_data["markets"][m]["hedge_etfs"]:
            bench_map[b["ticker"]] = b

    ledger_dirty = False
    et_now, _ = pe.get_us_eastern_now()
    et_hm = et_now.hour * 60 + et_now.minute

    for mkt in ("CN", "HK", "US"):
        win = pe.get_market_window_info(mkt)
        is_ext = (mkt == "US") and win.get("is_extended_hours", False)
        if not (win["is_open"] or is_ext):
            continue
        if not is_real_trading_day(scan_data, mkt):
            continue

        acct = lg["accounts"][mkt]
        today_dt = win["expected_trading_date"]

        for tk, pos in list(acct["positions"].items()):
            cb = pos.get("cabin", "LONG_CORE")
            if cb == "RESERVOIR" or tk == RESERVOIR_TICKER[mkt]:
                continue
            if mkt == "CN" and (tk not in pe.CN_T0_ETFS) and pos.get("last_buy_trading_date") == today_dt:
                continue

            q = live_quotes.get(tk)
            if not q or q.get("last", 0) <= 0:
                continue
            if is_ext and (not win["is_open"]) and q.get("spread_pct", 9.9) > 0.25:
                continue  # 扩展时段点差过宽不误触毛刺

            last_px = q["last"]
            bid1_px = q["bid1"]
            info = stock_map.get(tk) or bench_map.get(tk)
            atr_now = info["atr14"] if info else 0.0
            ma5_now = info["ma5"] if info else pos.get("take_profit_ma5_local", 0.0)

            # (A) +2.2*ATR 保本棘轮实时上移
            if cb in ("LONG_CORE", "SHORT_DIP", "GAP_FADE") and atr_now > 0:
                if last_px >= pos["avg_price_local"] + 2.2 * atr_now:
                    be_px = round(pos["avg_price_local"] * 1.002, 2)
                    if be_px > pos.get("stop_loss_local", 0.0):
                        pos["stop_loss_local"] = be_px
                        pos["breakeven_ratcheted"] = True
                        ledger_dirty = True
                        print(f"[RATCHET] {mkt} {tk} 浮盈达+2.2xATR，止损线自动上移锁定保本 {be_px}!")

            stop_px = pos.get("stop_loss_local", 0.0)

            # (B) 秒级 Bid1 硬止损
            if stop_px > 0 and bid1_px <= stop_px:
                if ledger_dirty and not dry_run:
                    pe.save_ledger(lg, pe.LEDGER_PATH)
                    ledger_dirty = False
                try_exec_trade(
                    mkt,
                    "SELL",
                    tk,
                    0,
                    cb,
                    f"实时盘口硬止损触发：买一价 Bid1({bid1_px}) <= 止损线({stop_px})",
                    dry_run,
                    executed,
                    allow_extended_hours=is_ext,
                    quote_map=live_quotes,
                )
                # 同步为 v3.0 与 v2.0 常规盘检查常规时段硬止损
                if win["is_open"]:
                    for sub_p in (LEDGER_V30_PATH, LEDGER_V20_PATH):
                        if os.path.exists(sub_p):
                            sub_lg = pe.load_ledger(sub_p)
                            sub_pos = sub_lg["accounts"][mkt]["positions"].get(tk)
                            if sub_pos and sub_pos.get("stop_loss_local", 0) > 0 and bid1_px <= sub_pos["stop_loss_local"]:
                                try_exec_trade(mkt, "SELL", tk, 0, sub_pos["cabin"], f"常规盘硬止损 Bid1={bid1_px}", dry_run, executed, ledger_path=sub_p, quote_map=live_quotes)
                lg = pe.load_ledger(pe.LEDGER_PATH)
                continue

            # (C) 虚拟限价止盈单 (GAP_FADE 全额止盈 / SHORT_DIP 65%分批+35%追踪)
            if cb == "GAP_FADE" and ma5_now > 0 and bid1_px >= ma5_now:
                if ledger_dirty and not dry_run:
                    pe.save_ledger(lg, pe.LEDGER_PATH)
                    ledger_dirty = False
                try_exec_trade(
                    mkt,
                    "SELL",
                    tk,
                    0,
                    "GAP_FADE",
                    f"错杀缺口均值回归达标：Bid1({bid1_px}) >= MA5({ma5_now}) 全额止盈",
                    dry_run,
                    executed,
                    allow_extended_hours=is_ext,
                    quote_map=live_quotes,
                )
                lg = pe.load_ledger(pe.LEDGER_PATH)
                continue

            if cb == "SHORT_DIP" and ma5_now > 0:
                partial_done = bool(pos.get("partial_tp_done", False))
                if not partial_done:
                    # 美/港全天 Bid1 >= MA5 即收割 65%；A股盘中冲高 >= MA5+0.8*ATR 提前收割 65%
                    tp_thresh = round(ma5_now + 0.80 * atr_now, 2) if (mkt == "CN" and not win["is_tail_window"]) else ma5_now
                    if bid1_px >= tp_thresh:
                        if ledger_dirty and not dry_run:
                            pe.save_ledger(lg, pe.LEDGER_PATH)
                            ledger_dirty = False
                        try_exec_trade(
                            mkt,
                            "SELL",
                            tk,
                            0,
                            "SHORT_DIP",
                            f"虚拟限价挂单止盈：Bid1({bid1_px}) >= 目标({tp_thresh}) 分批落袋65%余仓保本",
                            dry_run,
                            executed,
                            allow_extended_hours=is_ext,
                            sell_fraction=0.65,
                            quote_map=live_quotes,
                        )
                        lg = pe.load_ledger(pe.LEDGER_PATH)
                        continue
                else:
                    # 剩余 35% 利润奔跑仓：RSI2>=86 极度超买或跌回 MA5*0.993 落袋
                    rsi_now = info["rsi2"] if info else 50.0
                    if rsi_now >= 86.0 or bid1_px <= round(ma5_now * 0.993, 4):
                        if ledger_dirty and not dry_run:
                            pe.save_ledger(lg, pe.LEDGER_PATH)
                            ledger_dirty = False
                        try_exec_trade(
                            mkt,
                            "SELL",
                            tk,
                            0,
                            "SHORT_DIP",
                            f"接针余仓追踪止盈：Bid1={bid1_px} (MA5={ma5_now}, RSI2={rsi_now})",
                            dry_run,
                            executed,
                            allow_extended_hours=is_ext,
                            sell_fraction=1.0,
                            quote_map=live_quotes,
                        )
                        lg = pe.load_ledger(pe.LEDGER_PATH)
                        continue

    if ledger_dirty and not dry_run:
        pe.save_ledger(lg, pe.LEDGER_PATH)

    # (D) 美股盘前活跃段 (06:30-09:30 ET) 与开盘跳空窗 (09:30-10:05 ET) 自动捕捉 GAP_FADE 错杀缺口买点
    us_win = pe.get_market_window_info("US")
    in_gap_buy_time = (us_win.get("is_pre_market") and et_hm >= 6 * 60 + 30) or (us_win.get("is_open") and et_hm <= 10 * 60 + 5)
    if in_gap_buy_time and is_real_trading_day(scan_data, "US"):
        st_us = pe.cmd_status("US", use_live_quotes=False)["accounts"]["US"]
        tot_eq = st_us["total_equity"]
        gap_exp_pct = st_us["cabin_exposure_pct"].get("GAP_FADE", 0.0)
        held_us = {p["ticker"] for p in st_us["positions"]}
        vol_scale = scan_data["markets"]["US"]["regime"]["account_vol_scale"]
        us_stocks = [s for s in scan_data["all_stocks"] if s["market"] == "US"]

        if gap_exp_pct < 11.0:
            for s in scan_data["markets"]["US"]["above_ma200_eligible_leaders"]:
                if gap_exp_pct >= 11.0:
                    break
                tk = s["ticker"]
                if tk in held_us or s["sharpe_score"] <= 0.15:
                    continue
                q = live_quotes.get(tk)
                if not q or q.get("spread_pct", 9.9) > 0.25:
                    continue
                prev_c = q.get("prev_close") or s["prev_close"]
                ask1 = q["ask1"]
                atr = max(s["atr14"], 1e-6)
                gap_atr = (ask1 - prev_c) / atr
                if prev_c > s["ma200"] and (-2.80 <= gap_atr <= -1.15):
                    w_pct, w_note = pe.calc_v35_target_weight_pct("US", s, us_stocks, list(held_us), vol_scale, "GAP_FADE")
                    if w_pct <= 0:
                        continue
                    amt = round(tot_eq * (w_pct / 100.0), 0)
                    if try_exec_trade(
                        "US",
                        "BUY",
                        tk,
                        amt,
                        "GAP_FADE",
                        f"美股盘前/开盘错杀缺口接针：跳空 {gap_atr:.2f}xATR (Ask1={ask1}, 点差={q['spread_pct']:.2f}%) | {w_note}",
                        dry_run,
                        executed,
                        allow_extended_hours=us_win.get("is_pre_market", False),
                        quote_map=live_quotes,
                    ):
                        held_us.add(tk)
                        gap_exp_pct += w_pct


# ==================== 4. 三代模型尾盘决算策略引擎 (v3.5 主盘 + v3.0 / v2.0 赛马盘) ====================

def _is_month_end_window(dt_str: str) -> bool:
    try:
        d = datetime.date.fromisoformat(dt_str)
        nxt = d + datetime.timedelta(days=4)
        return nxt.month != d.month
    except Exception:
        return False


def run_v35_market_tail_strategy(
    mkt: str,
    scan_data: Dict,
    dry_run: bool,
    executed: List[Dict],
    allow_moc_catchup: bool = False,
    ledger_path: str = pe.LEDGER_PATH,
    mode: str = "v3.5",
) -> None:
    """
    执行单市场尾盘完整调仓决算 (通过 mode='v3.5' | 'v3.0' 复用同一风控核算底座，杜绝代码漂移)：
    - mode='v3.5': 完整五层风控 + 隔夜美股风暴熔断盾 + 65%/35% 分批止盈
    - mode='v3.0': 常规盘五层风控对照 (无隔夜熔断盾、尾盘 MA5 100% 一次性止盈)
    """
    if not is_real_trading_day(scan_data, mkt):
        print(f"[INFO][{mode}] {mkt} 今日非交易日，跳过尾盘策略调仓。")
        return

    m_info = scan_data["markets"][mkt]
    reg = m_info["regime"]
    today_dt = scan_data["market_windows"][mkt]["expected_trading_date"]
    m_stocks = [s for s in scan_data["all_stocks"] if s["market"] == mkt]
    stock_map = {s["ticker"]: s for s in m_stocks}
    bench_map = {b["ticker"]: b for b in (m_info["broad_benchmarks"] + m_info["hedge_etfs"])}
    meta_cluster = {x["ticker"]: x.get("cluster", "") for x in (pe.BENCHMARKS + pe.CORE_UNIVERSE) if x["market"] == mkt}
    is_month_end = _is_month_end_window(today_dt)

    # 拉取最新五档盘口用于对手价精准撮合
    watch_tks = [s["ticker"] for s in m_stocks] + [b["ticker"] for b in (m_info["broad_benchmarks"] + m_info["hedge_etfs"] + m_info["reservoir_etfs"])]
    live_quotes = pe.fetch_realtime_quotes(watch_tks, check_us_ext=False)

    # --- 第一步：处理卖出 (硬止损 / MA5分批或全额止盈 / HEDGE趋势破位 / 月末温和轮动淘汰) ---
    lg = pe.load_ledger(ledger_path)
    acct = lg["accounts"][mkt]
    for tk, pos in list(acct["positions"].items()):
        cb = pos.get("cabin", "LONG_CORE")
        if cb == "RESERVOIR" or tk == RESERVOIR_TICKER[mkt]:
            continue
        if mkt == "CN" and (tk not in pe.CN_T0_ETFS) and pos.get("last_buy_trading_date") == today_dt:
            continue

        live = stock_map.get(tk) or bench_map.get(tk)
        if not live:
            continue
        q = live_quotes.get(tk)
        cur_px = q["bid1"] if (q and not allow_moc_catchup) else live["close"]
        ma5_px = live["ma5"]
        ma50_px = live["ma50"]
        ma200_px = live["ma200"]
        stop_px = pos.get("stop_loss_local", 0.0)

        if stop_px > 0 and cur_px <= stop_px:
            try_exec_trade(mkt, "SELL", tk, 0, cb, f"尾盘跌破硬止损线 ({cur_px} <= {stop_px})", dry_run, executed, ledger_path=ledger_path, allow_moc_catchup=allow_moc_catchup, quote_map=live_quotes)
        elif cb == "HEDGE":
            if cur_px < ma200_px * 0.99 or (live["comp_mom_3_6_12_pct"] < -1.0 and cur_px < ma50_px):
                try_exec_trade(mkt, "SELL", tk, 0, "HEDGE", f"跨资产对冲标的趋势转弱离场回水库 ({cur_px} < MA200/MA50)", dry_run, executed, ledger_path=ledger_path, allow_moc_catchup=allow_moc_catchup, quote_map=live_quotes)
        elif cb == "GAP_FADE" and cur_px >= ma5_px:
            try_exec_trade(mkt, "SELL", tk, 0, "GAP_FADE", f"尾盘缺口回归 MA5({ma5_px}) 全额止盈", dry_run, executed, ledger_path=ledger_path, allow_moc_catchup=allow_moc_catchup, quote_map=live_quotes)
        elif cb == "SHORT_DIP" and cur_px >= ma5_px:
            if mode == "v3.5" and not pos.get("partial_tp_done", False):
                try_exec_trade(mkt, "SELL", tk, 0, "SHORT_DIP", f"v3.5尾盘站回MA5({ma5_px})：分批止盈65%，留35%保本博波段", dry_run, executed, ledger_path=ledger_path, allow_moc_catchup=allow_moc_catchup, sell_fraction=0.65, quote_map=live_quotes)
            elif mode == "v3.0" or live["rsi2"] >= 85.0:
                try_exec_trade(mkt, "SELL", tk, 0, "SHORT_DIP", f"短线接针达标 MA5({ma5_px}) 止盈落袋", dry_run, executed, ledger_path=ledger_path, allow_moc_catchup=allow_moc_catchup, sell_fraction=1.0, quote_map=live_quotes)
        elif cb == "LONG_CORE":
            if cur_px < ma200_px * 0.985:
                try_exec_trade(mkt, "SELL", tk, 0, "LONG_CORE", f"底仓跌破年线保护带 ({cur_px} < MA200*0.985={ma200_px*0.985:.2f})", dry_run, executed, ledger_path=ledger_path, allow_moc_catchup=allow_moc_catchup, quote_map=live_quotes)
            elif is_month_end and (cur_px < ma50_px * 0.98) and (live["comp_mom_3_6_12_pct"] < -2.0):
                try_exec_trade(mkt, "SELL", tk, 0, "LONG_CORE", f"月末温和轮动淘汰：跌破MA50且复合动量转负({live['comp_mom_3_6_12_pct']}%)", dry_run, executed, ledger_path=ledger_path, allow_moc_catchup=allow_moc_catchup, quote_map=live_quotes)

    # 重新统计当前各舱位占比
    st = pe.cmd_status(mkt, ledger_path=ledger_path)["accounts"][mkt]
    total_eq = st["total_equity"]
    long_core_pct = st["cabin_exposure_pct"].get("LONG_CORE", 0.0)
    hedge_pct = st["cabin_exposure_pct"].get("HEDGE", 0.0)
    short_dip_pct = st["cabin_exposure_pct"].get("SHORT_DIP", 0.0)
    held_set = {p["ticker"] for p in st["positions"]}
    broad_tks = {b["ticker"] for b in m_info["broad_benchmarks"]}
    hedge_tks = {h["ticker"] for h in m_info["hedge_etfs"]}
    held_stocks = [t for t in held_set if t not in broad_tks and t not in hedge_tks and t != RESERVOIR_TICKER[mkt]]

    def cluster_weight_pct(cl_name: str) -> float:
        if not cl_name:
            return 0.0
        s_val = sum(p["market_value_local"] for p in st["positions"] if meta_cluster.get(p["ticker"]) == cl_name)
        return (s_val / max(total_eq, 1.0)) * 100.0

    vol_scale = reg["account_vol_scale"]
    core_cap_pct = reg["target_core_cap_pct"]
    storm_freeze = (mode == "v3.5") and reg.get("overnight_storm_shield_active", False)
    if storm_freeze:
        print(f"[STORM_SHIELD] {mkt} 触发隔夜美股风暴熔断护盾 (SPY大跌或VIX飙升)，今日冻结新开股票多单！")

    # --- 第二步：Layer 1 连续状态分 >= 48 且宽基在 MA200 上方正动量时，配置 24%*vol_scale 无偏差宽基底仓 ---
    bull_benches = [b for b in m_info["broad_benchmarks"] if b["above_ma200"] and b["comp_mom_3_6_12_pct"] > 1.5]
    if (not storm_freeze) and reg["score_0_100"] >= 48.0 and bull_benches:
        top_b = bull_benches[0]
        b_target_pct = round(24.0 * vol_scale, 1)
        if top_b["ticker"] not in held_set and (long_core_pct + b_target_pct <= core_cap_pct + 4.0):
            amt = round(total_eq * (b_target_pct / 100.0), 0)
            if try_exec_trade(
                mkt,
                "BUY",
                top_b["ticker"],
                amt,
                "LONG_CORE",
                f"状态分{reg['score_0_100']}/100且宽基稳居MA200上(+{top_b['dist_ma200_pct']}%)，配置{b_target_pct}%无偏差宽基底仓",
                dry_run,
                executed,
                ledger_path=ledger_path,
                allow_moc_catchup=allow_moc_catchup,
                quote_map=live_quotes,
            ):
                held_set.add(top_b["ticker"])
                long_core_pct += b_target_pct
                st = pe.cmd_status(mkt, ledger_path=ledger_path)["accounts"][mkt]

    # --- 第三步：Layer 3 & 4 四因子夏普排序 + 分市场 1/ATR 风险平价 + 60日相关去重补充核心龙头 LONG_CORE ---
    if not storm_freeze:
        for leader in m_info["above_ma200_eligible_leaders"]:
            if long_core_pct >= core_cap_pct - 4.2:
                break
            tk = leader["ticker"]
            if tk in held_set or leader["close"] < leader["ma50"] or leader["rsi2"] >= 85.0:
                continue
            w_pct, w_note = pe.calc_v35_target_weight_pct(mkt, leader, m_stocks, held_stocks, vol_scale, "CORE")
            if w_pct <= 0:
                continue
            cl = leader["cluster"]
            if cluster_weight_pct(cl) + w_pct > 24.5:
                continue
            amt = round(total_eq * (w_pct / 100.0), 0)
            if try_exec_trade(
                mkt,
                "BUY",
                tk,
                amt,
                "LONG_CORE",
                f"夏普四因子({leader['sharpe_score']:.2f})领跑且年线上+{leader['dist_ma200_pct']}% | {w_note}",
                dry_run,
                executed,
                ledger_path=ledger_path,
                allow_moc_catchup=allow_moc_catchup,
                quote_map=live_quotes,
            ):
                held_set.add(tk)
                held_stocks.append(tk)
                long_core_pct += w_pct
                st = pe.cmd_status(mkt, ledger_path=ledger_path)["accounts"][mkt]

    # --- 第四步：捕捉通过断头台过滤的高夏普急跌接针 SHORT_DIP (总上限 <= 21%) ---
    if not storm_freeze:
        for dip in m_info["dip_buy_signals"]:
            if short_dip_pct >= 20.5:
                break
            tk = dip["ticker"]
            if tk in held_set:
                continue
            w_pct, w_note = pe.calc_v35_target_weight_pct(mkt, dip, m_stocks, held_stocks, vol_scale, "SHORT_DIP")
            if w_pct <= 0:
                continue
            cl = dip["cluster"]
            if cluster_weight_pct(cl) + w_pct > 24.5:
                continue
            amt = round(total_eq * (w_pct / 100.0), 0)
            if try_exec_trade(
                mkt,
                "BUY",
                tk,
                amt,
                "SHORT_DIP",
                f"急跌接针(已过断头台过滤)：RSI2={dip['rsi2']}超卖，目标MA5({dip['ma5']})分批止盈 | {w_note}",
                dry_run,
                executed,
                ledger_path=ledger_path,
                allow_moc_catchup=allow_moc_catchup,
                quote_map=live_quotes,
            ):
                held_set.add(tk)
                held_stocks.append(tk)
                short_dip_pct += w_pct
                st = pe.cmd_status(mkt, ledger_path=ledger_path)["accounts"][mkt]

        # 港股唯一交易所牌照 0388.HK 极限冰点 (RSI2<=1.5) 1 手极小试探仓特例
        if mkt == "HK" and short_dip_pct < 5.0 and "0388.HK" not in held_set:
            hkex = next((x for x in m_info["below_ma200_extreme_ice"] if x["ticker"] == "0388.HK" and x["rsi2"] <= 1.5 and not x["guillotine_blocked"]), None)
            if hkex:
                amt = round(hkex["min_lot_cost_local"] * 1.02, 0)
                if amt <= total_eq * 0.05:
                    try_exec_trade("HK", "BUY", "0388.HK", amt, "SHORT_DIP", f"港股牌照股RSI2={hkex['rsi2']}极限冰点1手试探", dry_run, executed, ledger_path=ledger_path, allow_moc_catchup=allow_moc_catchup, quote_map=live_quotes)

    # --- 第五步：Layer 2 本币跨资产全天候对冲舱 (HEDGE: 黄金/国债/红利低波，仅当标的自身处于 MA200&MA50 主升趋势时激活) ---
    st = pe.cmd_status(mkt, ledger_path=ledger_path)["accounts"][mkt]
    hedge_pct = st["cabin_exposure_pct"].get("HEDGE", 0.0)
    reservoir_and_cash_pct = st["cabin_exposure_pct"].get("RESERVOIR", 0.0)
    # 留足至少 22% 机动水库+现金，多余防守资金可配置最多 2 只趋势向上的跨资产对冲 ETF (单只 17%, 合计 <= 34%)
    for h_etf in m_info["active_hedge_signals"][:2]:
        if hedge_pct >= 33.0 or reservoir_and_cash_pct <= 38.0:
            break
        htk = h_etf["ticker"]
        if htk in held_set:
            continue
        # 同一子簇(如两只国债ETF 511010/511260)只选动量最强的一只
        hcl = h_etf["cluster"]
        if any(meta_cluster.get(x) == hcl for x in held_set):
            continue
        h_amt = round(total_eq * 0.17, 0)
        if try_exec_trade(
            mkt,
            "BUY",
            htk,
            h_amt,
            "HEDGE",
            f"全天候跨资产对冲激活：{h_etf['name']}稳居MA200&MA50上且复合动量+{h_etf['comp_mom_3_6_12_pct']}%，配置17%对冲舱",
            dry_run,
            executed,
            ledger_path=ledger_path,
            allow_moc_catchup=allow_moc_catchup,
            quote_map=live_quotes,
        ):
            held_set.add(htk)
            hedge_pct += 17.0
            reservoir_and_cash_pct -= 17.0

    # --- 第六步：闲置现金水库停泊维护 (保留 ~18% 机动现金，其余闲钱停泊本币无风险水库 ETF 吃票息) ---
    st = pe.cmd_status(mkt, ledger_path=ledger_path)["accounts"][mkt]
    res_tk = RESERVOIR_TICKER[mkt]
    target_min_cash = total_eq * 0.18
    if st["uninvested_cash"] > total_eq * 0.55:
        park_amt = round(min(st["uninvested_cash"] - target_min_cash, total_eq * 0.50), 0)
        if park_amt >= total_eq * 0.15:
            try_exec_trade(
                mkt,
                "BUY",
                res_tk,
                park_amt,
                "RESERVOIR",
                "闲置现金自动停泊本币无风险水库ETF吃票息",
                dry_run,
                executed,
                ledger_path=ledger_path,
                allow_moc_catchup=allow_moc_catchup,
                quote_map=live_quotes,
            )


def run_v20_baseline_tail_strategy(
    mkt: str,
    scan_data: Dict,
    dry_run: bool,
    allow_moc_catchup: bool = False,
) -> None:
    """运行 v2.0 初代二元均线等权基准模型至 arena/ledger_v20_baseline.json，用于实盘净值同台对比"""
    if dry_run or (not os.path.exists(LEDGER_V20_PATH)) or (not is_real_trading_day(scan_data, mkt)):
        return
    m_info = scan_data["markets"][mkt]
    today_dt = scan_data["market_windows"][mkt]["expected_trading_date"]
    m_stocks = [s for s in scan_data["all_stocks"] if s["market"] == mkt]
    stock_map = {s["ticker"]: s for s in m_stocks}
    bench_map = {b["ticker"]: b for b in m_info["broad_benchmarks"]}
    meta_cluster = {x["ticker"]: x.get("cluster", "") for x in pe.CORE_UNIVERSE if x["market"] == mkt}
    live_quotes = pe.fetch_realtime_quotes([s["ticker"] for s in m_stocks] + [b["ticker"] for b in m_info["broad_benchmarks"]], check_us_ext=False)
    dummy_exec: List[Dict] = []

    lg = pe.load_ledger(LEDGER_V20_PATH)
    acct = lg["accounts"][mkt]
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
            try_exec_trade(mkt, "SELL", tk, 0, pos["cabin"], "v2.0尾盘止损", False, dummy_exec, ledger_path=LEDGER_V20_PATH, allow_moc_catchup=allow_moc_catchup, quote_map=live_quotes)
        elif pos["cabin"] == "SHORT_DIP" and cur_px >= live["ma5"]:
            try_exec_trade(mkt, "SELL", tk, 0, "SHORT_DIP", "v2.0尾盘MA5止盈", False, dummy_exec, ledger_path=LEDGER_V20_PATH, allow_moc_catchup=allow_moc_catchup, quote_map=live_quotes)
        elif pos["cabin"] == "LONG_CORE" and cur_px < live["ma200"] * 0.985:
            try_exec_trade(mkt, "SELL", tk, 0, "LONG_CORE", "v2.0跌破年线离场", False, dummy_exec, ledger_path=LEDGER_V20_PATH, allow_moc_catchup=allow_moc_catchup, quote_map=live_quotes)

    st = pe.cmd_status(mkt, ledger_path=LEDGER_V20_PATH)["accounts"][mkt]
    total_eq = st["total_equity"]
    long_core_pct = st["cabin_exposure_pct"].get("LONG_CORE", 0.0)
    short_dip_pct = st["cabin_exposure_pct"].get("SHORT_DIP", 0.0)
    held_set = {p["ticker"] for p in st["positions"]}

    def cl_w(cn: str) -> float:
        return sum(p["market_value_local"] for p in st["positions"] if meta_cluster.get(p["ticker"]) == cn) / max(total_eq, 1.0) * 100.0

    bull_benches = [b for b in m_info["broad_benchmarks"] if b["above_ma200"] and b["comp_mom_3_6_12_pct"] > 1.5]
    is_bull = len(bull_benches) > 0
    if is_bull and bull_benches[0]["ticker"] not in held_set and long_core_pct < 35.0:
        if try_exec_trade(mkt, "BUY", bull_benches[0]["ticker"], round(total_eq * 0.25, 0), "LONG_CORE", "v2.0宽基底仓", False, dummy_exec, ledger_path=LEDGER_V20_PATH, allow_moc_catchup=allow_moc_catchup, quote_map=live_quotes):
            held_set.add(bull_benches[0]["ticker"])
            long_core_pct += 25.0

    cap = 48.0 if is_bull else 25.0
    v2_leaders = sorted([s for s in m_stocks if s["above_ma200"] and not s["exceeds_10pct_single_cap"]], key=lambda z: z["comp_mom_3_6_12_pct"], reverse=True)
    for ld in v2_leaders:
        if long_core_pct >= cap - 4.0:
            break
        if ld["ticker"] in held_set or ld["close"] < ld["ma50"] or ld["rsi2"] >= 85.0 or cl_w(ld["cluster"]) + 8.0 > 24.5:
            continue
        if try_exec_trade(mkt, "BUY", ld["ticker"], round(total_eq * 0.08, 0), "LONG_CORE", "v2.0等权8%底仓", False, dummy_exec, ledger_path=LEDGER_V20_PATH, allow_moc_catchup=allow_moc_catchup, quote_map=live_quotes):
            held_set.add(ld["ticker"])
            long_core_pct += 8.0
            st = pe.cmd_status(mkt, ledger_path=LEDGER_V20_PATH)["accounts"][mkt]

    v2_dips = [s for s in m_stocks if s["above_ma200"] and s["close"] < s["ma5"] and s["rsi2"] <= pe.ACCOUNT_SPECS[mkt]["rsi_dip_threshold"] and not s["exceeds_10pct_single_cap"]]
    for dp in v2_dips:
        if short_dip_pct >= 21.0:
            break
        if dp["ticker"] in held_set or cl_w(dp["cluster"]) + 7.0 > 24.5:
            continue
        if try_exec_trade(mkt, "BUY", dp["ticker"], round(total_eq * 0.07, 0), "SHORT_DIP", "v2.0等权7%接针", False, dummy_exec, ledger_path=LEDGER_V20_PATH, allow_moc_catchup=allow_moc_catchup, quote_map=live_quotes):
            held_set.add(dp["ticker"])
            short_dip_pct += 7.0
            st = pe.cmd_status(mkt, ledger_path=LEDGER_V20_PATH)["accounts"][mkt]


def execute_full_market_tail_bundle(
    mkt: str,
    scan_data: Dict,
    dry_run: bool,
    executed: List[Dict],
    allow_moc_catchup: bool = False,
) -> None:
    """在同一时间点对主盘(v3.5) + 对照组A(v3.0) + 对照组B(v2.0) 同步完成尾盘决算并刷新挂单簿"""
    ensure_arena_initialized(dry_run=dry_run)
    run_v35_market_tail_strategy(mkt, scan_data, dry_run, executed, allow_moc_catchup=allow_moc_catchup, ledger_path=pe.LEDGER_PATH, mode="v3.5")
    if not dry_run and os.path.exists(LEDGER_V30_PATH):
        dummy30: List[Dict] = []
        run_v35_market_tail_strategy(mkt, scan_data, False, dummy30, allow_moc_catchup=allow_moc_catchup, ledger_path=LEDGER_V30_PATH, mode="v3.0")
    run_v20_baseline_tail_strategy(mkt, scan_data, dry_run, allow_moc_catchup=allow_moc_catchup)
    rebuild_virtual_resting_orders(scan_data, dry_run=dry_run)


# ==================== 5. 富文本微信报表生成 (含五档盘口、状态分、赛马榜与影子归因) ====================

def format_markdown_report(
    title_tag: str,
    status_all: Dict,
    scan_data: Dict,
    executed: List[Dict],
    focus_mkts: Tuple[str, ...] = ("CN", "HK", "US"),
    include_arena: bool = True,
) -> str:
    lines: List[str] = []
    vix_info = scan_data["us_vix"]
    shield_str = "🚨已激活(冻结亚太新开多单)" if vix_info.get("us_overnight_shock") else "🟢正常"
    lines.append(
        f"> 🕒 **核算时间**：`{status_all['as_of_time']}` ｜ **引擎**：`v3.5 全时段五档盘口版`\n"
        f"> 🌡️ **美股 VIX**：`{vix_info['vix']}` (`{vix_info.get('vix_day_chg_pct', 0):+.2f}%`) ｜ **隔夜风暴护盾**：`{shield_str}`"
    )
    lines.append("")

    # 1. 本次实盘自动成交明细 (含 Bid1/Ask1 对手价回执)
    if executed:
        lines.append("### 🚨 本次实盘自动成交回执 (五档对手价撮合)")
        for t in executed:
            act_icon = "🟢买入" if "BUY" in t.get("action", "") else "🔴卖出"
            tk = t.get("ticker", "")
            nm = t.get("name", tk)
            sh = t.get("shares", "-")
            px = t.get("price_local", "-")
            ccy = t.get("currency", "")
            fee = t.get("fee_local", 0)
            emode = t.get("exec_mode", "COUNTERPARTY")
            rpnl = t.get("realized_pnl_local")
            rpnl_str = f" ｜ **实现盈亏 `{rpnl:+.2f} {ccy}`**" if rpnl is not None else ""
            lines.append(
                f"- **{act_icon} `{tk}` ({nm})**：`{sh}` 股 @ **`{px} {ccy}`** (`{emode}`, 费用 `{fee}`){rpnl_str} — *{t.get('reason', '')}*"
            )
        lines.append("")
    else:
        lines.append("> 📌 *本时段实时盘口巡检无新增买卖触发，虚拟限价止盈/止损挂单严密值守中。*")
        lines.append("")

    # 2. 三大独立百万本币账户总览 (含 0-100 市场状态分)
    lines.append("### 💰 三大独立百万本币账户总览 (`v3.5` 主盘)")
    for m in ("CN", "HK", "US"):
        ac = status_all["accounts"][m]
        sym = ac["symbol"]
        reg = scan_data["markets"][m]["regime"]
        pnl_sign = "+" if ac["net_pnl"] >= 0 else ""
        bench_list = scan_data["markets"][m]["broad_benchmarks"]
        b_main = next((b for b in bench_list if b["ticker"] == PRIMARY_BENCH[m]), bench_list[0] if bench_list else None)
        b_str = f"`{b_main['name']}` `{b_main['day_chg_pct']:+.2f}%`" if b_main else ""
        eq_pct = round(
            ac["cabin_exposure_pct"].get("LONG_CORE", 0)
            + ac["cabin_exposure_pct"].get("SHORT_DIP", 0)
            + ac["cabin_exposure_pct"].get("GAP_FADE", 0),
            1,
        )
        hdg_pct = ac["cabin_exposure_pct"].get("HEDGE", 0.0)
        res_pct = ac["cabin_exposure_pct"].get("RESERVOIR", 0.0)
        lines.append(
            f"- **{ac['label']}**：总权益 **`{sym}{ac['total_equity']:,.2f}`** ｜ 净值 **`{ac['unit_nav']:.4f}`** ｜ "
            f"累计净利 **`{pnl_sign}{sym}{ac['net_pnl']:,.2f}` (`{ac['net_return_pct']:+.2f}%`)**\n"
            f"  - *状态分 `{reg['score_0_100']}/100` (目标上限 `{reg['target_core_cap_pct']}%`) ｜ 权益 `{eq_pct}%` / 对冲 `{hdg_pct}%` / 水库现金 `{res_pct}%` ｜ 最大回撤 `{ac['max_drawdown_pct']}%` ｜ 基准 {b_str}*"
        )
    lines.append("")

    # 3. 逐笔持仓与五档止盈止损表
    lines.append("### 📋 当前持仓与实时止盈止损明细")
    for m in focus_mkts:
        ac = status_all["accounts"][m]
        sym = ac["symbol"]
        lines.append(f"#### {ac['label']}（机动现金 `{sym}{ac['uninvested_cash']:,.2f}`）")
        if not ac["positions"]:
            lines.append("- *当前 100% 本币现金待命，等待有效信号开仓。*")
            continue
        for p in ac["positions"]:
            psign = "+" if p["unrealized_pnl_local"] >= 0 else ""
            be_tag = "🔒保本棘轮已锁定" if p.get("breakeven_ratcheted") else ""
            pt_tag = "✅已止盈65%" if p.get("partial_tp_done") else ""
            extra_tag = f" ({' '.join(x for x in (be_tag, pt_tag) if x)})" if (be_tag or pt_tag) else ""
            if p["cabin"] == "RESERVOIR":
                rule_s = "本币无风险水库 (T+0随时抽水)"
            elif p["cabin"] in ("SHORT_DIP", "GAP_FADE"):
                rule_s = f"🎯限价MA5止盈 `{sym}{p['live_ma5_tp']}` / 止损 `{sym}{p['stop_loss_local']}`{extra_tag}"
            elif p["cabin"] == "HEDGE":
                rule_s = f"🛡️跨资产对冲 / 止损 `{sym}{p['stop_loss_local']}`"
            else:
                rule_s = f"🛡️止损 `{sym}{p['stop_loss_local']}` / 吊灯 `{sym}{p['live_chandelier_exit']}`{extra_tag}"
            lines.append(
                f"- **`{p['ticker']}` {p['name']}** (`{p['cabin']}` `{p['weight_pct']}%`)：`{p['shares']}`股 ｜ "
                f"成本 `{sym}{p['avg_cost_local']}` → 现价 **`{sym}{p['current_price_local']}`** (`Bid1:{p['bid1_local']}/Ask1:{p['ask1_local']}`) ｜ "
                f"浮盈 **`{psign}{sym}{p['unrealized_pnl_local']:,.2f}` (`{p['unrealized_pnl_pct']:+.2f}%`)** ｜ {rule_s}"
            )
        lines.append("")

    # 4. 三代模型实时平行赛马榜 & 影子离场归因
    if include_arena and os.path.exists(LEDGER_V30_PATH) and os.path.exists(LEDGER_V20_PATH):
        try:
            st30 = pe.cmd_status("ALL", use_live_quotes=False, ledger_path=LEDGER_V30_PATH)
            st20 = pe.cmd_status("ALL", use_live_quotes=False, ledger_path=LEDGER_V20_PATH)
            lines.append("### 🏆 三代策略同台实盘赛马榜 (`v3.5` vs `v3.0` vs `v2.0`)")
            for m in ("CN", "HK", "US"):
                r35 = status_all["accounts"][m]["net_return_pct"]
                r30 = st30["accounts"][m]["net_return_pct"]
                r20 = st20["accounts"][m]["net_return_pct"]
                lbl = status_all["accounts"][m]["label"]
                lines.append(
                    f"- **{lbl}**：🥇 `v3.5全时段` **`{r35:+.2f}%`** ｜ 🥈 `v3.0常规五层` `{r30:+.2f}%` ｜ 🥉 `v2.0初代基准` `{r20:+.2f}%`"
                )
            ar_st = update_shadow_attribution(scan_data, dry_run=True)
            exits = ar_st.get("shadow_exits", [])[-3:]
            if exits:
                lines.append("- **🔬 最近卖出后影子追踪**：" + "；".join(
                    f"`{e['ticker']}` 离场后 `{e['days_tracked']}d` 变动 `{e['post_exit_chg_pct']:+.2f}%` (规避回撤 `{e['mae_avoided_drop_pct']:+.2f}%`)"
                    for e in exits
                ))
            lines.append("")
        except Exception:
            pass

    return "\n".join(lines)


# ==================== 6. 单次/窗口调度入口 (供手动测试、补结算与驻留器调用) ====================

def run_single_pass(session: str = "auto", dry_run: bool = False) -> Tuple[List[Dict], bool]:
    """
    执行一次完整的策略检查/窗口决算（含排队延迟盘后 MOC 官方收盘价补结算与日报补推）。
    返回 (本次成交列表, 是否已推送微信报告)。
    """
    ensure_arena_initialized(dry_run=dry_run)
    scan_data = pe.cmd_scan(include_live_quotes=True)
    if not dry_run:
        with open(os.path.join(pe.BASE_DIR, "latest_scan.json"), "w", encoding="utf-8") as sf:
            json.dump(scan_data, sf, indent=2, ensure_ascii=False)
    update_shadow_attribution(scan_data, dry_run=dry_run)

    lg = pe.load_ledger(pe.LEDGER_PATH)
    exec_log = lg.setdefault("cloud_exec_log", {})

    bj_now = pe.get_beijing_now()
    et_now, et_tz = pe.get_us_eastern_now()
    bj_date = bj_now.strftime("%Y-%m-%d")
    et_date = et_now.strftime("%Y-%m-%d")

    win_cn = scan_data["market_windows"]["CN"]
    win_hk = scan_data["market_windows"]["HK"]
    win_us = scan_data["market_windows"]["US"]

    executed: List[Dict] = []
    should_send_close_report = False
    report_title = ""
    focus_mkts: Tuple[str, ...] = ("CN", "HK", "US")

    if session == "report_only":
        rebuild_virtual_resting_orders(scan_data, dry_run=dry_run)
        status_all = pe.cmd_status("ALL")
        title = f"🐱 猫粮守护一号(v3.5) · 三账户实时持仓与赛马快报 ({bj_date})"
        body = format_markdown_report(title, status_all, scan_data, executed, ("CN", "HK", "US"))
        print(body)
        if not dry_run:
            res = notifier.send_wechat_notification(title, body)
            print("[NOTIFIER]", json.dumps(res, ensure_ascii=False))
        return executed, True

    # 构建实时报价字典并先跑一遍高频风控/盘前缺口/限价止盈
    all_watch = [s["ticker"] for s in scan_data["all_stocks"]] + [
        b["ticker"]
        for m in ("US", "CN", "HK")
        for b in (scan_data["markets"][m]["broad_benchmarks"] + scan_data["markets"][m]["hedge_etfs"] + scan_data["markets"][m]["reservoir_etfs"])
    ]
    live_quotes = pe.fetch_realtime_quotes(all_watch)
    run_realtime_quote_tick(scan_data, live_quotes, dry_run, executed)

    # 自动解析或盘后排队延迟补结算判定
    # 1) A股尾盘决断 (14:35-15:05 实时尾盘，或 15:06-19:30 若今日排队漏跑则触发 MOC 收盘价补结算)
    cn_key = f"CN_TAIL_{bj_date}"
    if session == "cn_tail" or (
        session == "auto"
        and (win_cn["is_tail_window"] or (win_cn.get("is_moc_catchup_window") and cn_key not in exec_log))
    ):
        if cn_key not in pe.load_ledger().get("cloud_exec_log", {}):
            is_moc = bool(win_cn.get("is_moc_catchup_window") and not win_cn["is_open"])
            execute_full_market_tail_bundle("CN", scan_data, dry_run, executed, allow_moc_catchup=is_moc)
            if not dry_run:
                lg2 = pe.load_ledger()
                lg2.setdefault("cloud_exec_log", {})[cn_key] = bj_now.strftime("%Y-%m-%d %H:%M:%S") + (" (MOC_CATCHUP)" if is_moc else "")
                pe.save_ledger(lg2)

    # 2) 港股尾盘决断 + 亚太双市收盘日报 (15:35-16:10 实时尾盘，16:11-16:35 窄窗MOC补结算，15:45-21:00 确保收盘日报必达)
    hk_key = f"HK_TAIL_{bj_date}"
    asia_rep_key = f"ASIA_CLOSE_REPORT_{bj_date}"
    if session == "hk_close" or (
        session == "auto"
        and (win_hk["is_tail_window"] or (win_hk.get("is_moc_catchup_window") and hk_key not in exec_log))
    ):
        if hk_key not in pe.load_ledger().get("cloud_exec_log", {}):
            is_moc = bool(win_hk.get("is_moc_catchup_window") and not win_hk["is_open"])
            execute_full_market_tail_bundle("HK", scan_data, dry_run, executed, allow_moc_catchup=is_moc)
            if not dry_run:
                lg2 = pe.load_ledger()
                lg2.setdefault("cloud_exec_log", {})[hk_key] = bj_now.strftime("%Y-%m-%d %H:%M:%S") + (" (MOC_CATCHUP)" if is_moc else "")
                pe.save_ledger(lg2)

    if (session == "hk_close" or (session == "auto" and win_hk.get("is_close_report_window"))) and (
        asia_rep_key not in pe.load_ledger().get("cloud_exec_log", {})
        and (is_real_trading_day(scan_data, "CN") or is_real_trading_day(scan_data, "HK"))
    ):
        should_send_close_report = True
        report_title = f"📊 猫粮守护一号(v3.5) · A股&港股收盘盈利与赛马日报 ({bj_date})"
        focus_mkts = ("CN", "HK", "US")
        if not dry_run:
            lg2 = pe.load_ledger()
            lg2.setdefault("cloud_exec_log", {})[asia_rep_key] = bj_now.strftime("%Y-%m-%d %H:%M:%S")
            pe.save_ledger(lg2)

    # 3) 美股尾盘决断 + 三账户日终总报 (15:35-16:05 ET 实时尾盘，16:06-16:35 ET 窄窗MOC补结算，15:45-21:30 ET 确保日终总报必达)
    us_key = f"US_TAIL_{et_date}"
    us_rep_key = f"US_CLOSE_REPORT_{et_date}"
    if session == "us_close" or (
        session == "auto"
        and (win_us["is_tail_window"] or (win_us.get("is_moc_catchup_window") and us_key not in exec_log))
    ):
        if us_key not in pe.load_ledger().get("cloud_exec_log", {}):
            is_moc = bool(win_us.get("is_moc_catchup_window") and not win_us["is_open"])
            execute_full_market_tail_bundle("US", scan_data, dry_run, executed, allow_moc_catchup=is_moc)
            if not dry_run:
                lg2 = pe.load_ledger()
                lg2.setdefault("cloud_exec_log", {})[us_key] = bj_now.strftime("%Y-%m-%d %H:%M:%S") + (" (MOC_CATCHUP)" if is_moc else "")
                pe.save_ledger(lg2)

    if (session == "us_close" or (session == "auto" and win_us.get("is_close_report_window"))) and (
        us_rep_key not in pe.load_ledger().get("cloud_exec_log", {}) and is_real_trading_day(scan_data, "US")
    ):
        should_send_close_report = True
        report_title = f"🌎 猫粮守护一号(v3.5) · 美股收盘暨三账户日终赛马总报 ({et_date})"
        focus_mkts = ("US", "CN", "HK")
        if not dry_run:
            lg2 = pe.load_ledger()
            lg2.setdefault("cloud_exec_log", {})[us_rep_key] = bj_now.strftime("%Y-%m-%d %H:%M:%S")
            pe.save_ledger(lg2)

    # 刷新虚拟条件挂单簿
    rebuild_virtual_resting_orders(scan_data, dry_run=dry_run)

    pushed_report = False
    if should_send_close_report or len(executed) > 0:
        status_all = pe.cmd_status("ALL", record_snapshot_note=report_title[:32] if should_send_close_report else None)
        if not report_title:
            report_title = f"🚨 猫粮守护一号(v3.5) · 实时盘口成交通知与最新盈利 ({bj_now.strftime('%m-%d %H:%M:%S')})"
        body = format_markdown_report(report_title, status_all, scan_data, executed, focus_mkts)
        print(body)
        if not dry_run:
            res = notifier.send_wechat_notification(report_title, body)
            print("[NOTIFIER]", json.dumps(res, ensure_ascii=False))
        pushed_report = True
    else:
        print(f"[AUTO_TRADER] {bj_now.strftime('%H:%M:%S')} 巡检完成：无新增成交且非收盘报表时点，静默值守。")

    return executed, pushed_report


def main() -> None:
    parser = argparse.ArgumentParser(description="NekoCapital v3.5 Full-Session Tri-Account Auto Trader & Arena")
    parser.add_argument(
        "--session",
        default="auto",
        choices=["auto", "cn_tail", "hk_close", "us_open", "us_close", "intraday_guard", "report_only"],
        help="Execution session mode",
    )
    parser.add_argument("--dry-run", action="store_true", help="Simulate without mutating ledger or pushing notifications")
    args = parser.parse_args()
    run_single_pass(session=args.session, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
