#!/usr/bin/env bash
# 数字人 · 一键启动前后端（Linux / macOS / Git Bash）
#
#   用法：bash start-dev.sh
#   停止：Ctrl+C（会连带关闭两个服务）
#
# 服务：
#   后端 API      http://127.0.0.1:8766
#   前端 dev      http://localhost:5173   （/api 与 /ws 代理到 8766）

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
BACKEND_DIR="$ROOT/backend"
FRONTEND_DIR="$ROOT/frontend"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[0;33m'; NC='\033[0m'
log()  { echo -e "${GREEN}[start-dev]${NC} $*"; }
warn() { echo -e "${YELLOW}[start-dev]${NC} $*"; }
die()  { echo -e "${RED}[start-dev]${NC} $*" >&2; exit 1; }

[ -d "$BACKEND_DIR" ]  || die "找不到后端目录：$BACKEND_DIR"
[ -d "$FRONTEND_DIR" ] || die "找不到前端目录：$FRONTEND_DIR"

# ---- 0) 配置兜底：default.yaml 含 key 不入库，干净 clone 只有 example ----
# 必须与 start-dev.bat 行为一致，否则 macOS/Linux 用户按 user-guide 启动会
# 在 libs/config.py 的 read_text() 上直接 FileNotFoundError。
if [ ! -f "$BACKEND_DIR/configs/default.yaml" ]; then
  if [ -f "$BACKEND_DIR/configs/default.example.yaml" ]; then
    cp "$BACKEND_DIR/configs/default.example.yaml" "$BACKEND_DIR/configs/default.yaml"
    log "未找到 configs/default.yaml，已由 default.example.yaml 生成（按需自行改）"
  else
    die "缺少 configs/default.yaml 且无 example 可复制"
  fi
fi

# ---- 1) 选 Python 解释器：需要一个同时具备 uvicorn + psycopg2 的环境 ----
# 通用解释器优先；机器特定路径兜底。已卸载的 conda 路径不再列为候选
# （它指向残壳，永远通不过下面的依赖检查，只是白白摆设）。
pick_python() {
  local candidates=(
    "python3" "python"
    "${LOCALAPPDATA:-}/Programs/Python/Python313/python.exe"
  )
  for py in "${candidates[@]}"; do
    command -v "$py" >/dev/null 2>&1 || [ -x "$py" ] || continue
    if "$py" -c "import uvicorn, psycopg2, yaml, numpy" >/dev/null 2>&1; then
      echo "$py"; return 0
    fi
  done
  return 1
}

PY="$(pick_python)" || die "没找到带 uvicorn+psycopg2 的 Python 环境（见 .ldt-python）"
log "使用解释器：$PY"

# ---- 2) PostgreSQL 容器 ----
if docker info >/dev/null 2>&1; then
  if [ -z "$(docker ps -q -f name=ldt-postgres)" ]; then
    log "启动 PostgreSQL 容器…"
    docker compose -f "$ROOT/docker-compose.yml" up -d
  else
    log "PostgreSQL 容器已在运行"
  fi
  # 等健康检查通过
  for _ in $(seq 1 30); do
    if [ "$(docker inspect -f '{{.State.Health.Status}}' ldt-postgres 2>/dev/null)" = "healthy" ]; then
      log "PostgreSQL 健康"
      break
    fi
    sleep 1
  done
else
  warn "Docker 不可用 —— 记忆将回退到 SQLite"
fi

# ---- 3) 启动后端 API ----
log "启动后端 API (127.0.0.1:8766)…"
( cd "$BACKEND_DIR" && exec "$PY" -m uvicorn services.api.main:app \
    --host 127.0.0.1 --port 8766 --log-level info ) &
BACKEND_PID=$!

# ---- 4) 启动前端 dev ----
log "启动前端 dev (localhost:5173)…"
( cd "$FRONTEND_DIR" && exec npm run dev ) &
FRONTEND_PID=$!

cleanup() {
  echo
  log "正在关闭服务…"
  kill "$BACKEND_PID" 2>/dev/null || true
  kill "$FRONTEND_PID" 2>/dev/null || true
  # 连带子进程（vite/uvicorn 可能起了 worker）
  pkill -P "$BACKEND_PID" 2>/dev/null || true
  pkill -P "$FRONTEND_PID" 2>/dev/null || true
  wait 2>/dev/null || true
  log "已停止"
}
trap cleanup EXIT INT TERM

# ---- 5) 探活 ----
log "等待服务就绪…"
ready=0
for i in $(seq 1 60); do
  if curl -sf -o /dev/null "http://127.0.0.1:8766/health"; then
    if curl -sf -o /dev/null "http://localhost:5173/"; then
      ready=1
      break
    fi
  fi
  sleep 1
done

if [ "$ready" = "1" ]; then
  log "=============================================="
  log "  后端 API  http://127.0.0.1:8766"
  log "  前端页面  http://localhost:5173"
  log "  按 Ctrl+C 停止"
  log "=============================================="
  echo
  echo "--- 健康检查 ---"
  curl -s "http://127.0.0.1:8766/health" | head -c 400
  echo
  echo
else
  warn "服务未在 60 秒内就绪，请检查上方日志"
fi

wait
