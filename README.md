# 🐱 NekoCapital-Management · 猫粮守护一号

**美·港·A 三大独立百万本币账户 7×24 全天候量化模拟实盘基金**（基于 1928–2026 年跨周期历史审计核验的《猫粮本金安全五条底线》构建，纯 Python 标准库零依赖驱动，由 GitHub Actions 全天候自动盯盘、交易入账并推送个人微信）。

---

## 一、三大独立百万本币实盘账户架构

| 独立账户 | 初始本金 | 交割与真实摩擦 | 核心水库标的 | 正常交易与尾盘决算窗口 |
| :--- | :---: | :--- | :---: | :--- |
| **🇺🇸 美股账户 (`US`)** | **`$1,000,000.00` USD** | `T+0`，单边摩擦 `0.03%` | `SGOV` (0-3月美债) | 美东 `09:30–16:00`（尾盘窗 `15:35–16:00 ET`，自动切换夏/冬令时） |
| **🇨🇳 A股账户 (`CN`)** | **`¥1,000,000.00` CNY** | 严格 `T+1` 锁仓，`100` 股整手，买 `0.04%` / 卖 `0.09%` | `511880.SS` (银华日利) | 北京 `09:30–11:30, 13:00–15:00`（个股开仓严锁 `14:35–15:00` 尾盘） |
| **🇭🇰 港股账户 (`HK`)** | **`HK$1,000,000.00` HKD** | `T+0`，港交所真实每手股数，个股双边 `0.30%`，`RSI(2)<=8` | `3053.HK` (南方港元货币) | 香港 `09:30–12:00, 13:00–16:08`（尾盘窗 `15:35–16:08`） |

---

## 二、1 分钟开启个人微信自动推送（任选其一配置到 GitHub Secrets）

打开本仓库网页端：**`Settings` $\rightarrow$ `Secrets and variables` $\rightarrow$ `Actions` $\rightarrow$ 点击 `New repository secret`**，任选以下最顺手的一种填入即可（推荐方式 1，10 秒搞定）：

### 方式 1：PushPlus 个人微信直推（最简单 · 推荐）
1. 打开 [https://www.pushplus.plus](https://www.pushplus.plus) 用个人微信扫码登录并关注公众号，页面上直接复制你的 **Token**（一串 32 位字母数字）。
2. 在 GitHub 仓库新建 Secret：
   * **Name**: `PUSHPLUS_TOKEN`
   * **Secret**: 粘贴刚刚复制的 Token。

### 方式 2：Server酱 个人微信直推
1. 打开 [https://sct.ftqq.com](https://sct.ftqq.com) 微信扫码登录，复制你的 **SendKey**（`SCT...` 开头）。
2. 在 GitHub 仓库新建 Secret：
   * **Name**: `SERVERCHAN_KEY`
   * **Secret**: 粘贴你的 `SendKey`。

### 方式 3：企业微信群机器人（免装 App 可在个人微信直接收）
1. 将企业微信群机器人的 Webhook 地址填入 Secret：
   * **Name**: `WECHAT_WEBHOOK_URL`
   * **Secret**: `https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...`

---

## 三、立即测试第一条微信持仓盈利推送

配置好上述任意一个 Secret 后：
1. 点击本仓库顶部的 **`Actions`** 标签页；
2. 左侧点击 **`🐱 NekoCapital 24x7 Tri-Market Quant Runner`**；
3. 右侧点击 **`Run workflow`**（默认模式即为 `report_only`）$\rightarrow$ 点击绿色的 **`Run workflow`** 按钮；
4. 等待约 **15 秒**，你的微信就会收到第一份实时《🐱 猫粮守护一号 · 三账户实时持仓与盈利快报》！

此后无需任何人工干预：
* **盘中/尾盘一旦触发买卖交易**：微信立即收到成交通知与最新持仓盈利；
* **每个交易日 `15:50` 前后**：微信收到 **A股 & 港股双市收盘持仓与盈利日报**；
* **每个美股交易日收盘（北京次日 `04:50` / 夏令时 `03:50`）**：微信收到 **美股收盘暨三大百万本币账户日终总报**，且每次净值与调仓自动提交保存在 [`ledger.json`](./ledger.json) 的 Git 历史记录中。

---

## 四、本地运维命令速查

```bash
# 查看三大独立账户实时盯市净值与盈亏
python portfolio_engine.py status ALL

# 扫描美·港·A 三地宽基双动量与实时买卖信号
python portfolio_engine.py scan

# 本地演练自动策略大脑 (不改账本、不发微信)
python auto_trader.py --session auto --dry-run
```
