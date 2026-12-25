# 🐱 NekoCapital-Management · 猫粮守护一号 (`v3.5` 全时段五档盘口与平行赛马版)

**美·港·A 三大独立百万本币账户 7×24 全时段量化模拟实盘基金** —— 基于 1928–2026 年跨周期审计与 2012–2026 年 84 资产无幸存者偏差实证回测升级至 **`v3.5` 全时段五层风控架构**，纯 Python 标准库零依赖驱动，由 GitHub Actions **五班接力盘中 15 秒驻留实时监听** 五档买卖盘口（`Bid1 / Ask1`）、自动撮合入账并秒级推送个人微信。

---

## 一、`v3.5` 核心量化与工程架构总览

### 1. 三大独立百万本币实盘账户（真实五档对手价 `Bid1/Ask1` 撮合）

| 独立账户 | 初始本金 | 真实摩擦与撮合机制 | 本币对冲舱 (`HEDGE`) & 水库 (`CASH`) | 全时段覆盖窗口 |
| :--- | :---: | :--- | :---: | :--- |
| **🇺🇸 美股账户 (`US`)** | **`$1,000,000.00` USD** | `T+0`，买按 `Ask1` / 卖按 `Bid1`，单边 `0.03%`，扩展时段点差保护 `<=0.25%` | 对冲：`GLD` / `IEF`<br>水库：`SGOV` | **盘前 `04:00–09:30 ET`** + **常规 `09:30–16:00 ET`** + **盘后 `16:00–20:00 ET`** |
| **🇨🇳 A股账户 (`CN`)** | **`¥1,000,000.00` CNY** | 个股严格 `T+1` 锁仓（货基/黄金/国债ETF支持 `T+0`），`100` 股整手，买 `0.04%` / 卖 `0.09%` | 对冲：`518880.SS` / `511010.SS` / `511260.SS`<br>水库：`511880.SS` | 北京 `09:30–11:30, 13:00–15:00`（个股开仓严锁 `14:35–15:05` 尾盘） |
| **🇭🇰 港股账户 (`HK`)** | **`HK$1,000,000.00` HKD** | `T+0`，港交所真实每手股数，买 `Ask1` / 卖 `Bid1`，个股双边 `0.30%`，`RSI(2)<=8` | 对冲：`2840.HK` / `3110.HK`<br>水库：`3053.HK` | 香港 `09:30–12:00, 13:00–16:08`（盘中限价 `MA5` 止盈 + 尾盘决算） |

### 2. `v3.5` 五层风控 + 全时段模块 + 三代平行赛马场
* **Layer 1 · `0–100` 连续市场状态评分**：融合宽基趋势斜率（`40`分）+ 核心股票池市场宽度（`35`分）+ 波动率安全度（`25`分），平滑映射目标风险总仓位上限。
* **Layer 2 · 本币跨资产全天候对冲舱 (`HEDGE`)**：熊市或震荡期当本币黄金/国债/红利低波 ETF 自身处于 `MA200 & MA50` 主升趋势时自动从闲置水库划拨配置（单只 `<=17%`，合计 `<=34%`），消灭现金空转期。
* **Layer 3 · 四因子夏普动量选股 & 断头台防飞刀过滤**：综合风险调整动量、120日下行半方差惩罚与52周高点逼近度排序；单日暴跌 `>3.2×ATR` 触发断头台保护拒接飞刀；月末仅对跌破 `MA50` 且动量转负标的温和轮动，绝不卖飞长牛。
* **Layer 4 · 分市场定制 `1/ATR` 风险平价 + 60日相关性去重 + 账户 20期波动率目标缩放 (`<=13.5%`)**。
* **Layer 5 · 盘前盘后与盘中 15 秒驻留挂单簿 ([`open_orders.json`](./open_orders.json))**：
  * **美股盘前/开盘错杀缺口反转 (`GAP_FADE`)**：美东 `06:30–10:05 ET` 捕捉年线上高夏普龙头 `-2.80×ATR ~ -1.15×ATR` 流动性错杀低开买点；
  * **`65% / 35%` 分批限价止盈**：盘前/盘中 `Bid1 >= MA5`（A股盘中冲高 `>= MA5 + 0.8×ATR` 或尾盘 `>= MA5`）即刻落袋 `65%` 并将余仓移至保本线；
  * **`+2.2×ATR` 保本棘轮**：任何持仓浮盈达 `2.2×ATR` 自动将硬止损上移至 `成本 × 1.002` 锁定零亏损胜局；
  * **跨时区隔夜美股风暴护盾**：隔夜 `SPY <= -2.0%` 或 `VIX > 23` 且单日飙升 `>=16%` 时，次日自动冻结 A股/港股新开股票多单。
