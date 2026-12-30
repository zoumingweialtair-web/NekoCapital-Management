#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
美·港·A 三账户独立本币百万量化模拟实盘引擎 (v3.5 Full-Session 24h & 5-Level Orderbook Edition)
- 三大独立本币实盘账户 (各自独立核算净值、仓位、回撤与风控红线, 互不混用汇兑):
  1) 🇺🇸 美股账户 (US): 初始本金 $1,000,000.00 USD | T+0 | 单边摩擦 0.03%
     - 支持盘前 (04:00-09:30 ET)、常规盘 (09:30-16:00 ET)、盘后 (16:00-20:00 ET) 全时段五档对手价(Bid1/Ask1)与点差保护(<=0.25%)
  2) 🇨🇳 A股账户 (CN): 初始本金 ¥1,000,000.00 CNY | 个股严格 T+1 锁仓 (货基/黄金/国债ETF支持T+0) | 100股整手
     - 个股买 0.04% / 卖 0.09%(含印花税), ETF免印花税 | 常规盘 09:30-11:30, 13:00-15:00 (个股开仓严锁 14:35-15:05 尾盘窗)
  3) 🇭🇰 港股账户 (HK): 初始本金 HK$1,000,000.00 HKD | T+0 | 港股真实每手股数
     - 个股单边 0.15%(含印花税, 双边0.30%, RSI2<=8), ETF免印花税 | 常规盘 09:30-12:00, 13:00-16:08
- v3.5 核心量化升级:
  * Layer 1: 0-100 连续市场状态评分 (趋势40 + 市场宽度35 + 波动安全度25) 动态映射目标风险上限
  * Layer 2: 本币跨资产全天候对冲舱 (HEDGE: 美股 GLD/IEF, A股 518880.SS/511010.SS/511260.SS, 港股 2840.HK/3110.HK)
  * Layer 3: 四因子夏普动量选股 (sharpe_score) + 断头台暴跌过滤器 (>3.2xATR 单日暴跌拒接飞刀)
  * Layer 4: 分市场定制 1/ATR 风险平价 + 60日相关系数去重 + 账户 20期波动率目标缩放 (<=13.5%)
  * Layer 5 & 全时段模块: 美股盘前/开盘错杀缺口反转 (GAP_FADE) + 65%/35% 分批止盈 + +2.2xATR 保本棘轮 + 隔夜美股风暴跨时区熔断盾
- 支持命令:
  * python portfolio_engine.py init                         -> 初始化三大独立百万本币账户
  * python portfolio_engine.py scan                         -> 扫描三地 0-100 状态分、跨资产对冲、四因子排序、五档盘口与全时段信号
  * python portfolio_engine.py quotes [TICKER1,TICKER2,...] -> 实时拉取腾讯五档 Bid1/Ask1 + Yahoo 美股盘前盘后最新盘口
  * python portfolio_engine.py status [ALL|US|CN|HK]        -> 实时盯市重估净值、自动执行 +2.2xATR 保本棘轮并输出风控报表
  * python portfolio_engine.py trade <BUY|SELL> <TICKER> <LOCAL_AMT> <LONG_CORE|HEDGE|SHORT_DIP|GAP_FADE|RESERVOIR> "<REASON>" [--force-offhours] [--ext-hours] [--moc-catchup]
