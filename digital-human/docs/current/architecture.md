# 当前架构摘要

`digital-human/` 是 Web-only 数字人产品。浏览器客户端、FastAPI 后端和 NexusFlow
共享 AI 底座是三条真实边界；项目不再包含 Electron 桌面壳或 Go `control-plane/`
实验链。

## 运行边界

```text
浏览器（React + Vite）
        │ HTTPS / WSS 或本地 HTTP / WS
        ▼
FastAPI 主后端（默认 127.0.0.1:8766）
        ├─ 对话、人格、记忆、权限、审计和上传/下载 API
        ├─ WebSocket / SSE 实时驱动与流式响应
        ├─ ASR / TTS / 口型 / 形象 / 唱歌媒体适配器
        └─ NexusFlow 融合适配器
```

开发时 Vite 代理 `/api`、`/ws` 和 `/tts`。生产环境由同源静态 Web 服务器或反向
代理托管 `frontend/dist/` 并转发这些路径。FastAPI 默认只监听回环地址；对外提供
Web 服务时必须在前面部署带认证、TLS 和限流的反向代理，不能把本地媒体 API 直接
暴露到公网。

## 模块职责

| 路径 | 职责 | 默认入口 |
| --- | --- | --- |
| `frontend/` | React 浏览器页面、HTTP/WebSocket 客户端、Live2D/VRM 和前端测试 | `npm run dev` |
| `backend/` | FastAPI 主后端、领域逻辑、本地媒体服务、配置和测试 | `python -m services.api.main` |
| `scripts/` | 前后端本地开发启停 | `start-dev.*` / `stop-dev.*` |
| `initdb/` | PostgreSQL 初始化 schema 快照 | Docker Compose volume |

`backend/services/api` 是浏览器访问的业务 API。`backend/services/control` 是保留的
Python 本地诊断入口，可选绑定 `127.0.0.1:8765`，不参与 `start-dev`；项目没有 Go
服务再占用该端口。桌面安装、客户端更新和 Electron IPC 均不再是运行入口。

## 数据与能力边界

- 实时采集、对话、人格领域状态、ASR、TTS、口型、形象和唱歌适配器位于主后端。
- 浏览器负责文件交互、录音、页面渲染、WebSocket/SSE 消费和显式能力降级提示。
- 启用 NexusFlow 融合模式时，文本生成、嵌入、知识检索和长期记忆交由 NexusFlow；
  平台不可用返回结构化 `CAPABILITY_UNAVAILABLE`，不静默切换为另一套平台能力。
- 本地模型、人物肖像、声音参考、数据库、日志和生成媒体属于运行时数据，不得与
  源码目录混淆，也不得提交到公开树。完整规则见[运行时数据目录](runtime-data.md)。
- 历史调研中的目标硬件、容量和“已完成”判断保留原始日期；当前能力以代码、当前
  文档和可复跑测试为准。

## 启动顺序

```powershell
.\digital-human\scripts\start-dev.bat
```

```bash
bash digital-human/scripts/start-dev.sh
```

脚本确保本地配置存在，启动 PostgreSQL Compose、FastAPI 后端和 Vite 浏览器开发
服务。生产或调试环境的手工命令见[用户指南](user-guide.md)。
