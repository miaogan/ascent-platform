# 当前架构摘要

本页描述 `digital-human/` 当前可执行结构，用于替代历史架构文档中的旧目录图。
机器可读服务注册表仍以 [`contracts/services.json`](../../backend/contracts/services.json)
为唯一事实源；接口与 RBAC 细节分别见[服务契约](service-contracts.md)和
[权限矩阵](rbac-matrix.md)。

## 运行边界

```text
React + Electron 前端
        │ HTTP / WebSocket
        ▼
FastAPI 主后端（默认 127.0.0.1:8766）
        ├─ 对话、人格、记忆、权限和本地 API
        ├─ ASR / TTS / 口型 / 形象 / 唱歌媒体适配器
        └─ 显式开发模式或 NexusFlow 融合适配器

Go control-plane（独立实验模块，默认 127.0.0.1:8765）
        ├─ 编排 Python 运行时宿主
        ├─ 校验跨语言服务契约
        └─ 不由 scripts/start-dev.* 自动启动
```

## 模块职责

| 路径 | 职责 | 默认入口 |
| --- | --- | --- |
| `frontend/` | React 页面、Electron 外壳、Live2D/VRM 客户端和前端测试 | `npm run dev` |
| `backend/` | FastAPI 主后端、领域库、媒体服务、配置与契约测试 | `python -m services.api.main` |
| `control-plane/` | 独立 Go `ldtflow` 编排/控制面实验链 | `go run ./cmd/ldtflow` |
| `scripts/` | 前后端本地启停入口 | `start-dev.*` / `stop-dev.*` |
| `initdb/` | PostgreSQL 初始化 schema 快照 | Docker Compose volume |

`backend/services/api` 是桌面端默认访问的业务 API。`control-plane` 是另一套独立
模块，用于验证 Go 控制面和 Python 运行时宿主的边界，不应由它的存在推断
`start-dev` 会启动 Go 服务。

## 数据与能力边界

- 实时采集、对话、人格领域状态、ASR、TTS、口型、形象和唱歌适配器位于主后端。
- 当 NexusFlow 融合模式启用时，文本生成、嵌入、知识检索和长期记忆交给 NexusFlow；
  平台不可用返回结构化 `CAPABILITY_UNAVAILABLE`，不静默切换为本地能力。
- 本地模型、人物肖像、声音参考、数据库、日志和生成媒体均属于运行时数据，不能
  与源码目录混淆，也不能提交到公开树。完整规则见[运行时数据目录](runtime-data.md)。
- 历史调研中的目标硬件、容量和“已完成”判断保留其原始日期；当前能力以代码、
  当前契约和可复跑测试为准。

## 启动顺序

```powershell
# 仓库根目录
.\digital-human\scripts\start-dev.bat
```

```bash
# 仓库根目录
bash digital-human/scripts/start-dev.sh
```

脚本先确保本地配置存在，再启动 PostgreSQL Compose、FastAPI 后端和前端 dev
服务。生产或调试环境的手工命令见[用户指南](user-guide.md)。
