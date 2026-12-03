#!/usr/bin/env bash
# LDT 数字人 · 停止前后端开发服务（Linux / macOS / Git Bash）
#
#   用法：bash stop-dev.sh
#
# 只杀开发服务（uvicorn / vite），不动 PostgreSQL 容器——
# 容器里是持久化数据，重启服务不需要连它一起停。

set -uo pipefail

log() { echo "[stop-dev] $*"; }

log "停止后端 API (uvicorn)..."
pkill -f "uvicorn services.api.main:app" 2>/dev/null && log "  已停" || log "  未在运行"

log "停止前端 dev (vite)..."
pkill -f "vite" 2>/dev/null && log "  已停" || log "  未在运行"

log "完成。PostgreSQL 容器仍在运行（如需停止：docker stop ldt-postgres）"
