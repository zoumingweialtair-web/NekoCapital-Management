#!/usr/bin/env bash
set -euo pipefail

echo "=========================================================="
echo "🐱 猫粮守护一号 · 香港 Ubuntu 云主机一键部署脚本 (Futu OpenD + 7x24 守护进程)"
echo "=========================================================="

ARCH=$(uname -m)
if [ "$ARCH" != "x86_64" ]; then
  echo "❌ [架构警告] 当前服务器架构为 $ARCH！富途官方 Linux 版 FutuOpenD 仅支持 x86_64 (Intel/AMD)，请更换为 x86_64 云主机！"
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
cd "$PROJECT_ROOT"

echo "👉 [1/4] 安装 Ubuntu 基础环境 (python3-venv, tmux, curl)..."
sudo apt-get update -y
sudo apt-get install -y python3 python3-venv python3-pip tmux curl tar git

echo "👉 [2/4] 创建独立 Python 虚拟环境 (.venv) 并安装 futu-api..."
if [ ! -d "$PROJECT_ROOT/.venv" ]; then
  python3 -m venv "$PROJECT_ROOT/.venv"
fi
"$PROJECT_ROOT/.venv/bin/pip" install --upgrade pip
"$PROJECT_ROOT/.venv/bin/pip" install -r "$SCRIPT_DIR/requirements.txt"

ENV_FILE="/etc/neko_futu.env"
echo "👉 [3/4] 初始化微信推送环境变量配置文件 ($ENV_FILE)..."
if [ ! -f "$ENV_FILE" ]; then
  sudo bash -c "cat > $ENV_FILE" << 'EOF'
# 请在下方填入任意一个微信推送凭证 (保存后重启服务生效)
PUSHPLUS_TOKEN=
SERVERCHAN_KEY=
WECHAT_WEBHOOK_URL=
FUTU_HOST=127.0.0.1
FUTU_PORT=11111
EOF
  sudo chmod 600 "$ENV_FILE"
fi

SERVICE_FILE="/etc/systemd/system/neko-futu-daemon.service"
RUN_USER="$(whoami)"
echo "👉 [4/4] 注册 systemd 7x24 常驻守护进程 (neko-futu-daemon.service)..."
sudo bash -c "cat > $SERVICE_FILE" << EOF
[Unit]
Description=NekoCapital 24x7 Futu OpenD Real-Time Paper Trading Daemon
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${RUN_USER}
WorkingDirectory=${PROJECT_ROOT}
EnvironmentFile=${ENV_FILE}
ExecStart=${PROJECT_ROOT}/.venv/bin/python ${SCRIPT_DIR}/futu_live_daemon.py --poll-seconds 15
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload

echo ""
echo "✅ 环境与守护服务安装完成！接下来只需 3 步点火启动："
echo "----------------------------------------------------------"
echo "1) 编辑微信 Token：  sudo nano /etc/neko_futu.env"
echo "2) 在 tmux 后台启动 Linux 版 FutuOpenD (监听本地 127.0.0.1:11111 并完成首次短信设备验证)"
echo "3) 测试首条微信官方模拟账单并开启 7x24 自动巡航："
echo "   set -a && source /etc/neko_futu.env && set +a"
echo "   $PROJECT_ROOT/.venv/bin/python $SCRIPT_DIR/futu_live_daemon.py --test-once"
echo "   sudo systemctl enable --now neko-futu-daemon"
echo "   sudo journalctl -u neko-futu-daemon -f"
echo "----------------------------------------------------------"
