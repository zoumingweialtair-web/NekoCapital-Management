#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🐱 猫粮守护一号 · 云端富途官方模拟柜台 7x24 实时拟真交易守护进程 (futu_live_daemon.py)
- 物理级安全红线：硬编码锁死 TrdEnv.SIMULATE (官方模拟盘)，启动与下单双重校验，物理隔绝真实资金账户 (TrdEnv.REAL)！
- 自动识别并接管富途三大官方百万模拟账户：
  * 🇺🇸 美股模拟户 ($1,000,000 USD) | 🇭🇰 港股模拟户 (HK$1,000,000 HKD) | 🇨🇳 A股通模拟户 (¥1,000,000 CNY)
- 混合 0 元行情 + 官方五档柜台实时撮合：
  * 行情计算：免费直连腾讯实时盘口 + Yahoo 日线历史算子 (无需购买富途付费 Lv1 行情卡！)
  * 盘中秒级盯盘：开盘时段每 15 秒轮询持仓最新盘口，一旦触及 -2.5xATR 硬止损，当场向富途模拟柜台发单秒级止损！
  * 尾盘精准决算：在 A股(14:40-14:57)、港股(15:42-15:58)、美股(15:42-15:58 ET) 尾盘自动执行《猫粮五条底线》买卖信号！
  * 微信秒级回执：富途模拟柜台成交回调 + 每日亚太/美股双收盘读取富途官方净资产账单直推个人微信！