"""

import copy
import datetime
import json
import math
import os
import shutil
import statistics
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Optional, Tuple

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LEDGER_PATH = os.path.join(BASE_DIR, "ledger.json")
ENGINE_VERSION = "3.5-fullsession-tri-account"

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

# 上交所/深交所明确支持场内 T+0 回转交易的货币/黄金/国债 ETF
CN_T0_ETFS = {"511880.SS", "518880.SS", "511010.SS", "511260.SS"}

# 港股真实每手股数表
HK_LOT_SIZES = {
    "2800.HK": 500,
    "3033.HK": 200,
    "3053.HK": 10,
    "2840.HK": 5,
    "3110.HK": 100,
    "0700.HK": 100,
    "3690.HK": 100,
    "9988.HK": 100,
    "9999.HK": 100,
    "0388.HK": 100,
    "0941.HK": 500,
    "0883.HK": 1000,
    "1211.HK": 500,
    "0005.HK": 400,
    "1088.HK": 500,
    "0002.HK": 500,
}

FX_TICKERS = ["USDCNY=X", "USDHKD=X"]

# 三地核心宽基、跨资产全天候对冲 ETF (HEDGE) 与本币无风险水库资产 (CASH)
BENCHMARKS = [
    # 🇺🇸 美股宽基 + 全天候对冲 + 水库
    {"ticker": "SPY",       "market": "US", "name": "标普500ETF",        "role": "BROAD", "cluster": "BROAD"},
    {"ticker": "QQQ",       "market": "US", "name": "纳指100ETF",        "role": "BROAD", "cluster": "BROAD"},
    {"ticker": "^VIX",      "market": "US", "name": "美股VIX恐慌指数",    "role": "VOL",   "cluster": "VOL"},
    {"ticker": "^VIX3M",    "market": "US", "name": "美股3月期VIX",      "role": "VOL",   "cluster": "VOL"},
    {"ticker": "GLD",       "market": "US", "name": "SPDR黄金ETF",       "role": "HEDGE", "cluster": "HEDGE_GOLD"},
    {"ticker": "IEF",       "market": "US", "name": "7-10年美债ETF",     "role": "HEDGE", "cluster": "HEDGE_BOND"},
    {"ticker": "SGOV",      "market": "US", "name": "0-3月美债水库",     "role": "CASH",  "cluster": "CASH"},
    # 🇭🇰 港股宽基 + 全天候对冲 + 水库
    {"ticker": "2800.HK",   "market": "HK", "name": "盈富基金(恒指)",    "role": "BROAD", "cluster": "BROAD"},
    {"ticker": "3033.HK",   "market": "HK", "name": "南方恒生科技",      "role": "BROAD", "cluster": "BROAD"},
    {"ticker": "2840.HK",   "market": "HK", "name": "SPDR金ETF(港)",     "role": "HEDGE", "cluster": "HEDGE_GOLD"},
    {"ticker": "3110.HK",   "market": "HK", "name": "GX恒生高股息ETF",   "role": "HEDGE", "cluster": "HEDGE_DIV"},
    {"ticker": "3053.HK",   "market": "HK", "name": "南方港元货币水库",  "role": "CASH",  "cluster": "CASH"},
    # 🇨🇳 A股宽基 + 全天候对冲 + 水库
    {"ticker": "510300.SS", "market": "CN", "name": "沪深300ETF",        "role": "BROAD", "cluster": "BROAD"},
    {"ticker": "515180.SS", "market": "CN", "name": "中证红利ETF",       "role": "BROAD", "cluster": "BROAD"},
    {"ticker": "159915.SZ", "market": "CN", "name": "创业板ETF",         "role": "BROAD", "cluster": "BROAD"},
    {"ticker": "518880.SS", "market": "CN", "name": "华安黄金ETF",       "role": "HEDGE", "cluster": "HEDGE_GOLD"},
    {"ticker": "511010.SS", "market": "CN", "name": "国债ETF",           "role": "HEDGE", "cluster": "HEDGE_BOND"},
    {"ticker": "511260.SS", "market": "CN", "name": "十年国债ETF",       "role": "HEDGE", "cluster": "HEDGE_BOND"},
    {"ticker": "511880.SS", "market": "CN", "name": "银华日利货币水库",  "role": "CASH",  "cluster": "CASH"},
]

# 三地精选宽护城河核心股票池 (各账户内单票严格 <= 10%, 同簇 <= 25%)
CORE_UNIVERSE = [
    # 🇺🇸 美股宽护城河代表 (18只跨簇龙头)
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
    {"ticker": "JPM",       "market": "US", "name": "摩根大通",     "cluster": "US_FIN"},
    {"ticker": "COST",      "market": "US", "name": "好市多",       "cluster": "US_CONS"},
    {"ticker": "WMT",       "market": "US", "name": "沃尔玛",       "cluster": "US_CONS"},
    {"ticker": "AMZN",      "market": "US", "name": "亚马逊",       "cluster": "US_CONS"},
    {"ticker": "ISRG",      "market": "US", "name": "直觉外科",     "cluster": "US_MED"},
    {"ticker": "TMO",       "market": "US", "name": "赛默飞世尔",   "cluster": "US_MED"},
    {"ticker": "UNH",       "market": "US", "name": "联合健康",     "cluster": "US_MED"},
    {"ticker": "CAT",       "market": "US", "name": "卡特彼勒",     "cluster": "US_IND"},
    # 🇭🇰 港股宽护城河与高股息现金牛 (11只跨簇龙头)
    {"ticker": "0700.HK",   "market": "HK", "name": "腾讯控股",     "cluster": "HK_NET"},
    {"ticker": "3690.HK",   "market": "HK", "name": "美团-W",       "cluster": "HK_NET"},
    {"ticker": "9988.HK",   "market": "HK", "name": "阿里巴巴-W",   "cluster": "HK_NET"},
    {"ticker": "9999.HK",   "market": "HK", "name": "网易-S",       "cluster": "HK_NET"},
    {"ticker": "0388.HK",   "market": "HK", "name": "香港交易所",   "cluster": "HK_FIN"},
    {"ticker": "0005.HK",   "market": "HK", "name": "汇丰控股",     "cluster": "HK_FIN"},
    {"ticker": "0941.HK",   "market": "HK", "name": "中国移动(港)", "cluster": "HK_DIV"},
    {"ticker": "0883.HK",   "market": "HK", "name": "中国海洋石油", "cluster": "HK_DIV"},
    {"ticker": "1088.HK",   "market": "HK", "name": "中国神华(港)", "cluster": "HK_DIV"},
    {"ticker": "0002.HK",   "market": "HK", "name": "中电控股",     "cluster": "HK_UTIL"},
    {"ticker": "1211.HK",   "market": "HK", "name": "比亚迪股份",   "cluster": "HK_MFG"},
    # 🇨🇳 A股宽护城河垄断与红利现金牛 (11只跨簇龙头)
    {"ticker": "600519.SS", "market": "CN", "name": "贵州茅台",     "cluster": "CN_CONS"},
    {"ticker": "000858.SZ", "market": "CN", "name": "五粮液",       "cluster": "CN_CONS"},
    {"ticker": "000333.SZ", "market": "CN", "name": "美的集团",     "cluster": "CN_CONS"},
    {"ticker": "600900.SS", "market": "CN", "name": "长江电力",     "cluster": "CN_DIV"},
    {"ticker": "601088.SS", "market": "CN", "name": "中国神华",     "cluster": "CN_DIV"},
    {"ticker": "601225.SS", "market": "CN", "name": "陕西煤业",     "cluster": "CN_DIV"},
    {"ticker": "600036.SS", "market": "CN", "name": "招商银行",     "cluster": "CN_FIN"},
    {"ticker": "601899.SS", "market": "CN", "name": "紫金矿业",     "cluster": "CN_RES"},
    {"ticker": "300750.SZ", "market": "CN", "name": "宁德时代",     "cluster": "CN_TECH"},
    {"ticker": "300760.SZ", "market": "CN", "name": "迈瑞医疗",     "cluster": "CN_MED"},
    {"ticker": "600276.SS", "market": "CN", "name": "恒瑞医药",     "cluster": "CN_MED"},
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
        is_pre = is_weekday and (9 * 60 + 15 <= hm < 9 * 60 + 30)
        in_morning = is_weekday and (9 * 60 + 30 <= hm <= 11 * 60 + 32)
        in_afternoon = is_weekday and (13 * 60 <= hm <= 15 * 60 + 5)
        in_tail = is_weekday and (14 * 60 + 35 <= hm <= 15 * 60 + 5)
        in_moc_catchup = is_weekday and (15 * 60 + 6 <= hm <= 15 * 60 + 30)
        in_report_window = is_weekday and (15 * 60 <= hm <= 20 * 60 + 30)
        is_open = in_morning or in_afternoon
        if in_tail:
            phase = "🟢A股尾盘决断窗(14:35-15:05)"
        elif is_open:
            phase = "🟢A股盘中连续竞价"
        elif is_pre:
            phase = "🟡A股开盘集合竞价观察(09:15-09:30)"
        elif in_moc_catchup:
            phase = "🔵A股盘后收盘价补结算窗(15:06-19:30)"
        else:
            phase = "⚪A股休市中"
        return {
            "market": "CN",
            "expected_trading_date": bj.strftime("%Y-%m-%d"),
            "local_time": bj.strftime("%Y-%m-%d %H:%M:%S CST"),
            "is_open": is_open,
            "is_pre_market": is_pre,
            "is_post_market": False,
            "is_extended_hours": False,
            "is_tail_window": in_tail,
            "is_moc_catchup_window": in_moc_catchup,
            "is_close_report_window": in_report_window,
            "phase": phase,
            "normal_hours_cst": "周一至周五 09:30-11:30, 13:00-15:00 (个股开仓严锁 14:35-15:05 尾盘窗)",
        }

    if mkt == "HK":
        wd = bj.weekday()
        hm = bj.hour * 60 + bj.minute
        is_weekday = wd < 5
        is_pre = is_weekday and (9 * 60 <= hm < 9 * 60 + 30)
        in_morning = is_weekday and (9 * 60 + 30 <= hm <= 12 * 60 + 3)
        in_afternoon = is_weekday and (13 * 60 <= hm <= 16 * 60 + 10)
        in_tail = is_weekday and (15 * 60 + 35 <= hm <= 16 * 60 + 10)
        in_moc_catchup = is_weekday and (16 * 60 + 11 <= hm <= 16 * 60 + 35)
        in_report_window = is_weekday and (16 * 60 + 8 <= hm <= 21 * 60)
        is_open = in_morning or in_afternoon
        if in_tail:
            phase = "🟢港股尾盘/CAS收市竞价窗(15:35-16:10)"
        elif is_open:
            phase = "🟢港股盘中连续交易"
        elif is_pre:
            phase = "🟡港股开市前竞价POS(09:00-09:30)"
        elif in_moc_catchup:
            phase = "🔵港股盘后收市价补结算窗(16:11-20:30)"
        else:
            phase = "⚪港股休市中"
        return {
            "market": "HK",
            "expected_trading_date": bj.strftime("%Y-%m-%d"),
            "local_time": bj.strftime("%Y-%m-%d %H:%M:%S HKT"),
            "is_open": is_open,
            "is_pre_market": is_pre,
            "is_post_market": False,
            "is_extended_hours": False,
            "is_tail_window": in_tail,
            "is_moc_catchup_window": in_moc_catchup,
            "is_close_report_window": in_report_window,
            "phase": phase,
            "normal_hours_cst": "周一至周五 09:30-12:00, 13:00-16:08",
        }

    # US (supports Pre-Market 04:00-09:30 ET, Regular 09:30-16:00 ET, Post-Market 16:00-20:00 ET)
    wd = et.weekday()
    hm = et.hour * 60 + et.minute
    is_weekday = wd < 5
    is_pre = is_weekday and (4 * 60 <= hm < 9 * 60 + 30)
    is_open = is_weekday and (9 * 60 + 30 <= hm <= 16 * 60 + 5)
    is_open_window = is_weekday and (9 * 60 + 30 <= hm <= 10 * 60 + 15)
    in_tail = is_weekday and (15 * 60 + 35 <= hm <= 16 * 60 + 5)
    is_post = is_weekday and (16 * 60 + 6 <= hm <= 20 * 60)
    in_moc_catchup = is_weekday and (16 * 60 + 6 <= hm <= 16 * 60 + 35)
    in_report_window = is_weekday and (16 * 60 + 5 <= hm <= 21 * 60 + 30)

    if in_tail:
        phase = f"🟢美股尾盘决算窗(15:35-16:05 {et_tz})"
    elif is_open_window:
        phase = f"🟢美股开盘跳空博弈窗(09:30-10:15 {et_tz})"
    elif is_open:
        phase = f"🟢美股常规盘交易中({et_tz})"
    elif is_pre:
        phase = f"🟣美股盘前扩展交易(04:00-09:30 {et_tz})"
    elif is_post:
        phase = f"🟣美股盘后扩展交易(16:06-20:00 {et_tz})"
    else:
        phase = f"⚪美股夜盘休市中({et_tz})"

    cst_span = "盘前16:00-21:30 / 常规21:30-04:00 / 盘后04:00-08:00" if et_tz == "EDT" else "盘前17:00-22:30 / 常规22:30-05:00 / 盘后05:00-09:00"
    return {
        "market": "US",
        "expected_trading_date": et.strftime("%Y-%m-%d"),
        "local_time": et.strftime(f"%Y-%m-%d %H:%M:%S {et_tz}") + f" (北京 {bj.strftime('%H:%M:%S')})",
        "is_open": is_open,
        "is_open_window": is_open_window,
        "is_pre_market": is_pre,
        "is_post_market": is_post,
        "is_extended_hours": is_pre or is_post,
        "is_tail_window": in_tail,
        "is_moc_catchup_window": in_moc_catchup,
        "is_close_report_window": in_report_window,
        "phase": phase,
        "normal_hours_cst": f"美东周一至周五 04:00-20:00 全时段 ({et_tz}, 对应北京 {cst_span})",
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


def _fetch_yahoo_us_ext_5m(symbol: str) -> Optional[Dict[str, float]]:
    """拉取 Yahoo 美股 5m (includePrePost=true) 扩展时段最新成交价，覆盖盘前 04:00-09:30 与盘后 16:00-20:00 ET"""
    try:
        enc = urllib.parse.quote(symbol)
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{enc}?range=2d&interval=5m&includePrePost=true"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        res = raw["chart"]["result"][0]
        meta = res.get("meta", {})
        closes = [float(x) for x in res["indicators"]["quote"][0].get("close", []) if x is not None and x > 0]
        if not closes:
            return None
        ext_last = closes[-1]
        reg_px = float(meta.get("regularMarketPrice") or ext_last)
        prev_c = float(meta.get("previousClose") or meta.get("chartPreviousClose") or reg_px)
        pre_px = meta.get("preMarketPrice")
        post_px = meta.get("postMarketPrice")
        if pre_px and float(pre_px) > 0:
            ext_last = float(pre_px)
        elif post_px and float(post_px) > 0:
            ext_last = float(post_px)
        return {"ext_last": ext_last, "regular_price": reg_px, "prev_close": prev_c}
    except Exception:
        return None


def fetch_realtime_quotes(tickers: List[str], check_us_ext: bool = True) -> Dict[str, Dict]:
    """
    零成本免 Key 获取三地五档买卖盘口 (Bid1 / Ask1 / Last / PrevClose / Open / Spread%)：
    1) 主通道：腾讯财经 qt.gtimg.cn 秒级五档盘口 (支持 sh/sz/hk/us)
    2) 美股盘前/盘后增强：当美股处于 Pre-Market / Post-Market 时，叠加 Yahoo includePrePost=true 5m 最新扩展价校准
    3) 海外容灾回退：未命中标的自动回退至 Yahoo 最新日线报价并模拟标准最小半点差
    """
    uniq = [t for t in dict.fromkeys(tickers) if t and not t.startswith("^") and not t.endswith("=X")]
    out: Dict[str, Dict] = {}
    if not uniq:
        return out

    q_codes = []
    rev_map = {}
    for tk in uniq:
        if tk.endswith(".SS"):
            c = f"sh{tk[:-3]}"
        elif tk.endswith(".SZ"):
            c = f"sz{tk[:-3]}"
        elif tk.endswith(".HK"):
            c = f"hk{tk[:-3].zfill(5)}"
        else:
            c = f"us{tk.replace('-', '.')}"
        q_codes.append(c)
        rev_map[c] = tk

    # 分批请求腾讯接口 (每批 35 只防 URL 过长)
    for idx in range(0, len(q_codes), 35):
        batch = q_codes[idx : idx + 35]
        try:
            url = "http://qt.gtimg.cn/q=" + ",".join(batch)
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=7) as resp:
                raw = resp.read().decode("gbk", errors="ignore")
            for line in raw.splitlines():
                if "=" not in line or "~" not in line:
                    continue
                lhs, rhs = line.split("=", 1)
                key = lhs.replace("v_", "").strip()
                tk = rev_map.get(key)
                parts = rhs.strip('"; ').split("~")
                if not tk or len(parts) <= 20:
                    continue
                last_px = float(parts[3] or 0)
                if last_px <= 0:
                    continue
                prev_c = float(parts[4] or last_px)
                open_px = float(parts[5] or last_px)
                bid1 = float(parts[9] or 0)
                bid1_vol = float(parts[10] or 0)
                ask1 = float(parts[19] or 0)
                ask1_vol = float(parts[20] or 0)

                if bid1 <= 0:
                    bid1 = last_px
                if ask1 <= 0 or ask1 < bid1:
                    ask1 = max(last_px, bid1)

                spread_pct = round(((ask1 - bid1) / max(last_px, 1e-6)) * 100.0, 4)
                out[tk] = {
                    "ticker": tk,
                    "last": round(last_px, 4),
                    "prev_close": round(prev_c, 4),
                    "open": round(open_px, 4),
                    "bid1": round(bid1, 4),
                    "bid1_vol": bid1_vol,
                    "ask1": round(ask1, 4),
                    "ask1_vol": ask1_vol,
                    "spread_pct": spread_pct,
                    "source": "tencent_5level",
                }
        except Exception:
            pass

    # 美股盘前 / 盘后扩展时段叠加 Yahoo includePrePost=true 校准
    us_win = get_market_window_info("US")
    us_tks = [t for t in uniq if not t.endswith((".SS", ".SZ", ".HK"))]
    if check_us_ext and us_tks and us_win.get("is_extended_hours"):
        with ThreadPoolExecutor(max_workers=min(8, len(us_tks))) as pool:
            fmap = {pool.submit(_fetch_yahoo_us_ext_5m, t): t for t in us_tks}
            for fut in as_completed(fmap):
                tk = fmap[fut]
                ext = fut.result()
                if not ext:
                    continue
                ext_px = ext["ext_last"]
                cur_q = out.get(tk)
                if not cur_q:
                    b1 = round(ext_px * 0.9994, 4)
                    a1 = round(ext_px * 1.0006, 4)
                    out[tk] = {
                        "ticker": tk,
                        "last": round(ext_px, 4),
                        "prev_close": round(ext["prev_close"], 4),
                        "open": round(ext_px, 4),
                        "bid1": b1,
                        "bid1_vol": 100.0,
                        "ask1": a1,
                        "ask1_vol": 100.0,
                        "spread_pct": round(((a1 - b1) / max(ext_px, 1e-6)) * 100.0, 4),
                        "source": "yahoo_ext_5m",
                    }
                else:
                    # 若腾讯 last 仍停留在常规收盘价而 Yahoo 5m 已有新盘前/盘后成交价，用扩展价更新并保留真实点差约束
                    if abs(ext_px - cur_q["last"]) / max(cur_q["last"], 1e-6) > 0.0012:
                        if not (cur_q["bid1"] <= ext_px <= cur_q["ask1"]):
                            cur_q["bid1"] = round(ext_px * 0.9993, 4)
                            cur_q["ask1"] = round(ext_px * 1.0007, 4)
                            cur_q["spread_pct"] = round(((cur_q["ask1"] - cur_q["bid1"]) / max(ext_px, 1e-6)) * 100.0, 4)
                        cur_q["last"] = round(ext_px, 4)
                        if us_win.get("is_pre_market"):
                            # 盘前阶段基准昨收应为上一常规交易日收盘价 regular_price
                            cur_q["prev_close"] = round(ext["regular_price"], 4)
                        cur_q["source"] = "tencent+yahoo_ext_5m"

    # 未命中标的用 Yahoo 日线兜底
    missing = [t for t in uniq if t not in out]
    if missing:
        with ThreadPoolExecutor(max_workers=min(8, len(missing))) as pool:
            fmap = {pool.submit(fetch_ohlcv, t, "5d"): t for t in missing}
            for fut in as_completed(fmap):
                tk = fmap[fut]
                try:
                    d = fut.result()
                    lp = d["close"][-1]
                    pc = d["close"][-2] if len(d["close"]) >= 2 else lp
                    op = d["open"][-1] if d["open"] else lp
                    b1 = round(lp * 0.9997, 4)
                    a1 = round(lp * 1.0003, 4)
                    out[tk] = {
                        "ticker": tk,
                        "last": round(lp, 4),
                        "prev_close": round(pc, 4),
                        "open": round(op, 4),
                        "bid1": b1,
                        "bid1_vol": 0.0,
                        "ask1": a1,
                        "ask1_vol": 0.0,
                        "spread_pct": round(((a1 - b1) / max(lp, 1e-6)) * 100.0, 4),
                        "source": "yahoo_fallback",
                    }
                except Exception:
                    pass

    return out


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


def _daily_returns(vals: List[float], window: int) -> List[float]:
    sub = vals[-min(len(vals), window + 1) :]
    if len(sub) < 3:
        return []
    return [(sub[i] / max(sub[i - 1], 1e-8)) - 1.0 for i in range(1, len(sub))]


def calc_vol_metrics(adjs: List[float]) -> Tuple[float, float]:
    """返回 (60日年化波动率%, 120日年化下行半方差波动率%)"""
    r60 = _daily_returns(adjs, 60)
    vol60 = (statistics.stdev(r60) * math.sqrt(252) * 100.0) if len(r60) >= 5 else 22.0
    r120 = _daily_returns(adjs, 120)
    neg_sq = [min(0.0, r) ** 2 for r in r120]
    down120 = (math.sqrt(sum(neg_sq) / max(1, len(neg_sq))) * math.sqrt(252) * 100.0) if len(r120) >= 5 else 15.0
    return round(vol60, 2), round(down120, 2)


def calc_pair_corr60(d1: Dict, d2: Dict) -> float:
    """对齐日期计算两只资产最近 60 个共同交易日的日收益率皮尔逊相关系数"""
    map1 = dict(zip(d1["dates"][-85:], d1["adj"][-85:]))
    common_p1, common_p2 = [], []
    for dt, v2 in zip(d2["dates"][-85:], d2["adj"][-85:]):
        v1 = map1.get(dt)
        if v1 is not None and v1 > 0 and v2 > 0:
            common_p1.append(v1)
            common_p2.append(v2)
    if len(common_p1) < 18:
        return 0.0
    common_p1 = common_p1[-61:]
    common_p2 = common_p2[-61:]
    r1 = [(common_p1[i] / common_p1[i - 1]) - 1.0 for i in range(1, len(common_p1))]
    r2 = [(common_p2[i] / common_p2[i - 1]) - 1.0 for i in range(1, len(common_p2))]
    m1, m2 = sum(r1) / len(r1), sum(r2) / len(r2)
    num = sum((a - m1) * (b - m2) for a, b in zip(r1, r2))
    den1 = math.sqrt(sum((a - m1) ** 2 for a in r1))
    den2 = math.sqrt(sum((b - m2) ** 2 for b in r2))
    if den1 <= 1e-12 or den2 <= 1e-12:
        return 0.0
    return round(num / (den1 * den2), 3)


def analyze_asset(item: Dict, d: Dict, live_q: Optional[Dict] = None) -> Dict:
    c, h, l, op_arr = list(d["close"]), list(d["high"]), list(d["low"]), list(d["open"])
    ad = list(d["adj"])
    mkt = item["market"]
    win = get_market_window_info(mkt)

    # 若有实时五档/盘前盘后最新价且市场正在交易或盘前盘后，融入当日最新价用于信号评估
    last = c[-1]
    prev = c[-2] if len(c) >= 2 else last
    open_today = op_arr[-1] if op_arr else last

    if live_q and live_q.get("last", 0) > 0:
        q_last = float(live_q["last"])
        if win["is_open"] or win.get("is_extended_hours"):
            if win.get("is_pre_market") and mkt == "US":
                # 盘前阶段：c[-1] 是昨收，q_last 是今日盘前最新价
                prev = c[-1]
                last = q_last
                open_today = q_last
                c_eval = c + [q_last]
            else:
                prev = float(live_q.get("prev_close") or prev)
                open_today = float(live_q.get("open") or open_today)
                last = q_last
                c_eval = c[:-1] + [q_last]
        else:
            c_eval = c
    else:
        c_eval = c

    chg = ((last / max(prev, 1e-8)) - 1.0) * 100.0
    ma5 = sma_fb(c_eval, 5)
    ma50 = sma_fb(c_eval, 50)
    ma200 = sma(c_eval, 200) or ma50
    ma200_20d_ago = (sma(c_eval[:-20], 200) if len(c_eval) >= 220 else ma200) or ma200
    ma200_rising = ma200 > ma200_20d_ago
    above200 = last > ma200
    dist200 = ((last / max(ma200, 1e-8)) - 1.0) * 100.0
    rsi2 = wilder_rsi(c_eval, 2)
    atr = calc_atr14(h, l, c)
    atr_pct = (atr / max(last, 1e-8)) * 100.0

    r3, r6, r12 = ret_pct(ad, 63), ret_pct(ad, 126), ret_pct(ad, 252)
    comp_mom = (r3 + r6 + r12) / 3.0

    # v3.5 四因子夏普风险调整动量评分
    vol60_ann, down120_ann = calc_vol_metrics(ad)
    high252 = max(h[-min(252, len(h)) :])
    near_52w_pct = (last / max(high252, 1e-8)) * 100.0
    raw_w_mom = 0.40 * r3 + 0.35 * r6 + 0.25 * r12
    sharpe_score = round(
        0.50 * (raw_w_mom / max(vol60_ann, 8.0))
        + 0.25 * (15.0 / max(down120_ann, 6.0))
        + 0.25 * ((near_52w_pct - 70.0) / 15.0),
        4,
    )

    # 断头台过滤器 & 盘前/开盘错杀缺口指标
    single_day_drop_atr = round((prev - last) / max(atr, 1e-8), 2)
    guillotine_blocked = (single_day_drop_atr > 3.2) or (comp_mom < -8.0)
    gap_atr_ratio = round((last - prev) / max(atr, 1e-8), 2)
    spread_pct = live_q["spread_pct"] if live_q else 0.06
    gap_fade_eligible = (
        mkt == "US"
        and item.get("role") is None
        and (prev > ma200)
        and (sharpe_score > 0.15)
        and (-2.80 <= gap_atr_ratio <= -1.15)
        and (spread_pct <= 0.25)
    )

    high22 = max(h[-min(22, len(h)) :])
    chandelier = round(high22 - 3.0 * atr, 2)
    stretch_entry = round(last - 0.5 * atr, 2)
    wide_stop = round(min(ma200 * 0.985, last - 2.5 * atr), 2)

    role = item.get("role")
    rsi_buy_thresh = ACCOUNT_SPECS[mkt]["rsi_dip_threshold"]
    if role == "CASH":
        sig = "🏦本币无风险水库"
    elif role == "HEDGE":
        if above200 and last >= ma50 and comp_mom > 0.5:
            sig = "🛡️跨资产对冲主升趋势(合格)"
        else:
            sig = "⚪跨资产对冲休眠(趋势未启)"
    elif gap_fade_eligible and (win.get("is_pre_market") or win.get("is_open_window")):
        sig = "🟣美股盘前/开盘错杀缺口买点(GAP_FADE)"
    elif above200:
        if last < ma5 and rsi2 <= rsi_buy_thresh:
            if guillotine_blocked:
                sig = "⛔急跌触发断头台保护(>3.2xATR禁接飞刀)"
            else:
                sig = "🟢多头急跌接针买点"
        elif rsi2 >= 90:
            sig = "🔥多头短线超买(只持不追)"
        elif last >= ma50 and sharpe_score > 0.05:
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
    prec = 3 if role in ("BROAD", "CASH", "HEDGE") else 2

    return {
        "ticker": item["ticker"],
        "market": mkt,
        "market_label": ACCOUNT_SPECS[mkt]["label"],
        "name": item["name"],
        "role": role or "STOCK",
        "cluster": item.get("cluster", role or ""),
        "currency": ACCOUNT_SPECS[mkt]["currency"],
        "lot_size": lot,
        "min_lot_cost_local": min_lot_cost,
        "exceeds_10pct_single_cap": (role not in ("BROAD", "CASH", "HEDGE")) and (min_lot_cost > ACCOUNT_SPECS[mkt]["initial_capital"] * 0.105),
        "as_of": d["dates"][-1],
        "close": round(last, prec),
        "prev_close": round(prev, prec),
        "open_today": round(open_today, prec),
        "day_chg_pct": round(chg, 2),
        "bid1": round(live_q["bid1"], prec) if live_q else round(last, prec),
        "ask1": round(live_q["ask1"], prec) if live_q else round(last, prec),
        "spread_pct": round(spread_pct, 4),
        "quote_source": live_q["source"] if live_q else "yahoo_daily",
        "ma5": round(ma5, prec),
        "ma50": round(ma50, 2),
        "ma200": round(ma200, 2),
        "ma200_rising_20d": ma200_rising,
        "above_ma200": above200,
        "dist_ma200_pct": round(dist200, 1),
        "rsi2": round(rsi2, 1),
        "atr14": round(atr, 3 if role in ("CASH", "HEDGE") else 2),
        "atr_pct": round(atr_pct, 3),
        "vol60_ann_pct": vol60_ann,
        "downside_vol120_ann_pct": down120_ann,
        "near_52w_high_pct": round(near_52w_pct, 1),
        "comp_mom_3_6_12_pct": round(comp_mom, 2),
        "ret_12m_pct": round(r12, 2),
        "sharpe_score": sharpe_score,
        "single_day_drop_atr": single_day_drop_atr,
        "guillotine_blocked": guillotine_blocked,
        "gap_atr_ratio": gap_atr_ratio,
        "gap_fade_eligible": gap_fade_eligible,
        "limit_stretch_entry": stretch_entry,
        "ma5_take_profit": round(ma5, 2),
        "chandelier_exit": chandelier,
        "cat_food_stop": wide_stop,
        "peer_corr60": {},
        "signal": sig,
    }


def default_ledger(version_tag: str = ENGINE_VERSION) -> Dict:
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
                    "note": f"{spec['label']}建账：初始本金 {spec['symbol']}{cap:,.2f} {spec['currency']} 就绪",
                }
            ],
        }
    return {
        "version": version_tag,
        "fund_name": "🐱 猫粮守护一号 · 美港A三大独立百万本币账户量化模拟实盘基金 (v3.5 全时段五层风控版)",
        "architecture_note": "美股($1,000,000 USD 含盘前盘后)、A股(¥1,000,000 CNY 严守T+1)、港股(HK$1,000,000 HKD) 三账户独立本币核算，五档对手价(Bid1/Ask1)真实撮合",
        "created_at": now_str,
        "accounts": accounts,
        "cloud_exec_log": {},
    }


def load_ledger(ledger_path: str = LEDGER_PATH) -> Dict:
    if not os.path.exists(ledger_path):
        lg = default_ledger()
        save_ledger(lg, ledger_path)
        return lg
    with open(ledger_path, "r", encoding="utf-8") as f:
        lg = json.load(f)
    if "accounts" not in lg:
        bak = ledger_path + ".v1.bak"
        shutil.copyfile(ledger_path, bak)
        lg = default_ledger()
        save_ledger(lg, ledger_path)
        return lg
    # 无损平滑升级账本元数据至 v3.5，100% 保留原有现金、持仓、历史成交与净值快照
    if lg.get("version") != ENGINE_VERSION and ledger_path == LEDGER_PATH:
        lg["version"] = ENGINE_VERSION
        lg["fund_name"] = "🐱 猫粮守护一号 · 美港A三大独立百万本币账户量化模拟实盘基金 (v3.5 全时段五层风控版)"
        lg["architecture_note"] = (
            "美股($1,000,000 USD 含盘前盘后)、A股(¥1,000,000 CNY 严守T+1)、港股(HK$1,000,000 HKD) "
            "三账户独立本币核算，五档对手价(Bid1/Ask1)撮合 + 跨资产对冲 + 保本棘轮"
        )
        save_ledger(lg, ledger_path)
    return lg


def save_ledger(lg: Dict, ledger_path: str = LEDGER_PATH) -> None:
    with open(ledger_path, "w", encoding="utf-8") as f:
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
    if role in ("BROAD", "GOLD", "HEDGE"):
        return spec["etf_buy_fee"] if is_buy else spec["etf_sell_fee"]
    return spec["stock_buy_fee"] if is_buy else spec["stock_sell_fee"]


def calc_account_vol_scale(acct: Dict, target_ann_vol: float = 0.135) -> Tuple[float, float]:
    """
    计算账户最近 20 个不同日期净值快照的已实现年化波动率；
    若高于 13.5% 目标波动率，按 target / realized 自动缩放新开风险仓位 (下限 0.50)。
    """
    by_day: Dict[str, float] = {}
    for snap in acct.get("nav_snapshots", []):
        dt = str(snap.get("time", ""))[:10]
        eq = float(snap.get("total_equity", 0) or 0)
        if dt and eq > 0:
            by_day[dt] = eq
    days_sorted = [by_day[k] for k in sorted(by_day.keys())][-21:]
    if len(days_sorted) < 8:
        return 1.0, 0.0
    rets = [(days_sorted[i] / max(days_sorted[i - 1], 1e-6)) - 1.0 for i in range(1, len(days_sorted))]
    ann_vol = statistics.stdev(rets) * math.sqrt(252) if len(rets) >= 3 else 0.0
    if ann_vol > target_ann_vol:
        scale = round(max(0.50, target_ann_vol / ann_vol), 3)
    else:
        scale = 1.0
    return scale, round(ann_vol * 100.0, 2)


def calc_v35_target_weight_pct(
    mkt: str,
    cand_row: Dict,
    market_stocks: List[Dict],
    held_stock_tickers: List[str],
    vol_scale: float = 1.0,
    base_mode: str = "CORE",
) -> Tuple[float, str]:
    """
    v3.5 分市场定制 1/ATR 风险平价 + 60日相关系数去重仓位计算器：
    返回 (建议仓位百分比 0~9.8, 诊断原因)；若触发高相关跳过则返回 (0.0, 原因)。
    """
    tk = cand_row["ticker"]
    peer_corrs = cand_row.get("peer_corr60", {})
    active_corrs = [float(peer_corrs.get(ht, 0.0)) for ht in held_stock_tickers if ht != tk and ht in peer_corrs]
    max_corr = max(active_corrs) if active_corrs else 0.0
    avg_corr = (sum(active_corrs) / len(active_corrs)) if active_corrs else 0.0

    atr_pct_dec = max(cand_row.get("atr_pct", 2.0) / 100.0, 0.006)
    corr_mult = 1.0

    if mkt == "CN":
        if len(held_stock_tickers) >= 2 and max_corr > 0.82:
            return 0.0, f"A股60日相关系数 {max_corr:.2f}>0.82 高相关去重跳过"
        if len(held_stock_tickers) >= 2 and avg_corr > 0.60:
            corr_mult = 0.72
        # A股绝对低波优先风险平价: 目标单笔止损风险 ~0.48%
        raw_w = min(0.096, max(0.045, 0.0048 / max(2.5 * atr_pct_dec, 0.025)))
    else:
        if len(held_stock_tickers) >= 3 and max_corr > 0.85:
            return 0.0, f"{mkt}60日相关系数 {max_corr:.2f}>0.85 高相关去重跳过"
        if len(held_stock_tickers) >= 2 and avg_corr > 0.68:
            corr_mult = 0.85
        # 美/港截面中位数归一化风险平价，既防妖股过重又不误伤优质成长龙头
        peer_atrs = sorted(max(x.get("atr_pct", 2.0) / 100.0, 0.008) for x in market_stocks)
        med_atr = peer_atrs[len(peer_atrs) // 2] if peer_atrs else 0.02
        raw_w = min(0.096, max(0.050, 0.080 * math.sqrt(med_atr / atr_pct_dec)))

    if base_mode == "SHORT_DIP":
        raw_w *= 0.88
    elif base_mode == "GAP_FADE":
        raw_w = min(raw_w, 0.055)

    final_pct = round(min(9.6, raw_w * corr_mult * vol_scale * 100.0), 2)
    note = f"1/ATR风险平价={final_pct:.1f}%(ATR%={cand_row.get('atr_pct', 0):.2f}%, maxCorr={max_corr:.2f}, volScale={vol_scale:.2f})"
    return final_pct, note


def cmd_scan(include_live_quotes: bool = True) -> Dict:
    all_items = BENCHMARKS + CORE_UNIVERSE
    syms = list(dict.fromkeys(FX_TICKERS + [x["ticker"] for x in all_items]))
    store: Dict[str, Dict] = {}
    errs: Dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=12) as pool:
        fmap = {pool.submit(fetch_ohlcv, s, "2y"): s for s in syms}
        for fut in as_completed(fmap):
            s = fmap[fut]
            try:
                store[s] = fut.result()
            except Exception as e:
                errs[s] = str(e)

    live_quotes = (
        fetch_realtime_quotes([x["ticker"] for x in all_items if x["role"] != "VOL"] if False else [x["ticker"] for x in all_items if x.get("role") != "VOL"])
        if include_live_quotes
        else {}
    )

    fx = get_fx_rates(store)
    bench_rows = [
        analyze_asset(x, store[x["ticker"]], live_quotes.get(x["ticker"]))
        for x in BENCHMARKS
        if x["ticker"] in store and x["role"] != "VOL"
    ]
    stock_rows = [
        analyze_asset(x, store[x["ticker"]], live_quotes.get(x["ticker"]))
        for x in CORE_UNIVERSE
        if x["ticker"] in store
    ]

    # 计算同市场核心股票之间的 60 日收益率相关系数矩阵 (仅记录 >= 0.45 的显著正相关对以保持紧凑可读)
    for m in ("US", "CN", "HK"):
        m_stocks = [s for s in stock_rows if s["market"] == m]
        for i in range(len(m_stocks)):
            for j in range(i + 1, len(m_stocks)):
                t1, t2 = m_stocks[i]["ticker"], m_stocks[j]["ticker"]
                c_val = calc_pair_corr60(store[t1], store[t2])
                if c_val >= 0.45:
                    m_stocks[i]["peer_corr60"][t2] = c_val
                    m_stocks[j]["peer_corr60"][t1] = c_val

    vix_closes = store["^VIX"]["close"] if "^VIX" in store else [20.0, 20.0]
    vix = vix_closes[-1]
    vix_prev = vix_closes[-2] if len(vix_closes) >= 2 else vix
    vix_chg_pct = round(((vix / max(vix_prev, 1e-6)) - 1.0) * 100.0, 2)
    vix3m = store["^VIX3M"]["close"][-1] if "^VIX3M" in store else 20.0
    vix_ratio = round(vix / max(vix3m, 1e-6), 3)

    # 跨时区隔夜美股风暴护盾 (E3): SPY 暴跌 <= -2.0% 或 (VIX > 23 且单日飙升 >= +16%) 时冻结当日亚太新开多单
    spy_row = next((b for b in bench_rows if b["ticker"] == "SPY"), None)
    spy_chg = spy_row["day_chg_pct"] if spy_row else 0.0
    us_overnight_shock = (spy_chg <= -2.0) or (vix > 23.0 and vix_chg_pct >= 16.0)

    lg = load_ledger()
    windows = {m: get_market_window_info(m) for m in ("US", "CN", "HK")}
    primary_map = {"US": "SPY", "CN": "510300.SS", "HK": "2800.HK"}

    by_market = {}
    for m in ("US", "CN", "HK"):
        m_broad = sorted(
            [b for b in bench_rows if b["market"] == m and b["role"] == "BROAD"],
            key=lambda z: z["comp_mom_3_6_12_pct"],
            reverse=True,
        )
        m_hedges = sorted(
            [b for b in bench_rows if b["market"] == m and b["role"] == "HEDGE"],
            key=lambda z: z["comp_mom_3_6_12_pct"],
            reverse=True,
        )
        m_cash = [b for b in bench_rows if b["market"] == m and b["role"] == "CASH"]
        m_stocks = [s for s in stock_rows if s["market"] == m]

        # Layer 1: 计算 0-100 连续市场状态评分 (Regime Score)
        p_bench = next((b for b in m_broad if b["ticker"] == primary_map[m]), m_broad[0] if m_broad else None)
        trend_pts = 0.0
        if p_bench:
            if p_bench["above_ma200"]:
                trend_pts += 25.0
            elif p_bench["dist_ma200_pct"] >= -3.0 and p_bench["close"] >= p_bench["ma50"]:
                trend_pts += 15.0
            if p_bench["close"] >= p_bench["ma50"]:
                trend_pts += 10.0
            if p_bench.get("ma200_rising_20d"):
                trend_pts += 5.0

        n_st = max(1, len(m_stocks))
        pct_ma50 = sum(1 for s in m_stocks if s["close"] >= s["ma50"]) / n_st
        pct_ma200 = sum(1 for s in m_stocks if s["above_ma200"]) / n_st
        breadth_pts = round(20.0 * pct_ma50 + 15.0 * pct_ma200, 1)

        if m == "US":
            v_lvl = 15.0 if vix < 18.0 else (9.0 if vix < 22.0 else (3.0 if vix < 26.0 else 0.0))
            v_trm = 10.0 if vix_ratio < 0.95 else (5.0 if vix_ratio < 1.00 else 0.0)
            vol_pts = v_lvl + v_trm
        else:
            b_atr_pct = p_bench["atr_pct"] if p_bench else 1.8
            vol_pts = 22.0 if b_atr_pct < 1.3 else (14.0 if b_atr_pct < 2.0 else (6.0 if b_atr_pct < 2.8 else 2.0))

        regime_score = round(min(100.0, max(0.0, trend_pts + breadth_pts + vol_pts)), 1)
        vol_scale, realized_ann_vol = calc_account_vol_scale(lg["accounts"][m])
        target_core_cap_pct = round((18.0 + 58.0 * (regime_score / 100.0)) * vol_scale, 1)

        m_dips = sorted(
            [
                s
                for s in m_stocks
                if "接针买点" in s["signal"] and (not s["guillotine_blocked"]) and (not s["exceeds_10pct_single_cap"])
            ],
            key=lambda z: z["sharpe_score"],
            reverse=True,
        )
        m_gap_fades = sorted(
            [s for s in m_stocks if s.get("gap_fade_eligible") and (not s["exceeds_10pct_single_cap"])],
            key=lambda z: z["sharpe_score"],
            reverse=True,
        )
        m_leaders = sorted(
            [
                s
                for s in m_stocks
                if s["above_ma200"] and s["sharpe_score"] > 0.05 and (not s["exceeds_10pct_single_cap"])
            ],
            key=lambda z: z["sharpe_score"],
            reverse=True,
        )
        m_active_hedges = [
            h for h in m_hedges if h["above_ma200"] and h["close"] >= h["ma50"] and h["comp_mom_3_6_12_pct"] > 0.5
        ]
        m_ice = [s for s in m_stocks if (not s["above_ma200"]) and s["rsi2"] <= 5.0]

        by_market[m] = {
            "window": windows[m],
            "regime": {
                "score_0_100": regime_score,
                "trend_pts": trend_pts,
                "breadth_pts": breadth_pts,
                "vol_pts": vol_pts,
                "breadth_above_ma50_pct": round(pct_ma50 * 100.0, 1),
                "breadth_above_ma200_pct": round(pct_ma200 * 100.0, 1),
                "account_vol_scale": vol_scale,
                "account_realized_vol_pct": realized_ann_vol,
                "target_core_cap_pct": target_core_cap_pct,
                "overnight_storm_shield_active": (m in ("CN", "HK")) and us_overnight_shock,
            },
            "broad_benchmarks": m_broad,
            "hedge_etfs": m_hedges,
            "active_hedge_signals": m_active_hedges,
            "reservoir_etfs": m_cash,
            "dip_buy_signals": m_dips,
            "gap_fade_signals": m_gap_fades,
            "above_ma200_eligible_leaders": m_leaders,
            "below_ma200_extreme_ice": m_ice,
        }

    return {
        "engine_version": ENGINE_VERSION,
        "scan_time": get_beijing_now().strftime("%Y-%m-%d %H:%M:%S CST"),
        "market_windows": windows,
        "fx_rates": fx,
        "us_vix": {
            "vix": round(vix, 2),
            "vix_day_chg_pct": vix_chg_pct,
            "vix3m": round(vix3m, 2),
            "term_ratio": vix_ratio,
            "spy_day_chg_pct": spy_chg,
            "us_overnight_shock": us_overnight_shock,
        },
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
    use_orderbook: bool = True,
    allow_extended_hours: bool = False,
    allow_moc_catchup: bool = False,
    sell_fraction: float = 1.0,
    max_ext_spread_pct: float = 0.25,
    quote_override: Optional[Dict] = None,
    ledger_path: str = LEDGER_PATH,
) -> Dict:
    lg = load_ledger(ledger_path)
    meta_map = {x["ticker"]: x for x in (BENCHMARKS + CORE_UNIVERSE)}
    default_mkt = "HK" if ticker.endswith(".HK") else ("CN" if ticker.endswith((".SS", ".SZ")) else "US")
    item = meta_map.get(ticker, {"ticker": ticker, "market": default_mkt, "name": ticker, "cluster": "OTHER"})
    mkt = item["market"]
    spec = ACCOUNT_SPECS[mkt]
    acct = lg["accounts"][mkt]
    role = item.get("role", "")
    is_cash_etf = role == "CASH"
    is_hedge_etf = role == "HEDGE"
    is_broad_or_etf = role in ("BROAD", "CASH", "GOLD", "HEDGE")
    is_cn_t0 = (mkt == "CN") and (is_cash_etf or ticker in CN_T0_ETFS)

    # 1. 校验该市场交易时间窗口 (常规盘 / 美股盘前盘后 / 收盘补结算窗)
    win = get_market_window_info(mkt)
    in_allowed_ext = allow_extended_hours and win.get("is_extended_hours", False)
    in_allowed_moc = allow_moc_catchup and win.get("is_moc_catchup_window", False)

    if not force_offhours:
        if not (win["is_open"] or in_allowed_ext or in_allowed_moc):
            raise ValueError(
                f"拒绝非交易时段下单 [{spec['label']}]：当前为 {win['local_time']} ({win['phase']})，"
                f"合规窗口为：{win['normal_hours_cst']}！"
            )
        # A股个股买入额外严格校验 14:35-15:05 尾盘确认窗口 (场内 T+0 货基/黄金/国债ETF 或盘后MOC补结算除外)
        if mkt == "CN" and action.upper() == "BUY" and (not is_cn_t0) and (not (win["is_tail_window"] or in_allowed_moc)):
            raise ValueError(
                f"触发 A 股章程尾盘铁律：当前为 {win['local_time']}，A股个股严禁早盘/盘中追高，仅限 14:35-15:05 尾盘确认开仓！"
            )

    syms = list(dict.fromkeys([ticker] + list(acct["positions"].keys())))
    store = {s: fetch_ohlcv(s, "1y") for s in syms}
    d = store[ticker]

    # 2. 五档买卖盘口对手价 (Ask1 买 / Bid1 卖) 与盘前盘后点差保护校验
    q = quote_override
    if q is None and use_orderbook and custom_price is None:
        q = fetch_realtime_quotes([ticker]).get(ticker)

    exec_mode = "CUSTOM_PRICE"
    bid1_fill = d["close"][-1]
    ask1_fill = d["close"][-1]
    spread_fill = 0.0

    if custom_price is not None:
        exec_price = float(custom_price)
        bid1_fill = exec_price
        ask1_fill = exec_price
    elif in_allowed_moc and (not win["is_open"]) and (not in_allowed_ext):
        # 盘后排队补结算统一按官方收盘价 MOC 成交
        exec_price = float(q["last"] if q and q.get("last") else d["close"][-1])
        bid1_fill = exec_price
        ask1_fill = exec_price
        exec_mode = "MOC_OFFICIAL_CLOSE"
    elif q and use_orderbook:
        bid1_fill = float(q["bid1"])
        ask1_fill = float(q["ask1"])
        spread_fill = float(q["spread_pct"])
        if in_allowed_ext and (not win["is_open"]) and spread_fill > max_ext_spread_pct:
            raise ValueError(
                f"盘前/盘后点差保护拒单：{ticker} 当前 Bid1={bid1_fill} / Ask1={ask1_fill} "
                f"(点差 {spread_fill:.3f}% > {max_ext_spread_pct:.2f}% 红线)"
            )
        if action.upper() == "BUY":
            # 常规盘若数据源偶发 >1.2% 异常挂单残留，限制最大冲击保护为 last*1.0015
            if win["is_open"] and spread_fill > 1.2:
                exec_price = round(float(q["last"]) * 1.0005, 4)
                exec_mode = "LAST_PLUS_5BPS_GUARD"
            else:
                exec_price = ask1_fill
                exec_mode = "ASK1_COUNTERPARTY"
        else:
            if win["is_open"] and spread_fill > 1.2:
                exec_price = round(float(q["last"]) * 0.9995, 4)
                exec_mode = "LAST_MINUS_5BPS_GUARD"
            else:
                exec_price = bid1_fill
                exec_mode = "BID1_COUNTERPARTY"
    else:
        exec_price = float(d["close"][-1])
        exec_mode = "DAILY_CLOSE"

    today_date = get_beijing_now().strftime("%Y-%m-%d") if mkt in ("CN", "HK") else get_us_eastern_now()[0].strftime("%Y-%m-%d")
    now_str = get_beijing_now().strftime("%Y-%m-%d %H:%M:%S")

    # 计算该独立账户当前本币总权益
    pos_val_total = sum(p_obj["shares"] * store[p_tk]["close"][-1] for p_tk, p_obj in acct["positions"].items())
    total_eq = acct["cash"] + pos_val_total
    fee_rate = _fee_rate_for(item, action)

    if action.upper() == "BUY":
        existing_sh = acct["positions"].get(ticker, {}).get("shares", 0.0)
        existing_val = existing_sh * exec_price
        if (not is_broad_or_etf) and ((existing_val + target_local_amount) > total_eq * 0.105):
            raise ValueError(
                f"触发猫粮单票<=10%红线：[{spec['label']}] 个股 {ticker} 买入后市值将超过账户总权益 10% ({spec['symbol']}{total_eq*0.10:,.2f})！"
            )
        if is_hedge_etf and ((existing_val + target_local_amount) > total_eq * 0.21):
            raise ValueError(f"触发单一跨资产对冲ETF<=20%上限：{ticker}")

        # 同簇 <= 25% 红线校验
        clust = item.get("cluster", "")
        if (not is_broad_or_etf) and clust:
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
                f"金额不足买入最小整手：{ticker} 当前对手价 {spec['symbol']}{exec_price}，目标金额 {spec['symbol']}{target_local_amount:,.2f}"
            )

        gross_amt = round(shares * exec_price, 2)
        fee_amt = round(gross_amt * fee_rate, 2)
        total_cost = round(gross_amt + fee_amt, 2)
        if total_cost > acct["cash"]:
            raise ValueError(
                f"[{spec['label']}] 可用本币现金不足：需 {spec['symbol']}{total_cost:,.2f}，当前可用 {spec['symbol']}{acct['cash']:,.2f}"
            )

        acct["cash"] = round(acct["cash"] - total_cost, 2)
        eff_cabin = "RESERVOIR" if is_cash_etf else ("HEDGE" if is_hedge_etf else cabin)
        old = acct["positions"].get(ticker)
        if old:
            new_sh = round(old["shares"] + shares, 4)
            new_cost = round(old["cost_total_local"] + total_cost, 2)
            old["shares"] = new_sh
            old["cost_total_local"] = new_cost
            old["avg_price_local"] = round(((old["avg_price_local"] * (new_sh - shares)) + exec_price * shares) / new_sh, 4)
            old["last_buy_trading_date"] = today_date
            if mkt == "CN" and not is_cn_t0:
                old["t_plus_1_locked_on"] = today_date
        else:
            atr = calc_atr14(d["high"], d["low"], d["close"])
            ma5 = sma_fb(d["close"], 5)
            ma200 = sma(d["close"], 200) or sma_fb(d["close"], 50)
            high22 = max(d["high"][-min(22, len(d["high"])) :])
            init_stop = (
                0.0
                if is_cash_etf
                else (
                    round(exec_price - 2.0 * atr, 2)
                    if eff_cabin == "GAP_FADE"
                    else round(min(ma200 * 0.985, exec_price - 2.5 * atr), 2)
                )
            )
            acct["positions"][ticker] = {
                "ticker": ticker,
                "name": item["name"],
                "market": mkt,
                "cabin": eff_cabin,
                "currency": spec["currency"],
                "shares": shares,
                "avg_price_local": round(exec_price, 4),
                "cost_total_local": total_cost,
                "last_buy_trading_date": today_date,
                "t_plus_1_locked_on": today_date if (mkt == "CN" and not is_cn_t0) else None,
                "stop_loss_local": init_stop,
                "stop_25atr_local": 0.0 if is_cash_etf else round(exec_price - 2.5 * atr, 2),
                "take_profit_ma5_local": round(ma5, 2),
                "chandelier_exit_local": round(high22 - 3.0 * atr, 2),
                "partial_tp_done": False,
                "breakeven_ratcheted": False,
                "thesis": reason,
            }

        acct["trade_history"].append({
            "time": now_str,
            "trading_date": today_date,
            "window_phase": win["phase"],
            "exec_mode": exec_mode,
            "action": "BUY",
            "ticker": ticker,
            "name": item["name"],
            "cabin": eff_cabin,
            "shares": shares,
            "price_local": round(exec_price, 4),
            "bid1_at_fill": round(bid1_fill, 4),
            "ask1_at_fill": round(ask1_fill, 4),
            "spread_pct_at_fill": round(spread_fill, 4),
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
        if mkt == "CN" and (not is_cn_t0) and pos.get("last_buy_trading_date") == today_date:
            raise ValueError(
                f"触发 A 股 T+1 交割铁律：{ticker} 于今日 ({today_date}) 买入，最早次一交易日方可卖出！"
            )

        lot = 100.0 if mkt == "CN" else (float(HK_LOT_SIZES.get(ticker, 100)) if mkt == "HK" else 0.01)
        if 0.0 < sell_fraction < 0.98 and target_local_amount <= 0:
            raw_sh = pos["shares"] * sell_fraction
            if mkt in ("CN", "HK"):
                shares = round(raw_sh / lot) * lot
                if shares <= 0 or (pos["shares"] - shares) < lot:
                    shares = pos["shares"]
                    sell_all = True
                else:
                    sell_all = False
            else:
                shares = round(raw_sh, 2)
                sell_all = shares >= pos["shares"] - 0.01
        else:
            sell_all = target_local_amount <= 0 or target_local_amount >= pos["shares"] * exec_price * 0.98
            if sell_all:
                shares = pos["shares"]
            else:
                raw_sh = min(pos["shares"], target_local_amount / exec_price)
                if mkt in ("CN", "HK"):
                    shares = math.floor(raw_sh / lot) * lot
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
        old_cabin = pos["cabin"]

        acct["cash"] = round(acct["cash"] + proceeds, 2)
        if sell_all or (pos["shares"] - shares) < 1e-4:
            del acct["positions"][ticker]
        else:
            pos["shares"] = round(pos["shares"] - shares, 4)
            pos["cost_total_local"] = round(pos["cost_total_local"] - cost_portion, 2)
            if 0.0 < sell_fraction < 0.98:
                pos["partial_tp_done"] = True
                be_stop = round(pos["avg_price_local"] * 1.0015, 2)
                if be_stop > pos.get("stop_loss_local", 0.0):
                    pos["stop_loss_local"] = be_stop
                    pos["breakeven_ratcheted"] = True

        acct["trade_history"].append({
            "time": now_str,
            "trading_date": today_date,
            "window_phase": win["phase"],
            "exec_mode": exec_mode,
            "action": "SELL",
            "ticker": ticker,
            "name": item["name"],
            "cabin": old_cabin,
            "shares": shares,
            "sold_all": sell_all,
            "price_local": round(exec_price, 4),
            "bid1_at_fill": round(bid1_fill, 4),
            "ask1_at_fill": round(ask1_fill, 4),
            "spread_pct_at_fill": round(spread_fill, 4),
            "currency": spec["currency"],
            "gross_local": gross_amt,
            "fee_local": fee_amt,
            "net_cash_change_local": proceeds,
            "realized_pnl_local": realized_pnl,
            "reason": reason,
        })
    else:
        raise ValueError("action must be BUY or SELL")

    save_ledger(lg, ledger_path)
    return cmd_status(target_mkt=mkt, record_snapshot_note=f"{action.upper()} {ticker} ({reason[:24]})", ledger_path=ledger_path)


def cmd_status(
    target_mkt: str = "ALL",
    record_snapshot_note: Optional[str] = None,
    use_live_quotes: bool = True,
    ledger_path: str = LEDGER_PATH,
) -> Dict:
    lg = load_ledger(ledger_path)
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

    live_quotes = fetch_realtime_quotes(all_pos_syms) if (use_live_quotes and all_pos_syms) else {}
    fx = get_fx_rates(store)
    acct_reports = {}
    now_str = get_beijing_now().strftime("%Y-%m-%d %H:%M:%S")
    ledger_mutated = False

    for m in mkts:
        acct = lg["accounts"][m]
        spec = ACCOUNT_SPECS[m]
        win = get_market_window_info(m)
        cabin_val = {
            "LONG_CORE": 0.0,
            "HEDGE": 0.0,
            "MID_TREND": 0.0,
            "SHORT_DIP": 0.0,
            "GAP_FADE": 0.0,
            "RESERVOIR": acct["cash"],
        }
        pos_list = []
        total_mkt_val = 0.0
        total_fees_paid = round(sum(t.get("fee_local", 0.0) for t in acct["trade_history"]), 2)

        for tk, p in acct["positions"].items():
            d = store[tk]
            q = live_quotes.get(tk)
            cur_px = float(q["last"]) if (q and q.get("last", 0) > 0) else d["close"][-1]
            mkt_val = round(p["shares"] * cur_px, 2)
            pnl_local = round(mkt_val - p["cost_total_local"], 2)
            pnl_pct = round((pnl_local / max(p["cost_total_local"], 1e-6)) * 100.0, 2)
            total_mkt_val += mkt_val

            role = meta_map.get(tk, {}).get("role", "")
            is_cash_etf = role == "CASH" or p.get("cabin") == "RESERVOIR"
            cb = "RESERVOIR" if is_cash_etf else ("HEDGE" if role == "HEDGE" else p.get("cabin", "LONG_CORE"))
            cabin_val[cb] = round(cabin_val.get(cb, 0.0) + mkt_val, 2)

            ma5_now = round(sma_fb(d["close"], 5), 3 if is_cash_etf else 2)
            atr_now = calc_atr14(d["high"], d["low"], d["close"])
            high22_now = max(d["high"][-min(22, len(d["high"])) :])
            chand_now = round(high22_now - 3.0 * atr_now, 2)

            # v3.5 保本棘轮 (E4): 浮盈达到 +2.2*ATR 时，自动将硬止损上移至 成本*1.002 锁定零亏损胜局
            if cb in ("LONG_CORE", "SHORT_DIP", "GAP_FADE") and atr_now > 0:
                if cur_px >= p["avg_price_local"] + 2.2 * atr_now:
                    be_px = round(p["avg_price_local"] * 1.002, 2)
                    if be_px > p.get("stop_loss_local", 0.0):
                        p["stop_loss_local"] = be_px
                        p["breakeven_ratcheted"] = True
                        ledger_mutated = True

            pos_list.append({
                "ticker": tk,
                "name": p["name"],
                "cabin": cb,
                "shares": p["shares"],
                "currency": spec["currency"],
                "avg_cost_local": p["avg_price_local"],
                "current_price_local": round(cur_px, 4),
                "bid1_local": round(q["bid1"], 4) if q else round(cur_px, 4),
                "ask1_local": round(q["ask1"], 4) if q else round(cur_px, 4),
                "spread_pct": round(q["spread_pct"], 4) if q else 0.0,
                "cost_total_local": p["cost_total_local"],
                "market_value_local": mkt_val,
                "unrealized_pnl_local": pnl_local,
                "unrealized_pnl_pct": pnl_pct,
                "live_ma5_tp": ma5_now,
                "live_atr14": round(atr_now, 3 if is_cash_etf else 2),
                "live_chandelier_exit": chand_now,
                "stop_loss_local": p["stop_loss_local"],
                "stop_25atr_local": p.get("stop_25atr_local", p["stop_loss_local"]),
                "partial_tp_done": bool(p.get("partial_tp_done", False)),
                "breakeven_ratcheted": bool(p.get("breakeven_ratcheted", False)),
                "last_buy_date": p["last_buy_trading_date"],
                "t_plus_1_locked_on": p.get("t_plus_1_locked_on"),
                "thesis": p["thesis"],
            })

        total_eq = round(acct["cash"] + total_mkt_val, 2)
        for pd in pos_list:
            pd["weight_pct"] = round(pd["market_value_local"] / max(total_eq, 1.0) * 100.0, 2)

        old_peak = acct.get("peak_equity", spec["initial_capital"])
        new_peak = max(old_peak, total_eq)
        if new_peak != old_peak:
            acct["peak_equity"] = new_peak
            ledger_mutated = True
        cur_dd = round(((total_eq / max(new_peak, 1.0)) - 1.0) * 100.0, 2)
        old_dd = acct.get("max_drawdown_pct", 0.0)
        if cur_dd < old_dd:
            acct["max_drawdown_pct"] = cur_dd
            ledger_mutated = True
        nav = round(total_eq / spec["initial_capital"], 4)

        if record_snapshot_note and (target_mkt.upper() in ("ALL", m)):
            acct["nav_snapshots"].append({
                "time": now_str,
                "total_equity": total_eq,
                "nav": nav,
                "cash_and_reservoir_pct": round(cabin_val["RESERVOIR"] / max(total_eq, 1.0) * 100.0, 1),
                "note": record_snapshot_note,
            })
            ledger_mutated = True

        vol_scale, realized_vol_pct = calc_account_vol_scale(acct)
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
            "max_drawdown_pct": acct.get("max_drawdown_pct", 0.0),
            "vol_target_scale": vol_scale,
            "realized_vol_20d_pct": realized_vol_pct,
            "uninvested_cash": acct["cash"],
            "total_fees_paid": total_fees_paid,
            "cabin_exposure_local": {k: round(v, 2) for k, v in cabin_val.items()},
            "cabin_exposure_pct": {k: round(v / max(total_eq, 1.0) * 100.0, 1) for k, v in cabin_val.items()},
            "positions": sorted(pos_list, key=lambda x: x["market_value_local"], reverse=True),
            "recent_trades": acct["trade_history"][-8:],
        }

    if ledger_mutated:
        save_ledger(lg, ledger_path)

    return {
        "engine_version": ENGINE_VERSION,
        "fund_name": lg["fund_name"],
        "as_of_time": now_str + " CST",
        "reference_fx_rates": fx,
        "accounts": acct_reports,
    }


def main() -> None:
    cmd = sys.argv[1].lower() if len(sys.argv) > 1 else "status"
    if cmd == "init":
        if os.path.exists(LEDGER_PATH):
            bak = os.path.join(BASE_DIR, "ledger_pre_init_backup.json")
            if not os.path.exists(bak):
                shutil.copyfile(LEDGER_PATH, bak)
        lg = default_ledger()
        save_ledger(lg)
        print(json.dumps(lg, indent=2, ensure_ascii=False))
    elif cmd == "scan":
        res = cmd_scan(include_live_quotes=True)
        with open(os.path.join(BASE_DIR, "latest_scan.json"), "w", encoding="utf-8") as sf:
            json.dump(res, sf, indent=2, ensure_ascii=False)
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif cmd == "quotes":
        raw_tks = sys.argv[2] if len(sys.argv) > 2 else "SPY,MA,600900.SS,300760.SZ,2800.HK,3053.HK"
        tks = [x.strip() for x in raw_tks.split(",") if x.strip()]
        print(json.dumps(fetch_realtime_quotes(tks), indent=2, ensure_ascii=False))
    elif cmd == "status":
        tgt = sys.argv[2] if len(sys.argv) > 2 else "ALL"
        print(json.dumps(cmd_status(tgt), indent=2, ensure_ascii=False))
    elif cmd == "trade":
        force = "--force-offhours" in sys.argv
        ext_ok = "--ext-hours" in sys.argv
        moc_ok = "--moc-catchup" in sys.argv
        flags = {"--force-offhours", "--ext-hours", "--moc-catchup"}
        args = [a for a in sys.argv[2:] if a not in flags]
        act = args[0]
        tk = args[1]
        amt = float(args[2])
        cab = args[3]
        rsn = args[4]
        px = float(args[5]) if len(args) > 5 else None
        print(
            json.dumps(
                cmd_trade(
                    act,
                    tk,
                    amt,
                    cab,
                    rsn,
                    px,
                    force_offhours=force,
                    allow_extended_hours=ext_ok,
                    allow_moc_catchup=moc_ok,
                ),
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        print("Unknown command:", cmd)
        sys.exit(1)


if __name__ == "__main__":
    main()