* **🏆 三代模型同台实盘赛马场 ([`arena/`](./arena))**：主账本 [`ledger.json`](./ledger.json) (`v3.5` 全时段冠军盘) 与 `v3.0` (仅常规盘五层对照盘)、`v2.0` (初代猫粮二元均线基准盘) 面对完全相同的实时五档盘口同步跑盘，并在每日收盘微信日报中输出净值赛马榜与卖出后影子追踪归因！

---

## 二、1 分钟开启个人微信自动推送（GitHub Secrets）

打开本仓库网页端：**`Settings` -> `Secrets and variables` -> `Actions` -> 点击 `New repository secret`**，任选以下最顺手的一种填入即可：

1. **PushPlus 个人微信直推（最简单 · 推荐）**：打开 https://www.pushplus.plus 微信扫码复制 Token，新建 Secret `PUSHPLUS_TOKEN`。
2. **Server酱 个人微信直推**：打开 https://sct.ftqq.com 微信扫码复制 SendKey，新建 Secret `SERVERCHAN_KEY`。
3. **企业微信群机器人**：新建 Secret `WECHAT_WEBHOOK_URL` 填入机器人 Webhook 地址。

配置完成后，进入仓库 **`Actions` -> `🐱 NekoCapital 24x7 Tri-Market Quant Runner (v3.5 Resident 15s)` -> `Run workflow`（选 `report_only`）**，15 秒内微信即收到首份 `v3.5` 三账户持仓与三代赛马快报！

---

## 三、（强烈推荐）1 分钟配置外部零延迟准点唤醒（彻底消除 GitHub 免费定时排队）

GitHub Actions 自带的 `schedule` 免费定时任务在高峰期可能排队延迟 20~90 分钟（虽然本引擎已内置 **5.4 小时超长驻留接力** 与 **盘后 MOC 收盘价自动补结算兜底**，绝不漏单），但如果你希望每天早盘 `09:10`、午盘 `12:50`、美股盘前 `16:20` 等五个班次 **误差 `< 3 秒` 准点启动驻留监听**，只需用免费外部定时器 [cron-job.org](https://cron-job.org) 触发 GitHub `workflow_dispatch` 接口：

1. **生成细粒度 GitHub Token**：
   * 打开 GitHub 右上角头像 -> **`Settings` -> `Developer settings` -> `Personal access tokens` -> `Fine-grained tokens` -> `Generate new token`**；
   * `Repository access` 选 **Only select repositories** -> 勾选 `NekoCapital-Management`；
   * `Permissions` -> `Repository permissions` -> 将 **`Actions`** 设为 **`Read and write`**，生成并复制 `github_pat_...`。
2. **在 [cron-job.org](https://cron-job.org) 新建免费定时 Webhook**（免费版即支持精确到秒的定时 HTTP POST）：
   * **URL**: `https://api.github.com/repos/zoumingweialtair-web/NekoCapital-Management/actions/workflows/neko_fund_24x7.yml/dispatches`
   * **Request Method**: `POST`
   * **Headers**:
     * `Accept`: `application/vnd.github+json`
     * `Authorization`: `Bearer 你的github_pat_令牌`
     * `Content-Type`: `application/json`
   * **Request Body**:
     ```json
     {"ref":"main","inputs":{"session":"resident_auto"}}
     ```
   * **Schedule (时区选 `Asia/Shanghai`，周一至周五)**：设置 `09:10`、`12:50`、`16:20`、`21:28`、`02:30` 五个唤醒点即可实现全年 `<3 秒` 零延迟全天候 15 秒级实盘驻留监听！

---

## 四、本地与云服务器运维命令速查

```bash
# 1. 查看三大独立账户实时五档盯市净值、保本棘轮状态与风控合规报表
python portfolio_engine.py status ALL

# 2. 实时拉取指定标的腾讯五档 Bid1/Ask1 + Yahoo 美股盘前盘后最新报价
python portfolio_engine.py quotes MA,SGOV,600900.SS,300760.SZ,3053.HK

# 3. 扫描美·港·A 三地 0-100 连续状态分、跨资产对冲与四因子夏普信号
python portfolio_engine.py scan

# 4. 单次演练 v3.5 自动策略与三代平行赛马大脑 (不改账本、不发微信)
python auto_trader.py --session auto --dry-run

# 5. 启动盘中 15 秒驻留实时监听器 (本地测试 1 分钟演练模式)
python live_resident_runner.py --shift auto --max-minutes 1 --poll-seconds 15 --dry-run
```