"""

import argparse
import datetime
import json
import math
import os
import sys
import time
import urllib.request
from typing import Dict, List, Optional, Tuple

# 引入上级目录的核心量化信号引擎与微信推送器
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)

import notifier
import portfolio_engine as pe

sys.stdout.reconfigure(encoding="utf-8")

# 富途北向 A 股模拟户不支持场内货基 511880.SS，自动将水库保留为富途账户人民币可用现金购买力；美股用 SGOV，港股用 3053.HK (若模拟盘不支持则自动留港币现金)
FUTU_RESERVOIR_MAP = {"US": "SGOV", "HK": "3053.HK", "CN": None}


def yahoo_to_futu_code(yf_ticker: str) -> str:
    """将 Yahoo 代码精确转换为富途 OpenAPI 标准代码 (含港股5位补零与美股 BRK.B 转换)"""
    if yf_ticker.endswith(".HK"):
        num = yf_ticker.replace(".HK", "").strip()
        return f"HK.{num.zfill(5)}"
    if yf_ticker.endswith(".SS"):
        return f"SH.{yf_ticker.replace('.SS', '').strip()}"
    if yf_ticker.endswith(".SZ"):
        return f"SZ.{yf_ticker.replace('.SZ', '').strip()}"
    us_sym = yf_ticker.replace("-", ".").strip()
    return f"US.{us_sym}"


def futu_to_yahoo_code(futu_code: str) -> str:
    """将富途代码转回引擎标准代码"""
    if futu_code.startswith("HK."):
        raw = futu_code.split(".", 1)[1]
        num_int = int(raw)
        return f"{num_int:04d}.HK"
    if futu_code.startswith("SH."):
        return f"{futu_code.split('.', 1)[1]}.SS"
    if futu_code.startswith("SZ."):
        return f"{futu_code.split('.', 1)[1]}.SZ"
    if futu_code.startswith("US."):
        sym = futu_code.split(".", 1)[1]
        if sym == "BRK.B":
            return "BRK-B"
        return sym
    return futu_code


def round_Order_Price(mkt: str, px: float) -> float:
    """按三地交易所最小报价价差 (Tick Size) 规整委托限价，确保富途模拟柜台 100% 接受挂单"""
    if mkt == "US":
        return round(px, 2)
    if mkt == "CN":
        return round(px, 2)
    # 港股主流价位 Tick Size 规整
    if px >= 500:
        return round(round(px / 0.5) * 0.5, 2)
    if px >= 200:
        return round(round(px / 0.2) * 0.2, 2)
    if px >= 100:
        return round(round(px / 0.1) * 0.1, 2)
    if px >= 20:
        return round(round(px / 0.05) * 0.05, 2)
    if px >= 0.5:
        return round(round(px / 0.01) * 0.01, 2)
    return round(px, 3)


def fetch_tencent_realtime_prices(yf_tickers: List[str]) -> Dict[str, Dict[str, float]]:
    """
    0 元免权限直连腾讯财经实时五档盘口接口 (A股 & 港股 0 延迟 Bid1 / Ask1 / Last)
    若海外节点偶发超时，自动平滑回退至 Yahoo Finance 实时报价
    """
    q_codes = []
    rev_map = {}
    for tk in yf_tickers:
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

    out: Dict[str, Dict[str, float]] = {}
    if not q_codes:
        return out
    try:
        url = "http://qt.gtimg.cn/q=" + ",".join(q_codes)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            raw = resp.read().decode("gbk", errors="ignore")
        for line in raw.splitlines():
            if "=" not in line or "~" not in line:
                continue
            lhs, rhs = line.split("=", 1)
            key = lhs.replace("v_", "").strip()
            tk = rev_map.get(key)
            parts = rhs.strip('"; ').split("~")
            if tk and len(parts) > 20:
                last_px = float(parts[3] or 0)
                bid1 = float(parts[9] or last_px)
                ask1 = float(parts[19] or last_px)
                if last_px > 0:
                    out[tk] = {
                        "last": last_px,
                        "bid1": bid1 if bid1 > 0 else last_px,
                        "ask1": ask1 if ask1 > 0 else last_px,
                    }
    except Exception:
        pass

    # 对未命中标的用 Yahoo 兜底
    for tk in yf_tickers:
        if tk not in out:
            try:
                d = pe.fetch_ohlcv(tk, "5d")
                lp = d["close"][-1]
                out[tk] = {"last": lp, "bid1": lp, "ask1": lp}
            except Exception:
                pass
    return out


class FutuPaperBroker:
    """封装富途 OpenD 模拟盘交易上下文，严格物理锁死 TrdEnv.SIMULATE"""

    def __init__(self, host: str = "127.0.0.1", port: int = 11111):
        from futu import OpenSecTradeContext, RET_OK, SecurityFirm, TrdEnv, TrdMarket

        self.futu = __import__("futu")
        self.host = host
        self.port = port
        self.TRD_ENV = TrdEnv.SIMULATE  # 物理焊死模拟盘！

        # 创建无市场过滤主上下文以枚举全部模拟股票账户 ID
        self.master_ctx = OpenSecTradeContext(filter_trdmarket=TrdMarket.NONE, host=host, port=port)
        ret, df = self.master_ctx.get_acc_list()
        if ret != RET_OK:
            raise RuntimeError(f"连接 FutuOpenD ({host}:{port}) 获取账户列表失败: {df}")

        self.sim_acc_ids: Dict[str, int] = {}
        self.ctxs: Dict[str, OpenSecTradeContext] = {}

        # 解析三大独立模拟股票子账户 (剔除期权专用模拟户，绝不触碰 REAL 实盘户)
        for _, row in df.iterrows():
            if str(row.get("trd_env", "")).upper() != "SIMULATE":
                continue
            sim_type = str(row.get("sim_acc_type", "STOCK")).upper()
            if "OPTION" in sim_type:
                continue
            acc_id = int(row["acc_id"])
            auths = row.get("trd_market_auth", [])
            if isinstance(auths, str):
                auths = [auths]
            auth_str = ",".join(str(x).upper() for x in auths)
            if "US" in auth_str and "US" not in self.sim_acc_ids:
                self.sim_acc_ids["US"] = acc_id
                self.ctxs["US"] = OpenSecTradeContext(filter_trdmarket=TrdMarket.US, host=host, port=port)
            if ("HK" in auth_str) and "HK" not in self.sim_acc_ids:
                self.sim_acc_ids["HK"] = acc_id
                self.ctxs["HK"] = OpenSecTradeContext(filter_trdmarket=TrdMarket.HK, host=host, port=port)
            if ("CN" in auth_str or "HKCC" in auth_str) and "CN" not in self.sim_acc_ids:
                self.sim_acc_ids["CN"] = acc_id
                tm = TrdMarket.CN if hasattr(TrdMarket, "CN") else TrdMarket.HKCC
                self.ctxs["CN"] = OpenSecTradeContext(filter_trdmarket=tm, host=host, port=port)

        print(f"[FUTU_SIM] 成功绑定富途官方模拟盘账户 (100% 隔离实盘): {self.sim_acc_ids}")

    def close(self) -> None:
        try:
            self.master_ctx.close()
        except Exception:
            pass
        for c in self.ctxs.values():
            try:
                c.close()
            except Exception:
                pass

    def get_account_summary(self, mkt: str) -> Optional[Dict]:
        if mkt not in self.sim_acc_ids:
            return None
        ctx = self.ctxs[mkt]
        acc_id = self.sim_acc_ids[mkt]
        ret, df = ctx.accinfo_query(trd_env=self.TRD_ENV, acc_id=acc_id, refresh_cache=True)
        if ret != self.futu.RET_OK or df.empty:
            return None
        r0 = df.iloc[0]
        ret_p, df_p = ctx.position_list_query(trd_env=self.TRD_ENV, acc_id=acc_id, refresh_cache=True)
        positions = []
        if ret_p == self.futu.RET_OK and not df_p.empty:
            for _, pr in df_p.iterrows():
                qty = float(pr.get("qty", 0))
                if qty <= 0:
                    continue
                positions.append({
                    "futu_code": str(pr.get("code", "")),
                    "yf_ticker": futu_to_yahoo_code(str(pr.get("code", ""))),
                    "name": str(pr.get("stock_name", "")),
                    "qty": qty,
                    "can_sell_qty": float(pr.get("can_sell_qty", qty)),
                    "cost_price": round(float(pr.get("cost_price", 0) or 0), 3),
                    "nominal_price": round(float(pr.get("nominal_price", 0) or 0), 3),
                    "market_val": round(float(pr.get("market_val", 0) or 0), 2),
                    "pl_val": round(float(pr.get("pl_val", 0) or 0), 2),
                    "pl_ratio_pct": round(float(pr.get("pl_ratio", 0) or 0), 2),
                })
        return {
            "market": mkt,
            "acc_id": acc_id,
            "total_assets": round(float(r0.get("total_assets", 0) or 0), 2),
            "cash": round(float(r0.get("cash", 0) or 0), 2),
            "market_val": round(float(r0.get("market_val", 0) or 0), 2),
            "positions": positions,
        }

    def place_sim_order(self, mkt: str, yf_ticker: str, action: str, qty: int, ref_quote: Dict[str, float], reason: str) -> Optional[Dict]:
        """
        向富途官方模拟盘发送真实限价对手单 (OrderType.NORMAL + 0.3% 对手价滑点保护，确保模拟盘秒级成交不拒单)
        """
        assert self.TRD_ENV == self.futu.TrdEnv.SIMULATE, "FATAL: 严禁在非 SIMULATE 环境下发单！"
        if mkt not in self.sim_acc_ids or qty <= 0:
            return None
        ctx = self.ctxs[mkt]
        acc_id = self.sim_acc_ids[mkt]
        f_code = yahoo_to_futu_code(yf_ticker)
        is_buy = action.upper() == "BUY"
        trd_side = self.futu.TrdSide.BUY if is_buy else self.futu.TrdSide.SELL

        # 买单取卖一价 Ask1 上浮 0.25% 积极吃单；卖单取买一价 Bid1 下浮 0.25% 积极出货
        base_px = ref_quote.get("ask1", ref_quote["last"]) if is_buy else ref_quote.get("bid1", ref_quote["last"])
        limit_px = round_Order_Price(mkt, base_px * (1.0025 if is_buy else 0.9975))
        allow_ext = (mkt == "US") and pe.get_market_window_info("US").get("is_extended_hours", False)

        order_kwargs = dict(
            price=limit_px,
            qty=qty,
            code=f_code,
            trd_side=trd_side,
            order_type=self.futu.OrderType.NORMAL,
            trd_env=self.TRD_ENV,
            acc_id=acc_id,
            remark=reason[:60],
        )
        if mkt == "US":
            order_kwargs["fill_outside_rth"] = bool(allow_ext)
        try:
            ret, df = ctx.place_order(**order_kwargs)
        except TypeError:
            order_kwargs.pop("fill_outside_rth", None)
            ret, df = ctx.place_order(**order_kwargs)
        if ret != self.futu.RET_OK:
            print(f"[FUTU_ORDER_ERR] {mkt} {action} {f_code} x{qty} @ {limit_px}: {df}")
            return None
        oid = str(df.iloc[0].get("order_id", ""))
        print(f"[FUTU_ORDER_OK] {mkt} {action} {f_code} x{qty} @ {limit_px} (order_id={oid}) | {reason}")
        return {
            "market": mkt,
            "order_id": oid,
            "action": action.upper(),
            "futu_code": f_code,
            "ticker": yf_ticker,
            "qty": qty,
            "limit_price": limit_px,
            "reason": reason,
        }


def calc_order_qty(mkt: str, yf_ticker: str, target_amt: float, px: float) -> int:
    if px <= 0:
        return 0
    raw = target_amt / (px * 1.005)
    if mkt == "CN":
        return int(math.floor(raw / 100.0) * 100)
    if mkt == "HK":
        lot = pe.HK_LOT_SIZES.get(yf_ticker, 100)
        return int(math.floor(raw / float(lot)) * lot)
    return int(math.floor(raw))  # 富途美股模拟盘整股下单最稳妥


def format_futu_wechat_report(broker: FutuPaperBroker, scan_data: Dict, orders_placed: List[Dict], header_note: str) -> str:
    lines: List[str] = []
    bj_str = pe.get_beijing_now().strftime("%Y-%m-%d %H:%M:%S CST")
    lines.append(f"> 🏦 **柜台数据源**：`富途牛牛官方模拟撮合柜台 (TrdEnv.SIMULATE)`")
    lines.append(f"> 🕒 **核算时间**：`{bj_str}` ｜ **美股 VIX**：`{scan_data['us_vix']['vix']}`")
    lines.append("")

    if orders_placed:
        lines.append("### 🚨 富途模拟柜台最新委托/成交通知")
        for o in orders_placed:
            icon = "🟢买入" if o["action"] == "BUY" else "🔴卖出"
            lines.append(
                f"- **{icon} `{o['futu_code']}`**：`{o['qty']}` 股 @ 委托限价 `{o['limit_price']}` "
                f"(富途单号 `{o['order_id']}`) — *{o['reason']}*"
            )
        lines.append("")

    lines.append("### 💰 富途三大百万模拟账户官方净值与盈亏")
    specs = pe.ACCOUNT_SPECS
    for m in ("CN", "HK", "US"):
        spec = specs[m]
        sym = spec["symbol"]
        init_cap = spec["initial_capital"]
        summ = broker.get_account_summary(m)
        if not summ:
            lines.append(f"- **{spec['label']}**：*未检测到已激活的富途该市场模拟子账户，请在富途牛牛 App【模拟炒股】中点开激活*")
            continue
        tot = summ["total_assets"]
        net_pnl = round(tot - init_cap, 2)
        ret_pct = round((tot / init_cap - 1.0) * 100.0, 2)
        nav = round(tot / init_cap, 4)
        lines.append(
            f"- **{spec['label']}** (`#{summ['acc_id']}`)：总资产 **`{sym}{tot:,.2f}`** ｜ 净值 **`{nav:.4f}`** ｜ "
            f"累计净盈亏 **`{net_pnl:+,.2f}` (`{ret_pct:+.2f}%`)** ｜ 持仓市值 `{sym}{summ['market_val']:,.2f}` / 现金 `{sym}{summ['cash']:,.2f}`"
        )
        for p in summ["positions"]:
            lines.append(
                f"  - `{p['futu_code']}` {p['name']}：`{int(p['qty'])}`股 (可卖 `{int(p['can_sell_qty'])}`) ｜ "
                f"成本 `{sym}{p['cost_price']}` → 现价 **`{sym}{p['nominal_price']}`** ｜ "
                f"官方浮盈 **`{p['pl_val']:+,.2f}` (`{p['pl_ratio_pct']:+.2f}%`)**"
            )
    return "\n".join(lines)


def run_daemon_loop(host: str, port: int, poll_seconds: int = 15, once_report: bool = False) -> None:
    broker = FutuPaperBroker(host=host, port=port)
    state_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "futu_daemon_state.json")
    if os.path.exists(state_path):
        with open(state_path, "r", encoding="utf-8") as f:
            d_state = json.load(f)
    else:
        d_state = {"executed_windows": {}, "cabin_tags": {}, "stop_prices": {}}

    def save_state() -> None:
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(d_state, f, indent=2, ensure_ascii=False)

    if once_report:
        scan_data = pe.cmd_scan()
        title = "🐱 猫粮守护一号 · 富途官方模拟盘连接成功首报"
        body = format_futu_wechat_report(broker, scan_data, [], title)
        print(body)
        res = notifier.send_wechat_notification(title, body)
        print("[WECHAT]", res)
        broker.close()
        return

    print(f"[DAEMON] 🐱 猫粮守护一号·富途 7x24 秒级实时守护进程已启动 (轮询间隔 {poll_seconds}s)...")
    last_full_scan_ts = 0.0
    cached_scan: Optional[Dict] = None

    while True:
        try:
            now_ts = time.time()
            # 每 5 分钟刷新一次全市场日线技术指标 (MA200 / MA5 / RSI2 / ATR14)
            if cached_scan is None or (now_ts - last_full_scan_ts > 300):
                cached_scan = pe.cmd_scan()
                last_full_scan_ts = now_ts

            orders_this_tick: List[Dict] = []
            bj_now = pe.get_beijing_now()
            et_now, _ = pe.get_us_eastern_now()
            bj_dt = bj_now.strftime("%Y-%m-%d")
            et_dt = et_now.strftime("%Y-%m-%d")

            # 1. 秒级盘中/美股盘前盘后实时巡检 (每 15 秒刷五档盘口：+2.2xATR保本棘轮 + Bid1硬止损 + MA5限价止盈)
            for mkt in ("CN", "HK", "US"):
                if mkt not in broker.sim_acc_ids:
                    continue
                win = pe.get_market_window_info(mkt)
                if not (win["is_open"] or (mkt == "US" and win.get("is_extended_hours"))):
                    continue
                summ = broker.get_account_summary(mkt)
                if not summ or not summ["positions"]:
                    continue
                held_tks = [p["yf_ticker"] for p in summ["positions"]]
                live_quotes = pe.fetch_realtime_quotes(held_tks)
                stock_meta = {s["ticker"]: s for s in cached_scan["all_stocks"] if s["market"] == mkt}

                for p in summ["positions"]:
                    tk = p["yf_ticker"]
                    if tk == FUTU_RESERVOIR_MAP.get(mkt) or p["can_sell_qty"] <= 0:
                        continue
                    q = live_quotes.get(tk)
                    if not q:
                        continue
                    if mkt == "US" and (not win["is_open"]) and q.get("spread_pct", 9.9) > 0.25:
                        continue
                    s_info = stock_meta.get(tk, {})
                    atr_v = s_info.get("atr14", 0.0)
                    if atr_v > 0 and p["cost_price"] > 0 and q["last"] >= p["cost_price"] + 2.2 * atr_v:
                        be_px = round(p["cost_price"] * 1.002, 2)
                        if be_px > d_state["stop_prices"].get(tk, 0.0):
                            d_state["stop_prices"][tk] = be_px
                            save_state()
                    stop_px = d_state["stop_prices"].get(tk) or s_info.get("cat_food_stop", 0.0)
                    if stop_px > 0 and q["bid1"] <= stop_px:
                        od = broker.place_sim_order(
                            mkt,
                            tk,
                            "SELL",
                            int(p["can_sell_qty"]),
                            q,
                            f"v3.5秒级盘口硬止损: Bid1({q['bid1']})<=止损({stop_px})",
                        )
                        if od:
                            orders_this_tick.append(od)
                    elif d_state["cabin_tags"].get(tk) == "SHORT_DIP" and mkt in ("US", "HK") and s_info.get("ma5", 0) > 0 and q["bid1"] >= s_info["ma5"]:
                        sell_q = max(1, int(p["can_sell_qty"] * 0.65)) if mkt == "US" else int(p["can_sell_qty"])
                        od = broker.place_sim_order(
                            mkt,
                            tk,
                            "SELL",
                            sell_q,
                            q,
                            f"v3.5实时盘口触达MA5({s_info['ma5']})限价止盈",
                        )
                        if od:
                            orders_this_tick.append(od)
                            d_state["stop_prices"][tk] = round(p["cost_price"] * 1.0015, 2)
                            save_state()

            # 2. 三大市场尾盘决算窗口自动建仓 & MA5 收盘止盈
            for mkt, m_date in (("CN", bj_dt), ("HK", bj_dt), ("US", et_dt)):
                if mkt not in broker.sim_acc_ids:
                    continue
                win = pe.get_market_window_info(mkt)
                w_key = f"FUTU_TAIL_{mkt}_{m_date}"
                if win["is_tail_window"] and (w_key not in d_state["executed_windows"]):
                    # 刷新一次最新全量扫描确认尾盘指标
                    cached_scan = pe.cmd_scan()
                    last_full_scan_ts = time.time()
                    m_info = cached_scan["markets"][mkt]
                    if m_info["broad_benchmarks"] and m_info["broad_benchmarks"][0]["as_of"] == m_date:
                        summ = broker.get_account_summary(mkt)
                        if summ:
                            tot_eq = summ["total_assets"]
                            held_map = {p["yf_ticker"]: p for p in summ["positions"]}
                            s_map = {s["ticker"]: s for s in cached_scan["all_stocks"] if s["market"] == mkt}
                            q_all = fetch_tencent_realtime_prices(list(set(list(held_map.keys()) + [x["ticker"] for x in m_info["above_ma200_eligible_leaders"]] + [x["ticker"] for x in m_info["dip_buy_signals"]])))

                            # (a) SHORT_DIP 站回 MA5 止盈 & 底仓破年线止损
                            for tk, p_obj in list(held_map.items()):
                                if tk == FUTU_RESERVOIR_MAP.get(mkt) or p_obj["can_sell_qty"] <= 0:
                                    continue
                                live_s = s_map.get(tk)
                                if not live_s:
                                    continue
                                cab = d_state["cabin_tags"].get(tk, "LONG_CORE")
                                q = q_all.get(tk, {"last": live_s["close"], "bid1": live_s["close"], "ask1": live_s["close"]})
                                if cab == "SHORT_DIP" and q["last"] >= live_s["ma5"]:
                                    od = broker.place_sim_order(mkt, tk, "SELL", int(p_obj["can_sell_qty"]), q, f"尾盘站回MA5({live_s['ma5']})止盈落袋")
                                    if od:
                                        orders_this_tick.append(od)
                                        held_map.pop(tk, None)
                                elif cab == "LONG_CORE" and q["last"] < live_s["ma200"] * 0.985:
                                    od = broker.place_sim_order(mkt, tk, "SELL", int(p_obj["can_sell_qty"]), q, f"尾盘跌破MA200保护线清仓")
                                    if od:
                                        orders_this_tick.append(od)
                                        held_map.pop(tk, None)

                            # (b) 补充 LONG_CORE 年线上核心底仓 (最多3只跨簇，每只 8% <= 10% 红线)
                            core_held_cnt = sum(1 for t in held_map if d_state["cabin_tags"].get(t) == "LONG_CORE")
                            for leader in m_info["above_ma200_eligible_leaders"]:
                                if core_held_cnt >= 3:
                                    break
                                tk = leader["ticker"]
                                if tk in held_map or leader["close"] < leader["ma50"] or leader["rsi2"] >= 85.0:
                                    continue
                                q = q_all.get(tk, {"last": leader["close"], "bid1": leader["close"], "ask1": leader["close"]})
                                qty = calc_order_qty(mkt, tk, tot_eq * 0.08, q["ask1"])
                                if qty > 0 and (qty * q["ask1"] <= summ["cash"] * 0.95):
                                    od = broker.place_sim_order(mkt, tk, "BUY", qty, q, f"年线上+{leader['dist_ma200_pct']}%核心底仓")
                                    if od:
                                        orders_this_tick.append(od)
                                        d_state["cabin_tags"][tk] = "LONG_CORE"
                                        d_state["stop_prices"][tk] = leader["cat_food_stop"]
                                        held_map[tk] = {"qty": qty}
                                        summ["cash"] -= qty * q["ask1"]
                                        core_held_cnt += 1

                            # (c) 捕捉 SHORT_DIP 尾盘急跌接针买点 (每只 7% <= 10% 红线)
                            dip_held_cnt = sum(1 for t in held_map if d_state["cabin_tags"].get(t) == "SHORT_DIP")
                            for dip in m_info["dip_buy_signals"]:
                                if dip_held_cnt >= 3:
                                    break
                                tk = dip["ticker"]
                                if tk in held_map:
                                    continue
                                q = q_all.get(tk, {"last": dip["close"], "bid1": dip["close"], "ask1": dip["close"]})
                                qty = calc_order_qty(mkt, tk, tot_eq * 0.07, q["ask1"])
                                if qty > 0 and (qty * q["ask1"] <= summ["cash"] * 0.95):
                                    od = broker.place_sim_order(mkt, tk, "BUY", qty, q, f"RSI2={dip['rsi2']}尾盘急跌接针(目标MA5={dip['ma5']})")
                                    if od:
                                        orders_this_tick.append(od)
                                        d_state["cabin_tags"][tk] = "SHORT_DIP"
                                        d_state["stop_prices"][tk] = dip["cat_food_stop"]
                                        held_map[tk] = {"qty": qty}
                                        summ["cash"] -= qty * q["ask1"]
                                        dip_held_cnt += 1

                    d_state["executed_windows"][w_key] = bj_now.strftime("%Y-%m-%d %H:%M:%S")
                    save_state()

            # 3. 若本轮有任何实时下单成交，立即等待 3 秒待富途模拟柜台撮合落账后推微信！
            if orders_this_tick:
                time.sleep(3)
                title = f"🚨 富途模拟盘实时成交通知 ({bj_now.strftime('%m-%d %H:%M:%S')})"
                body = format_futu_wechat_report(broker, cached_scan, orders_this_tick, title)
                notifier.send_wechat_notification(title, body)

            # 4. 每日亚太收盘 (16:08 HKT) & 美股收盘 (16:08 ET) 官方账单定时推送到微信
            asia_rep_key = f"FUTU_ASIA_CLOSE_{bj_dt}"
            if bj_now.weekday() < 5 and (bj_now.hour == 16 and 8 <= bj_now.minute <= 20) and (asia_rep_key not in d_state["executed_windows"]):
                title = f"📊 猫粮一号 · 富途亚太收盘官方账单 ({bj_dt})"
                body = format_futu_wechat_report(broker, cached_scan, [], title)
                notifier.send_wechat_notification(title, body)
                d_state["executed_windows"][asia_rep_key] = bj_now.strftime("%Y-%m-%d %H:%M:%S")
                save_state()

            us_rep_key = f"FUTU_US_CLOSE_{et_dt}"
            if et_now.weekday() < 5 and (et_now.hour == 16 and 8 <= et_now.minute <= 20) and (us_rep_key not in d_state["executed_windows"]):
                title = f"🌎 猫粮一号 · 富途美股收盘暨三账户官方总账单 ({et_dt})"
                body = format_futu_wechat_report(broker, cached_scan, [], title)
                notifier.send_wechat_notification(title, body)
                d_state["executed_windows"][us_rep_key] = bj_now.strftime("%Y-%m-%d %H:%M:%S")
                save_state()

        except Exception as loop_err:
            print(f"[DAEMON_WARN] {loop_err}")

        time.sleep(poll_seconds)


def main() -> None:
    parser = argparse.ArgumentParser(description="NekoCapital Futu OpenD 24x7 Real-Time Cloud Daemon")
    parser.add_argument("--host", default=os.environ.get("FUTU_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("FUTU_PORT", "11111")))
    parser.add_argument("--poll-seconds", type=int, default=15)
    parser.add_argument("--test-once", action="store_true", help="连接富途模拟柜台读取一次三大百万账户资产并推微信验证")
    args = parser.parse_args()
    run_daemon_loop(host=args.host, port=args.port, poll_seconds=args.poll_seconds, once_report=args.test_once)


if __name__ == "__main__":
    main()
