# 当前服务与接口边界

本页描述 Web-only 产品的当前运行边界，取代已删除的 Go/Python 跨语言服务注册表。
浏览器只依赖 HTTP、WebSocket、SSE 和静态资源协议，不依赖 Electron preload、IPC
或桌面安装包。

## 主链路

| 边界 | 当前实现 | 入口与协议 | 说明 |
| --- | --- | --- | --- |
| 浏览器客户端 | `frontend/`，React + Vite | HTTP / HTTPS | 页面、表单、文件上传下载、录音、Live2D/WebGL |
| 实时通道 | FastAPI WebSocket / SSE | WS / WSS / SSE | `/ws/chat`、`/ws/drive`、`/ws/room` 和流式响应 |
| 主后端 | `backend/services/api/main.py` | HTTP / WS，默认 `127.0.0.1:8766` | 对话、人格、记忆、权限、审计和媒体 API |
| 共享 AI 底座 | NexusFlow 融合适配器 | HTTPS | 文本、嵌入、检索、长期记忆、Trace 和审计 |
| 本地媒体 | Python 编码器/服务 | 进程内或既有本地协议 | ASR、TTS、口型、形象、唱歌和虚拟设备 |

开发环境由 Vite 代理 `/api`、`/ws` 和 `/tts`。生产 Web 由同源 Web 服务器托管
`frontend/dist/`，并把上述路径反向代理到 FastAPI 或媒体服务。FastAPI 默认拒绝
非回环监听；公网部署必须在前面增加 TLS、认证、限流和访问日志。

## 保留的浏览器能力

- 文件上传和下载继续走仓库现有 HTTP 接口，不依赖桌面文件选择器。
- 录音使用浏览器媒体接口，音频随既有 HTTP/WebSocket 契约发送。
- WebSocket、SSE、本地会话存储、Live2D/WebGL 和无障碍行为继续由标准 Web 技术提供。
- 受限模型和媒体仍放在被忽略的运行时目录；缺失时显示明确不可用状态。

## 端口

| 端口 | 归属 | 是否主链路 |
| --- | --- | --- |
| `5173+` | Vite 开发服务器 | 是，仅开发 |
| `4173` | Vite 预览服务器 | 可选，仅生产静态构建预览 |
| `8766+` | FastAPI 主后端 | 是 |
| `8765` | 保留的 Python 本地诊断入口 | 否，不由 `start-dev` 启动 |
| `9881` | 可选本地 TTS 服务 | 按配置启用 |

Go `ldtflow`、`ldt/orchestrator`、跨语言 JSON-Lines 控制通道和桌面静态代理均已
移除。Git 历史保留追溯记录，不再作为当前运行能力。

## 验证

```powershell
cd digital-human/backend
python -m pytest tests -q
python -m services.api.main --dry-run

cd ../frontend
npm test
npm run lint
npm run typecheck
npm run build
```

静态构建、自动化测试和真实端到端验证应分别记录；没有运行 GPU 模型或完整后端时，
不得把静态检查写成端到端通过。
