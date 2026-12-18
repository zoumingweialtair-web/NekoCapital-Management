#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
美·港·A 三账户独立本币百万量化模拟实盘引擎 (v2.0 Tri-Account Native-Currency & Live-Window Edition)
- 三大独立本币实盘账户 (各自独立核算净值、仓位、回撤与风控红线, 互不混用汇兑):
  1) 🇺🇸 美股账户 (US): 初始本金 $1,000,000.00 USD | T+0 | 单边摩擦 0.03% | 正常交易时段: 美东 09:30-16:00 (冬令时北京 22:30-05:00 / 夏令时 21:30-04:00)
  2) 🇨🇳 A股账户 (CN): 初始本金 ¥1,000,000.00 CNY | T+1 锁仓 | 100股整手 | 个股买 0.04% / 卖 0.09%(含印花税), ETF免印花税 | 交易时段: 北京 09:30-11:30, 13:00-15:00 (个股开仓严锁 14:40-15:00 尾盘窗口)
  3) 🇭🇰 港股账户 (HK): 初始本金 HK$1,000,000.00 HKD | T+0 | 港股真实每手股数 | 个股单边 0.15%(含印花税, 双边0.30%, RSI2<=8), ETF免印花税 | 交易时段: 北京 09:30-12:00, 13:00-16:08
- 支持命令:
  * python portfolio_engine.py init                         -> 初始化三大独立百万本币账户 (US $1M / CN ¥1M / HK HK$1M)
  * python portfolio_engine.py scan                         -> 扫描三地宽基双动量、MA200牛熊灯号、实时开休市窗口与各市场精确买卖信号
  * python portfolio_engine.py status [ALL|US|CN|HK]        -> 按各市场最新实时价格重估三大独立账户净值 (Mark-to-Market)、持仓盈亏与风控合规度
  * python portfolio_engine.py trade <BUY|SELL> <TICKER> <LOCAL_AMT> <LONG_CORE|MID_TREND|SHORT_DIP|RESERVOIR> "<REASON>" [--force-offhours]
