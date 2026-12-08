#!/usr/bin/env bash
# 模型/资源一键拉取入口（兼容旧命令：bash scripts/download_models.sh）
#
# 实际逻辑在 scripts/fetch_resources.py：只自动下载可自由分发的开源权重，
# 受限权重（inswapper_128 / Wav2Lip）与需自训练的 self.pth 只打印获取说明。
#
# 常用：
#   bash scripts/download_models.sh --list          # 看清单，不联网
#   bash scripts/download_models.sh                 # 拉取全部可自动获取项
#   bash scripts/download_models.sh --mirror        # 走 hf-mirror.com 国内镜像
#   bash scripts/download_models.sh --only face,voice
#   bash scripts/download_models.sh --install-deps  # 缺 huggingface_hub 时自动安装
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec python "$ROOT/scripts/fetch_resources.py" "$@"
