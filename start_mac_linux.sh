#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1; then
  echo "[错误] 未检测到 python3，请先安装 Python 3.10+"
  exit 1
fi

if [ ! -d ".venv" ]; then
  echo "[1/3] 首次运行，正在创建虚拟环境 .venv ..."
  python3 -m venv .venv
fi

source .venv/bin/activate

if [ ! -f ".venv/.deps_installed" ]; then
  echo "[2/3] 正在安装依赖库..."
  python -m pip install --upgrade pip
  pip install -r requirements.txt
  echo "[3/3] 正在安装 Playwright Chromium 浏览器内核..."
  playwright install chromium
  touch .venv/.deps_installed
fi

echo "正在启动国家税务局发票自动查验工具..."
python main.py