"""

import datetime
import json
import math
import os
import shutil
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Optional, Tuple

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LEDGER_PATH = os.path.join(BASE_DIR, "ledger.json")

ACCOUNT_SPECS = {
    "US": {
        "account_id": "US",
        "label": "🇺🇸 美股美元账户",
        "currency": "USD",
        "symbol": "$",
        "initial_capital": 1000000.00,
        "stock_buy_fee": 0.0003,
        "stock_sell_fee": 0.0003,
        "etf_buy_fee": 0.0003,
        "etf_sell_fee": 0.0003,
        "cash_etf_fee": 0.0001,
        "t_plus_1_stocks": False,
        "rsi_dip_threshold": 10.0,
    },
    "CN": {
        "account_id": "CN",
        "label": "🇨🇳 A股人民币账户",
        "currency": "CNY",
        "symbol": "¥",
        "initial_capital": 1000000.00,
        "stock_buy_fee": 0.0004,
        "stock_sell_fee": 0.0009,
        "etf_buy_fee": 0.0003,
        "etf_sell_fee": 0.0003,
        "cash_etf_fee": 0.0001,
        "t_plus_1_stocks": True,
        "rsi_dip_threshold": 10.0,
    },
    "HK": {
        "account_id": "HK",
        "label": "🇭🇰 港股港币账户",
        "currency": "HKD",
        "symbol": "HK$",
        "initial_capital": 1000000.00,
        "stock_buy_fee": 0.0015,
        "stock_sell_fee": 0.0015,
        "etf_buy_fee": 0.0005,
        "etf_sell_fee": 0.0005,
        "cash_etf_fee": 0.0002,
        "t_plus_1_stocks": False,
        "rsi_dip_threshold": 8.0,
    },
}

# 港股真实每手股数表
HK_LOT_SIZES = {
    "2800.HK": 500,
    "3033.HK": 200,
    "3053.HK": 10,
    "0700.HK": 100,
    "3690.HK": 100,
    "9988.HK": 100,
    "9999.HK": 100,
    "0388.HK": 100,
    "0941.HK": 500,
    "0883.HK": 1000,
    "1211.HK": 500,
}

FX_TICKERS = ["USDCNY=X", "USDHKD=X"]

# 三地核心宽基与本币无风险水库资产
BENCHMARKS = [
    # 🇺🇸 美股
    {"ticker": "SPY",       "market": "US", "name": "标普500ETF",       "role": "BROAD"},
    {"ticker": "QQQ",       "market": "US", "name": "纳指100ETF",       "role": "BROAD"},
    {"ticker": "^VIX",      "market": "US", "name": "美股VIX恐慌指数",   "role": "VOL"},
    {"ticker": "^VIX3M",    "market": "US", "name": "美股3月期VIX",     "role": "VOL"},
    {"ticker": "GLD",       "market": "US", "name": "黄金ETF",          "role": "GOLD"},
    {"ticker": "SGOV",      "market": "US", "name": "0-3月美债水库",    "role": "CASH"},
    # 🇭🇰 港股
    {"ticker": "2800.HK",   "market": "HK", "name": "盈富基金(恒指)",   "role": "BROAD"},
    {"ticker": "3033.HK",   "market": "HK", "name": "南方恒生科技",     "role": "BROAD"},
    {"ticker": "3053.HK",   "market": "HK", "name": "南方港元货币水库", "role": "CASH"},
    # 🇨🇳 A股
    {"ticker": "510300.SS", "market": "CN", "name": "沪深300ETF",       "role": "BROAD"},
    {"ticker": "515180.SS", "market": "CN", "name": "中证红利ETF",      "role": "BROAD"},
    {"ticker": "159915.SZ", "market": "CN", "name": "创业板ETF",        "role": "BROAD"},
    {"ticker": "511880.SS", "market": "CN", "name": "银华日利货币水库", "role": "CASH"},
    {"ticker": "511010.SS", "market": "CN", "name": "国债ETF水库",      "role": "CASH"},
]

# 三地精选宽护城河核心股票池 (各账户内单票严格 <= 10%, 同簇 <= 25%)
CORE_UNIVERSE = [
    # 🇺🇸 美股宽护城河代表 (14只精选)
    {"ticker": "MSFT",      "market": "US", "name": "微软",         "cluster": "US_TECH"},
    {"ticker": "GOOGL",     "market": "US", "name": "谷歌",         "cluster": "US_TECH"},
    {"ticker": "AAPL",      "market": "US", "name": "苹果",         "cluster": "US_TECH"},
    {"ticker": "META",      "market": "US", "name": "Meta",         "cluster": "US_TECH"},
    {"ticker": "NVDA",      "market": "US", "name": "英伟达",       "cluster": "US_SEMI"},
    {"ticker": "AVGO",      "market": "US", "name": "博通",         "cluster": "US_SEMI"},
    {"ticker": "ASML",      "market": "US", "name": "阿斯麦",       "cluster": "US_SEMI"},
    {"ticker": "BRK-B",     "market": "US", "name": "伯克希尔",     "cluster": "US_FIN"},
    {"ticker": "MA",        "market": "US", "name": "万事达卡",     "cluster": "US_FIN"},
    {"ticker": "SPGI",      "market": "US", "name": "标普全球",     "cluster": "US_FIN"},
    {"ticker": "COST",      "market": "US", "name": "好市多",       "cluster": "US_CONS"},
    {"ticker": "WMT",       "market": "US", "name": "沃尔玛",       "cluster": "US_CONS"},
    {"ticker": "ISRG",      "market": "US", "name": "直觉外科",     "cluster": "US_MED"},
    {"ticker": "TMO",       "market": "US", "name": "赛默飞世尔",   "cluster": "US_MED"},
    # 🇭🇰 港股宽护城河与高股息现金牛 (8只精选)
    {"ticker": "0700.HK",   "market": "HK", "name": "腾讯控股",     "cluster": "HK_NET"},
    {"ticker": "3690.HK",   "market": "HK", "name": "美团-W",       "cluster": "HK_NET"},
    {"ticker": "9988.HK",   "market": "HK", "name": "阿里巴巴-W",   "cluster": "HK_NET"},
    {"ticker": "9999.HK",   "market": "HK", "name": "网易-S",       "cluster": "HK_NET"},
    {"ticker": "0388.HK",   "market": "HK", "name": "香港交易所",   "cluster": "HK_FIN"},
    {"ticker": "0941.HK",   "market": "HK", "name": "中国移动(港)", "cluster": "HK_DIV"},
    {"ticker": "0883.HK",   "market": "HK", "name": "中国海洋石油", "cluster": "HK_DIV"},
    {"ticker": "1211.HK",   "market": "HK", "name": "比亚迪股份",   "cluster": "HK_MFG"},
    # 🇨🇳 A股宽护城河垄断与红利现金牛 (8只精选)
    {"ticker": "600519.SS", "market": "CN", "name": "贵州茅台",     "cluster": "CN_CONS"},
    {"ticker": "000333.SZ", "market": "CN", "name": "美的集团",     "cluster": "CN_CONS"},
    {"ticker": "600900.SS", "market": "CN", "name": "长江电力",     "cluster": "CN_DIV"},
    {"ticker": "600036.SS", "market": "CN", "name": "招商银行",     "cluster": "CN_FIN"},
    {"ticker": "601899.SS", "market": "CN", "name": "紫金矿业",     "cluster": "CN_RES"},
    {"ticker": "300750.SZ", "market": "CN", "name": "宁德时代",     "cluster": "CN_TECH"},
    {"ticker": "300760.SZ", "market": "CN", "name": "迈瑞医疗",     "cluster": "CN_MED"},
    {"ticker": "601088.SS", "market": "CN", "name": "中国神华",     "cluster": "CN_DIV"},
]


def _nth_sunday(year: int, month: int, n: int) -> datetime.date:
    first = datetime.date(year, month, 1)
    days_to_sun = (6 - first.weekday()) % 7
    return first + datetime.timedelta(days=days_to_sun + 7 * (n - 1))


def get_us_eastern_now(utc_now: Optional[datetime.datetime] = None) -> Tuple[datetime.datetime, str]:
    if utc_now is None:
        utc_now = datetime.datetime.now(datetime.timezone.utc)
    yr = utc_now.year
    dst_start_utc = datetime.datetime.combine(_nth_sunday(yr, 3, 2), datetime.time(7, 0), tzinfo=datetime.timezone.utc)
    dst_end_utc = datetime.datetime.combine(_nth_sunday(yr, 11, 1), datetime.time(6, 0), tzinfo=datetime.timezone.utc)
    if dst_start_utc <= utc_now < dst_end_utc:
        return utc_now.astimezone(datetime.timezone(datetime.timedelta(hours=-4))), "EDT"
    return utc_now.astimezone(datetime.timezone(datetime.timedelta(hours=-5))), "EST"


def get_beijing_now(utc_now: Optional[datetime.datetime] = None) -> datetime.datetime:
    if utc_now is None:
        utc_now = datetime.datetime.now(datetime.timezone.utc)
    return utc_now.astimezone(datetime.timezone(datetime.timedelta(hours=8)))


def get_market_window_info(mkt: str, utc_now: Optional[datetime.datetime] = None) -> Dict:
    bj = get_beijing_now(utc_now)
    et, et_tz = get_us_eastern_now(utc_now)

    if mkt == "CN":
        wd = bj.weekday()
        hm = bj.hour * 60 + bj.minute
        is_weekday = wd < 5
        in_morning = is_weekday and (9 * 60 + 30 <= hm <= 11 * 60 + 35)
        in_afternoon = is_weekday and (13 * 60 <= hm <= 15 * 60 + 20)
        in_tail = is_weekday and (14 * 60 + 35 <= hm <= 15 * 60 + 20)
        is_open = in_morning or in_afternoon
        phase = "🟢尾盘决断窗(14:35-15:20云端容差)" if in_tail else ("🟢盘中交易中" if is_open else "⚪休市中")
        return {
            "market": "CN",
            "expected_trading_date": bj.strftime("%Y-%m-%d"),
            "local_time": bj.strftime("%Y-%m-%d %H:%M:%S CST"),
            "is_open": is_open,
            "is_tail_window": in_tail,
            "phase": phase,
            "normal_hours_cst": "周一至周五 09:30-11:30, 13:00-15:00 (个股开仓限尾盘窗, 含云端Cron排队容差至15:20)",
        }
    elif mkt == "HK":
        wd = bj.weekday()
        hm = bj.hour * 60 + bj.minute
        is_weekday = wd < 5
        in_morning = is_weekday and (9 * 60 + 30 <= hm <= 12 * 60 + 5)
        in_afternoon = is_weekday and (13 * 60 <= hm <= 16 * 60 + 25)
        in_tail = is_weekday and (15 * 60 + 35 <= hm <= 16 * 60 + 25)
        is_open = in_morning or in_afternoon
        phase = "🟢尾盘/收市决算窗(15:35-16:25云端容差)" if in_tail else ("🟢盘中交易中" if is_open else "⚪休市中")
        return {
            "market": "HK",
            "expected_trading_date": bj.strftime("%Y-%m-%d"),
            "local_time": bj.strftime("%Y-%m-%d %H:%M:%S HKT"),
            "is_open": is_open,
            "is_tail_window": in_tail,
            "phase": phase,
            "normal_hours_cst": "周一至周五 09:30-12:00, 13:00-16:08 (含云端Cron排队容差至16:25)",
        }
    else:  # US
        wd = et.weekday()
        hm = et.hour * 60 + et.minute
        is_weekday = wd < 5
        is_open = is_weekday and (9 * 60 + 30 <= hm <= 16 * 60 + 25)
        in_tail = is_weekday and (15 * 60 + 35 <= hm <= 16 * 60 + 25)
        phase = f"🟢美股尾盘决算窗(15:35-16:25 {et_tz})" if in_tail else (f"🟢美股常规盘交易中({et_tz})" if is_open else f"⚪美股休市中({et_tz})")
        cst_span = "21:30-次日04:00" if et_tz == "EDT" else "22:30-次日05:00"
        return {
            "market": "US",
            "expected_trading_date": et.strftime("%Y-%m-%d"),
            "local_time": et.strftime(f"%Y-%m-%d %H:%M:%S {et_tz}") + f" (北京 {bj.strftime('%H:%M:%S')})",
            "is_open": is_open,
            "is_tail_window": in_tail,
            "phase": phase,
            "normal_hours_cst": f"美东周一至周五 09:30-16:00 ({et_tz}, 对应北京时间 {cst_span})",
        }


def fetch_ohlcv(symbol: str, rng: str = "2y") -> Dict:
    enc = urllib.parse.quote(symbol)
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{enc}?range={rng}&interval=1d&includePrePost=false"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    res = raw["chart"]["result"][0]
    meta = res.get("meta", {})
    ts = res.get("timestamp", [])
    q = res["indicators"]["quote"][0]
    adjs_raw = res["indicators"].get("adjclose", [{}])[0].get("adjclose", q["close"])
    epoch = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
    dates, opens, highs, lows, closes, adjs, vols = [], [], [], [], [], [], []
    for i in range(len(ts)):
        c = q["close"][i]
        a = adjs_raw[i] if i < len(adjs_raw) else c
        if c is None or c <= 0:
            continue
        dt = (epoch + datetime.timedelta(seconds=int(ts[i]))).strftime("%Y-%m-%d")
        dates.append(dt)
        opens.append(float(q["open"][i] or c))
        highs.append(float(q["high"][i] or c))
        lows.append(float(q["low"][i] or c))
        closes.append(float(c))
        adjs.append(float(a if (a and a > 0) else c))
        vols.append(float(q["volume"][i] or 0))
    rmp = meta.get("regularMarketPrice")
    if rmp and closes and abs(rmp - closes[-1]) / max(closes[-1], 1e-6) < 0.25:
        closes[-1] = float(rmp)
        highs[-1] = max(highs[-1], float(rmp))
        lows[-1] = min(lows[-1], float(rmp))
    return {
        "ticker": symbol,
        "currency": meta.get("currency", "USD"),
        "dates": dates,
        "open": opens,
        "high": highs,
        "low": lows,
        "close": closes,
        "adj": adjs,
        "vol": vols,
    }


def sma(vals: List[float], k: int) -> Optional[float]:
    if len(vals) < k:
        return None
    return sum(vals[-k:]) / k


def sma_fb(vals: List[float], k: int) -> float:
    m = min(len(vals), k)
    return sum(vals[-m:]) / max(1, m)


def wilder_rsi(closes: List[float], period: int = 2) -> float:
    if len(closes) <= period:
        return 50.0
    gains, losses = [], []
    for i in range(1, period + 1):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    ag, al = sum(gains) / period, sum(losses) / period
    for i in range(period + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (period - 1) + max(d, 0.0)) / period
        al = (al * (period - 1) + max(-d, 0.0)) / period
    return 100.0 if al == 0 else 100.0 - (100.0 / (1.0 + ag / al))


def calc_atr14(h: List[float], l: List[float], c: List[float]) -> float:
    trs = [h[0] - l[0]]
    for i in range(1, len(c)):
        trs.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))
    return sma_fb(trs, 14)


def ret_pct(vals: List[float], lookback: int) -> float:
    if len(vals) <= lookback:
        return ((vals[-1] / vals[0]) - 1.0) * 100.0
    return ((vals[-1] / vals[-1 - lookback]) - 1.0) * 100.0


def analyze_asset(item: Dict, d: Dict) -> Dict:
    c, h, l = d["close"], d["high"], d["low"]
    ad = d["adj"]
    last = c[-1]
    prev = c[-2] if len(c) >= 2 else last
    chg = ((last / prev) - 1.0) * 100.0
    ma5 = sma_fb(c, 5)
    ma50 = sma_fb(c, 50)
    ma200 = sma(c, 200) or ma50
    above200 = last > ma200
    dist200 = ((last / ma200) - 1.0) * 100.0
    rsi2 = wilder_rsi(c, 2)
    atr = calc_atr14(h, l, c)
    r3, r6, r12 = ret_pct(ad, 63), ret_pct(ad, 126), ret_pct(ad, 252)
    comp_mom = (r3 + r6 + r12) / 3.0
    high22 = max(h[-min(22, len(h)):])
    chandelier = round(high22 - 3.0 * atr, 2)
    stretch_entry = round(last - 0.5 * atr, 2)
    wide_stop = round(min(ma200 * 0.985, last - 2.5 * atr), 2)

    mkt = item["market"]
    rsi_buy_thresh = ACCOUNT_SPECS[mkt]["rsi_dip_threshold"]
    if item.get("role") == "CASH":
        sig = "🏦本币无风险水库"
    elif above200:
        if last < ma5 and rsi2 <= rsi_buy_thresh:
            sig = "🟢多头急跌接针买点"
        elif rsi2 >= 90:
            sig = "🔥多头短线超买(只持不追)"
        elif last >= ma50:
            sig = "📈多头趋势持有/底仓合格"
        else:
            sig = f"🟡年线上回踩整理(等RSI2≤{int(rsi_buy_thresh)})"
    else:
        if rsi2 <= 5.0:
            sig = "🟡年线下冰点(禁重仓)"
        else:
            sig = "🛡️年线下空头回避"

    lot = 100 if mkt == "CN" else (HK_LOT_SIZES.get(item["ticker"], 100) if mkt == "HK" else 1)
    min_lot_cost = round(last * lot, 2)

    return {
        "ticker": item["ticker"],
        "market": mkt,
        "market_label": ACCOUNT_SPECS[mkt]["label"],
        "name": item["name"],
        "cluster": item.get("cluster", item.get("role", "")),
        "currency": ACCOUNT_SPECS[mkt]["currency"],
        "lot_size": lot,
        "min_lot_cost_local": min_lot_cost,
        "exceeds_10pct_single_cap": (item.get("role") not in ("BROAD", "CASH", "GOLD")) and (min_lot_cost > ACCOUNT_SPECS[mkt]["initial_capital"] * 0.105),
        "as_of": d["dates"][-1],
        "close": round(last, 3 if item.get("role") in ("BROAD", "CASH") else 2),
        "day_chg_pct": round(chg, 2),
        "ma5": round(ma5, 3 if item.get("role") in ("BROAD", "CASH") else 2),
        "ma50": round(ma50, 2),
        "ma200": round(ma200, 2),
        "above_ma200": above200,
        "dist_ma200_pct": round(dist200, 1),
        "rsi2": round(rsi2, 1),
        "atr14": round(atr, 2),
        "comp_mom_3_6_12_pct": round(comp_mom, 2),
        "ret_12m_pct": round(r12, 2),
        "limit_stretch_entry": stretch_entry,
        "ma5_take_profit": round(ma5, 2),
        "chandelier_exit": chandelier,
        "cat_food_stop": wide_stop,
        "signal": sig,
    }


def default_ledger() -> Dict:
    now_str = get_beijing_now().strftime("%Y-%m-%d %H:%M:%S")
    accounts = {}
    for mkt, spec in ACCOUNT_SPECS.items():
        cap = spec["initial_capital"]
        accounts[mkt] = {
            "account_id": mkt,
            "label": spec["label"],
            "currency": spec["currency"],
            "symbol": spec["symbol"],
            "initial_capital": cap,
            "cash": cap,
            "peak_equity": cap,
            "max_drawdown_pct": 0.0,
            "positions": {},
            "trade_history": [],
            "nav_snapshots": [
                {
                    "time": now_str,
                    "total_equity": cap,
                    "nav": 1.0000,
                    "cash_and_reservoir_pct": 100.0,
                    "note": f"{spec['label']}建账：初始本金 {spec['symbol']}{cap:,.2f} {spec['currency']} 就绪，等待该市场正常交易窗口建仓",
                }
            ],
        }
    return {
        "version": "2.0-tri-account-native",
        "fund_name": "🐱 猫粮守护一号 · 美港A三大独立百万本币账户量化模拟实盘基金",
        "architecture_note": "美股($1,000,000 USD)、A股(¥1,000,000 CNY)、港股(HK$1,000,000 HKD) 三账户各自独立本币核算，严格在各市场正常交易时段内执行模拟建仓与调仓",
        "created_at": now_str,
        "accounts": accounts,
    }


def load_ledger() -> Dict:
    if not os.path.exists(LEDGER_PATH):
        lg = default_ledger()
        save_ledger(lg)
        return lg
    with open(LEDGER_PATH, "r", encoding="utf-8") as f:
        lg = json.load(f)
    if "accounts" not in lg:
        # 自动备份旧版合并账本并升级至 v2.0 三账户架构
        bak = os.path.join(BASE_DIR, "ledger_v1_unified_backup.json")
        shutil.copyfile(LEDGER_PATH, bak)
        lg = default_ledger()
        save_ledger(lg)
    return lg


def save_ledger(lg: Dict) -> None:
    with open(LEDGER_PATH, "w", encoding="utf-8") as f:
        json.dump(lg, f, indent=2, ensure_ascii=False)


def get_fx_rates(store: Dict) -> Dict[str, float]:
    usdcny = store["USDCNY=X"]["close"][-1] if "USDCNY=X" in store else 7.25
    usdhkd = store["USDHKD=X"]["close"][-1] if "USDHKD=X" in store else 7.78
    return {
        "CNY_to_CNY": 1.0,
        "USD_to_CNY": round(usdcny, 4),
        "HKD_to_CNY": round(usdcny / usdhkd, 4),
        "USD_to_HKD": round(usdhkd, 4),
    }


def _fee_rate_for(item: Dict, action: str) -> float:
    mkt = item["market"]
    spec = ACCOUNT_SPECS[mkt]
    role = item.get("role", "")
    is_buy = action.upper() == "BUY"
    if role == "CASH":
        return spec["cash_etf_fee"]
    if role in ("BROAD", "GOLD"):
        return spec["etf_buy_fee"] if is_buy else spec["etf_sell_fee"]
    return spec["stock_buy_fee"] if is_buy else spec["stock_sell_fee"]


def cmd_scan() -> Dict:
    all_items = BENCHMARKS + CORE_UNIVERSE
    syms = list(dict.fromkeys(FX_TICKERS + [x["ticker"] for x in all_items]))
    store: Dict[str, Dict] = {}
    errs: Dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=10) as pool:
        fmap = {pool.submit(fetch_ohlcv, s, "2y"): s for s in syms}
        for fut in as_completed(fmap):
            s = fmap[fut]
            try:
                store[s] = fut.result()
            except Exception as e:
                errs[s] = str(e)

    fx = get_fx_rates(store)
    bench_rows = [analyze_asset(x, store[x["ticker"]]) for x in BENCHMARKS if x["ticker"] in store and x["role"] != "VOL"]
    stock_rows = [analyze_asset(x, store[x["ticker"]]) for x in CORE_UNIVERSE if x["ticker"] in store]

    vix = store["^VIX"]["close"][-1] if "^VIX" in store else 20.0
    vix3m = store["^VIX3M"]["close"][-1] if "^VIX3M" in store else 20.0
    vix_ratio = round(vix / max(vix3m, 1e-6), 3)

    windows = {m: get_market_window_info(m) for m in ("US", "CN", "HK")}

    by_market = {}
    for m in ("US", "CN", "HK"):
        m_bench = sorted(
            [b for b in bench_rows if b["market"] == m and b["cluster"] in ("BROAD", "GOLD")],
            key=lambda z: z["comp_mom_3_6_12_pct"],
            reverse=True,
        )
        m_cash = [b for b in bench_rows if b["market"] == m and b["cluster"] == "CASH"]
        m_dips = [s for s in stock_rows if s["market"] == m and "接针买点" in s["signal"] and not s["exceeds_10pct_single_cap"]]
        m_leaders = sorted(
            [s for s in stock_rows if s["market"] == m and s["above_ma200"] and not s["exceeds_10pct_single_cap"]],
            key=lambda z: z["comp_mom_3_6_12_pct"],
            reverse=True,
        )
        m_ice = [s for s in stock_rows if s["market"] == m and (not s["above_ma200"]) and s["rsi2"] <= 5.0]
        by_market[m] = {
            "window": windows[m],
            "broad_benchmarks": m_bench,
            "reservoir_etfs": m_cash,
            "dip_buy_signals": m_dips,
            "above_ma200_eligible_leaders": m_leaders,
            "below_ma200_extreme_ice": m_ice,
        }

    return {
        "scan_time": get_beijing_now().strftime("%Y-%m-%d %H:%M:%S CST"),
        "market_windows": windows,
        "fx_rates": fx,
        "us_vix": {"vix": round(vix, 2), "vix3m": round(vix3m, 2), "term_ratio": vix_ratio},
        "markets": by_market,
        "all_stocks": stock_rows,
        "errors": errs,
    }


def cmd_trade(
    action: str,
    ticker: str,
    target_local_amount: float,
    cabin: str,
    reason: str,
    custom_price: Optional[float] = None,
    force_offhours: bool = False,
) -> Dict:
    lg = load_ledger()
    meta_map = {x["ticker"]: x for x in (BENCHMARKS + CORE_UNIVERSE)}
    default_mkt = "HK" if ticker.endswith(".HK") else ("CN" if ticker.endswith((".SS", ".SZ")) else "US")
    item = meta_map.get(ticker, {"ticker": ticker, "market": default_mkt, "name": ticker, "cluster": "OTHER"})
    mkt = item["market"]
    spec = ACCOUNT_SPECS[mkt]
    acct = lg["accounts"][mkt]
    is_cash_etf = item.get("role") == "CASH"
    is_broad_or_cash = item.get("role") in ("BROAD", "CASH", "GOLD")

    # 1. 严格校验该市场是否处于真实正常股票交易时间窗口
    win = get_market_window_info(mkt)
    if not force_offhours:
        if not win["is_open"]:
            raise ValueError(
                f"拒绝非正常交易时段下单 [{spec['label']}]：当前为 {win['local_time']} ({win['phase']})，"
                f"正常交易窗口为：{win['normal_hours_cst']}！"
            )
        # A股个股买入额外严格校验 14:40-15:00 尾盘确认窗口 (水库ETF 511880.SS/511010.SS 除外)
        if mkt == "CN" and action.upper() == "BUY" and (not is_cash_etf) and (not win["is_tail_window"]):
            raise ValueError(
                f"触发 A 股章程尾盘铁律：当前为 {win['local_time']}，A股权益标的严禁早盘/盘中追高，仅限 14:40-15:00 尾盘确认开仓！"
            )

    syms = list(dict.fromkeys([ticker] + list(acct["positions"].keys())))
    store = {s: fetch_ohlcv(s, "1y") for s in syms}
    d = store[ticker]
    exec_price = float(custom_price) if custom_price else d["close"][-1]
    today_date = get_beijing_now().strftime("%Y-%m-%d") if mkt in ("CN", "HK") else get_us_eastern_now()[0].strftime("%Y-%m-%d")
    now_str = get_beijing_now().strftime("%Y-%m-%d %H:%M:%S")

    # 计算该独立账户当前本币总权益
    pos_val_total = sum(p_obj["shares"] * store[p_tk]["close"][-1] for p_tk, p_obj in acct["positions"].items())
    total_eq = acct["cash"] + pos_val_total
    fee_rate = _fee_rate_for(item, action)

    if action.upper() == "BUY":
        existing_sh = acct["positions"].get(ticker, {}).get("shares", 0.0)
        existing_val = existing_sh * exec_price
        if (not is_broad_or_cash) and ((existing_val + target_local_amount) > total_eq * 0.105):
            raise ValueError(
                f"触发猫粮单票<=10%红线：[{spec['label']}] 个股 {ticker} 买入后市值将超过账户总权益 10% ({spec['symbol']}{total_eq*0.10:,.2f})！"
            )

        # 同簇 <= 25% 红线校验
        clust = item.get("cluster", "")
        if (not is_broad_or_cash) and clust:
            clust_val = 0.0
            for p_tk, p_obj in acct["positions"].items():
                p_meta = meta_map.get(p_tk, {})
                if p_meta.get("cluster") == clust:
                    clust_val += p_obj["shares"] * store[p_tk]["close"][-1]
            if (clust_val + target_local_amount) > total_eq * 0.255:
                raise ValueError(
                    f"触发同簇<=25%集中度红线：[{spec['label']}] {clust} 簇买入后占比将超过 25%！"
                )

        raw_shares = target_local_amount / (exec_price * (1.0 + fee_rate))
        if mkt == "CN":
            shares = math.floor(raw_shares / 100.0) * 100.0
        elif mkt == "HK":
            lot = HK_LOT_SIZES.get(ticker, 100)
            shares = math.floor(raw_shares / float(lot)) * float(lot)
        else:
            shares = round(raw_shares, 2)

        if shares <= 0:
            raise ValueError(
                f"金额不足买入最小整手：{ticker} 当前现价 {spec['symbol']}{exec_price}，目标金额 {spec['symbol']}{target_local_amount:,.2f}"
            )

        gross_amt = round(shares * exec_price, 2)
        fee_amt = round(gross_amt * fee_rate, 2)
        total_cost = round(gross_amt + fee_amt, 2)
        if total_cost > acct["cash"]:
            raise ValueError(
                f"[{spec['label']}] 可用本币现金不足：需 {spec['symbol']}{total_cost:,.2f}，当前可用 {spec['symbol']}{acct['cash']:,.2f}"
            )

        acct["cash"] = round(acct["cash"] - total_cost, 2)
        old = acct["positions"].get(ticker)
        if old:
            new_sh = round(old["shares"] + shares, 4)
            new_cost = round(old["cost_total_local"] + total_cost, 2)
            old["shares"] = new_sh
            old["cost_total_local"] = new_cost
            old["avg_price_local"] = round(((old["avg_price_local"] * (new_sh - shares)) + exec_price * shares) / new_sh, 4)
            old["last_buy_trading_date"] = today_date
        else:
            atr = calc_atr14(d["high"], d["low"], d["close"])
            ma5 = sma_fb(d["close"], 5)
            ma200 = sma(d["close"], 200) or sma_fb(d["close"], 50)
            high22 = max(d["high"][-min(22, len(d["high"])):])
            acct["positions"][ticker] = {
                "ticker": ticker,
                "name": item["name"],
                "market": mkt,
                "cabin": "RESERVOIR" if is_cash_etf else cabin,
                "currency": spec["currency"],
                "shares": shares,
                "avg_price_local": round(exec_price, 4),
                "cost_total_local": total_cost,
                "last_buy_trading_date": today_date,
                "t_plus_1_locked_on": today_date if (mkt == "CN" and not is_cash_etf) else None,
                "stop_loss_local": 0.0 if is_cash_etf else round(min(ma200 * 0.985, exec_price - 2.5 * atr), 2),
                "stop_25atr_local": 0.0 if is_cash_etf else round(exec_price - 2.5 * atr, 2),
                "take_profit_ma5_local": round(ma5, 2),
                "chandelier_exit_local": round(high22 - 3.0 * atr, 2),
                "thesis": reason,
            }

        acct["trade_history"].append({
            "time": now_str,
            "trading_date": today_date,
            "window_phase": win["phase"],
            "action": "BUY",
            "ticker": ticker,
            "name": item["name"],
            "cabin": "RESERVOIR" if is_cash_etf else cabin,
            "shares": shares,
            "price_local": round(exec_price, 4),
            "currency": spec["currency"],
            "gross_local": gross_amt,
            "fee_local": fee_amt,
            "net_cash_change_local": -total_cost,
            "reason": reason,
        })

    elif action.upper() == "SELL":
        pos = acct["positions"].get(ticker)
        if not pos:
            raise ValueError(f"[{spec['label']}] 当前未持有 {ticker}")
        if mkt == "CN" and (not is_cash_etf) and pos.get("last_buy_trading_date") == today_date:
            raise ValueError(
                f"触发 A 股 T+1 交割铁律：{ticker} 于今日 ({today_date}) 买入，最早次一交易日方可卖出！"
            )

        sell_all = target_local_amount <= 0 or target_local_amount >= pos["shares"] * exec_price * 0.98
        if sell_all:
            shares = pos["shares"]
        else:
            raw_sh = min(pos["shares"], target_local_amount / exec_price)
            if mkt == "CN":
                shares = math.floor(raw_sh / 100.0) * 100.0
            elif mkt == "HK":
                lot = HK_LOT_SIZES.get(ticker, 100)
                shares = math.floor(raw_sh / float(lot)) * float(lot)
            else:
                shares = round(raw_sh, 2)
        if shares <= 0:
            shares = pos["shares"]
            sell_all = True

        gross_amt = round(shares * exec_price, 2)
        fee_amt = round(gross_amt * fee_rate, 2)
        proceeds = round(gross_amt - fee_amt, 2)
        cost_portion = round(pos["cost_total_local"] * (shares / pos["shares"]), 2)
        realized_pnl = round(proceeds - cost_portion, 2)

        acct["cash"] = round(acct["cash"] + proceeds, 2)
        if sell_all or (pos["shares"] - shares) < 1e-4:
            del acct["positions"][ticker]
        else:
            pos["shares"] = round(pos["shares"] - shares, 4)
            pos["cost_total_local"] = round(pos["cost_total_local"] - cost_portion, 2)

        acct["trade_history"].append({
            "time": now_str,
            "trading_date": today_date,
            "window_phase": win["phase"],
            "action": "SELL",
            "ticker": ticker,
            "name": item["name"],
            "cabin": pos["cabin"],
            "shares": shares,
            "price_local": round(exec_price, 4),
            "currency": spec["currency"],
            "gross_local": gross_amt,
            "fee_local": fee_amt,
            "net_cash_change_local": proceeds,
            "realized_pnl_local": realized_pnl,
            "reason": reason,
        })
    else:
        raise ValueError("action must be BUY or SELL")

    save_ledger(lg)
    return cmd_status(target_mkt=mkt, record_snapshot_note=f"{action.upper()} {ticker} ({reason[:24]})")


def cmd_status(target_mkt: str = "ALL", record_snapshot_note: Optional[str] = None) -> Dict:
    lg = load_ledger()
    mkts = ["US", "CN", "HK"] if target_mkt.upper() == "ALL" else [target_mkt.upper()]
    meta_map = {x["ticker"]: x for x in (BENCHMARKS + CORE_UNIVERSE)}

    all_pos_syms = []
    for m in mkts:
        all_pos_syms.extend(list(lg["accounts"][m]["positions"].keys()))
    syms = list(dict.fromkeys(FX_TICKERS + all_pos_syms))

    store = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        fmap = {pool.submit(fetch_ohlcv, s, "1y"): s for s in syms}
        for fut in as_completed(fmap):
            s = fmap[fut]
            store[s] = fut.result()

    fx = get_fx_rates(store)
    acct_reports = {}
    now_str = get_beijing_now().strftime("%Y-%m-%d %H:%M:%S")

    for m in mkts:
        acct = lg["accounts"][m]
        spec = ACCOUNT_SPECS[m]
        win = get_market_window_info(m)
        cabin_val = {"LONG_CORE": 0.0, "MID_TREND": 0.0, "SHORT_DIP": 0.0, "RESERVOIR": acct["cash"]}
        pos_list = []
        total_mkt_val = 0.0
        total_fees_paid = round(sum(t.get("fee_local", 0.0) for t in acct["trade_history"]), 2)

        for tk, p in acct["positions"].items():
            d = store[tk]
            cur_px = d["close"][-1]
            mkt_val = round(p["shares"] * cur_px, 2)
            pnl_local = round(mkt_val - p["cost_total_local"], 2)
            pnl_pct = round((pnl_local / max(p["cost_total_local"], 1e-6)) * 100.0, 2)
            total_mkt_val += mkt_val

            is_cash_etf = meta_map.get(tk, {}).get("role") == "CASH" or p.get("cabin") == "RESERVOIR"
            cb = "RESERVOIR" if is_cash_etf else p.get("cabin", "LONG_CORE")
            cabin_val[cb] = round(cabin_val.get(cb, 0.0) + mkt_val, 2)

            ma5_now = round(sma_fb(d["close"], 5), 3 if is_cash_etf else 2)
            atr_now = calc_atr14(d["high"], d["low"], d["close"])
            high22_now = max(d["high"][-min(22, len(d["high"])):])
            chand_now = round(high22_now - 3.0 * atr_now, 2)

            pos_list.append({
                "ticker": tk,
                "name": p["name"],
                "cabin": cb,
                "shares": p["shares"],
                "currency": spec["currency"],
                "avg_cost_local": p["avg_price_local"],
                "current_price_local": round(cur_px, 4),
                "cost_total_local": p["cost_total_local"],
                "market_value_local": mkt_val,
                "unrealized_pnl_local": pnl_local,
                "unrealized_pnl_pct": pnl_pct,
                "live_ma5_tp": ma5_now,
                "live_chandelier_exit": chand_now,
                "stop_loss_local": p["stop_loss_local"],
                "stop_25atr_local": p.get("stop_25atr_local", p["stop_loss_local"]),
                "last_buy_date": p["last_buy_trading_date"],
                "t_plus_1_locked_on": p.get("t_plus_1_locked_on"),
                "thesis": p["thesis"],
            })

        total_eq = round(acct["cash"] + total_mkt_val, 2)
        for pd in pos_list:
            pd["weight_pct"] = round(pd["market_value_local"] / max(total_eq, 1.0) * 100.0, 2)

        acct["peak_equity"] = max(acct.get("peak_equity", spec["initial_capital"]), total_eq)
        cur_dd = round(((total_eq / acct["peak_equity"]) - 1.0) * 100.0, 2)
        acct["max_drawdown_pct"] = min(acct.get("max_drawdown_pct", 0.0), cur_dd)
        nav = round(total_eq / spec["initial_capital"], 4)

        if record_snapshot_note and (target_mkt.upper() in ("ALL", m)):
            acct["nav_snapshots"].append({
                "time": now_str,
                "total_equity": total_eq,
                "nav": nav,
                "cash_and_reservoir_pct": round(cabin_val["RESERVOIR"] / max(total_eq, 1.0) * 100.0, 1),
                "note": record_snapshot_note,
            })

        acct_reports[m] = {
            "account_id": m,
            "label": spec["label"],
            "window": win,
            "currency": spec["currency"],
            "symbol": spec["symbol"],
            "initial_capital": spec["initial_capital"],
            "total_equity": total_eq,
            "net_pnl": round(total_eq - spec["initial_capital"], 2),
            "net_return_pct": round(((total_eq / spec["initial_capital"]) - 1.0) * 100.0, 2),
            "unit_nav": nav,
            "max_drawdown_pct": acct["max_drawdown_pct"],
            "uninvested_cash": acct["cash"],
            "total_fees_paid": total_fees_paid,
            "cabin_exposure_local": {k: round(v, 2) for k, v in cabin_val.items()},
            "cabin_exposure_pct": {k: round(v / max(total_eq, 1.0) * 100.0, 1) for k, v in cabin_val.items()},
            "positions": sorted(pos_list, key=lambda x: x["market_value_local"], reverse=True),
            "recent_trades": acct["trade_history"][-8:],
        }

    save_ledger(lg)

    return {
        "fund_name": lg["fund_name"],
        "as_of_time": now_str + " CST",
        "reference_fx_rates": fx,
        "accounts": acct_reports,
    }


def main() -> None:
    cmd = sys.argv[1].lower() if len(sys.argv) > 1 else "status"
    if cmd == "init":
        if os.path.exists(LEDGER_PATH):
            bak = os.path.join(BASE_DIR, "ledger_v1_unified_backup.json")
            if not os.path.exists(bak):
                shutil.copyfile(LEDGER_PATH, bak)
        lg = default_ledger()
        save_ledger(lg)
        print(json.dumps(lg, indent=2, ensure_ascii=False))
    elif cmd == "scan":
        res = cmd_scan()
        with open(os.path.join(BASE_DIR, "latest_scan.json"), "w", encoding="utf-8") as sf:
            json.dump(res, sf, indent=2, ensure_ascii=False)
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif cmd == "status":
        tgt = sys.argv[2] if len(sys.argv) > 2 else "ALL"
        print(json.dumps(cmd_status(tgt), indent=2, ensure_ascii=False))
    elif cmd == "trade":
        force = "--force-offhours" in sys.argv
        args = [a for a in sys.argv[2:] if a != "--force-offhours"]
        act = args[0]
        tk = args[1]
        amt = float(args[2])
        cab = args[3]
        rsn = args[4]
        px = float(args[5]) if len(args) > 5 else None
        print(json.dumps(cmd_trade(act, tk, amt, cab, rsn, px, force_offhours=force), indent=2, ensure_ascii=False))
    else:
        print("Unknown command:", cmd)
        sys.exit(1)


if __name__ == "__main__":
    main()
