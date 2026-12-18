# ☁️ 香港云服务器 7×24 直接运行富途官方模拟盘完整指南

本目录 (`cloud_futu/`) 提供在 **Ubuntu 云主机** 上 24 小时不间断运行 **`FutuOpenD` + `futu_live_daemon.py`** 的完整生产级套件，直接接管您在 **富途牛牛 App** 内的 **100 万美元美股、100 万港币港股、100 万人民币 A 股通** 三大官方模拟账户。

---

## 一、选购云服务器 4 条避坑铁律（月费约 ¥24~35）

1. **地域节点**：选 **中国香港（Hong Kong）**（阿里云轻量 / 腾讯云轻量 / AWS Lightsail 香港均可）—— 免备案、距富途香港撮合机房 `<3ms`，且同时直连美股行情与国内微信推送无墙。
2. **CPU 架构（必看！）**：**必须选 `x86_64`（Intel / AMD）**！切勿选 ARM 架构（富途官方 Linux 网关仅提供 `x86_64` 编译包）。
3. **系统与规格**：**`Ubuntu 22.04 LTS` 或 `Ubuntu 24.04 LTS`（2核 2G 内存）** 绰绰有余（总内存占用不到 300MB）。
4. **安全防火墙**：**只需保留 SSH `22` 端口，严禁对外网开放 `11111` 端口**！`FutuOpenD` 与策略脚本均在云主机内部通过 `127.0.0.1:11111` 通信，外部黑客 0 暴露面。

---

## 二、云主机 5 分钟部署全流程（SSH 登录后复制粘贴）

### 第 1 步：一键拉取仓库并安装 Python 虚拟环境与 `systemd` 服务

```bash
git clone https://github.com/zoumingweialtair-web/NekoCapital-Management.git
cd NekoCapital-Management
bash cloud_futu/setup_ubuntu.sh
```

### 第 2 步：下载并启动 Linux 无界面版 `FutuOpenD`（首次输一次短信验证码）

1. 前往富途官方下载页 [https://www.futunn.com/download/openAPI](https://www.futunn.com/download/openAPI) 复制最新 **Linux (Ubuntu/CentOS x64) 版 `FutuOpenD`** 下载链接，在云主机下载解压（例如解压至 `~/FutuOpenD`）：
   ```bash
   mkdir -p ~/futu && cd ~/futu
   # 将下方 URL 替换为富途官网最新 Linux CommandLine tar.gz 链接
   # wget <富途官网Linux包链接> && tar -zxvf Futu_OpenD_*.tar.gz
   ```
2. 编辑解压目录内的 `FutuOpenD.xml`：
   * `<ip>127.0.0.1</ip>`、`<port>11111</port>`
   * `<login_account>你的富途牛牛号或手机号</login_account>`
   * `<login_pwd>你的富途登录密码</login_pwd>`
3. 使用 `tmux` 在后台会话启动 `FutuOpenD` 并输入一次新设备短信验证码：
   ```bash
   tmux new -s futu
   ./FutuOpenD
   ```
   * 当屏幕提示需要手机验证码时，直接在控制台输入：
     ```text
     input_phone_verify_code -code=你手机收到的6位验证码
     ```
   * 看到 `Login success` 后，按快捷键 **`Ctrl+B` 松开再按 `D`** 即可将 `FutuOpenD` 留在后台 24 小时常驻运行！（由于云服务器 IP 固定，认证一次后长期免扫码自动保活。）

### 第 3 步：填入微信推送码并一键点火启动 7×24 实时盯盘守护进程

```bash
# 1. 填入 PUSHPLUS_TOKEN (或 SERVERCHAN_KEY / WECHAT_WEBHOOK_URL)
sudo nano /etc/neko_futu.env

# 2. 测试读取富途三大百万模拟账户官方净资产并推送第一条微信账单！
sudo systemctl start neko-futu-daemon
sudo systemctl enable neko-futu-daemon

# 3. 实时查看盘中 15 秒级盯盘日志
sudo journalctl -u neko-futu-daemon -f
```

---

## 三、启动后的全天候自动化体验

1. **手机富途牛牛 App 实时看盘**：随时打开手机 **富途牛牛 App $\rightarrow$ 交易 $\rightarrow$ 模拟炒股**，三大 100 万账户的挂单、成交、五档撮合、分时净值跳动全部在 App 内实时可见。
2. **盘中 15 秒级实时风控与尾盘自动调仓**：开盘时段每 15 秒直连 0 延迟五档买一卖一盘口（免买富途付费行情卡），一旦触发 `-2.5×ATR` 硬止损或尾盘 `RSI(2)` 买点 / `MA5` 止盈，当场向富途模拟柜台发单，**3 秒内把富途官方单号与最新净资产推到您的个人微信**。
3. **绝对资金安全**：[`futu_live_daemon.py`](./futu_live_daemon.py) 在代码底层硬编码 `assert self.TRD_ENV == TrdEnv.SIMULATE`，物理锁死只在模拟账户运行。
