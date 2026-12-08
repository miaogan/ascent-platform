# 部署

本仓库支持一种架构下的两种本地拓扑：

1. **本地单节点**：每个服务运行一个应用实例，用于在
   `http://127.0.0.1:8080` 完成开发和验收。
2. **本地多副本高可用夹具**：选定应用服务运行两个副本，一个边缘入口，并使用
   同一组共享数据存储，入口为 `http://127.0.0.1:18080`。

两种模式都不是生产部署配方。生产环境必须增加 TLS、域名与 CORS 策略、密钥管理、
托管数据服务、资源限制、备份恢复演练，并使用目标模型栈完成容量测试。

两种拓扑均为融合模式：NexusFlow 负责身份、检索、嵌入、模型、工作流、沙箱执行和
长期记忆。仅运行学习者后端的 Compose 栈不是受支持模式，参见
[能力边界](capability-boundary.md)。

## 前置条件

- 使用 Linux 容器的 Docker Desktop。
- Windows PowerShell 5.1 或 PowerShell 7。
- Python 3，用于本地密钥生成和验证辅助脚本。
- 组合栈至少需要 6 GiB 可用内存；启用本地嵌入、重排或可观测性时需要更多。
- 回环地址可使用 `8080`；高可用模式还需 `18080`。

## 首次本地启动

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/setup-local.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action up
```

逐步展开、实际输出、验收实测和页面截图见
[本地单节点部署走查](local-deployment-walkthrough.md)。

初始化脚本创建被 Git 忽略的本机配置：

| 文件 | 用途 |
| --- | --- |
| `nexus-flow/deploy/.env` | Compose 变量替换和初始本地凭据 |
| `nexus-flow/deploy/secrets/jwt_signing_key.pem` | Auth Service 私钥 |
| `nexus-flow/deploy/secrets/jwt_public_keys.json` | 公开校验密钥 |
| `code-learning/backend/.env` | 与本地夹具共享的 Webhook 密钥 |
| `code-learning/backend/.env.fusion` | 共享 PostgreSQL/Redis 与融合开关 |

初始化命令具备幂等性，不覆盖已有值。需要重新生成配置时，应先有意移走本地文件，
再重新运行命令。

从 `nexus-flow/deploy/.env` 读取生成的初始管理员密码。用户名为 `admin`，首次登录
后必须修改密码。

## 健康检查与验收

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action status
Invoke-WebRequest http://127.0.0.1:8080/health
```

最低检查项：

1. `/health` 返回 HTTP `200`。
2. Web 入口能够成功登录。
3. `/api/me` 与 `/admin/engine/api/v1/me` 返回同一身份。学习者入口只把 `/api/`
   代理到后端，入口根路径的 `/v1/me` 会回落到前端页面，不是平台 API。
4. 上传小型文本或 Markdown 文档后任务达到 `COMPLETED`。
5. RAG 搜索和问答返回有依据的结果。
6. 沙箱中的 Python 能执行简单表达式。
7. 内置空操作工作流能够完成。
8. 管理员可以访问 `/admin/engine/`。

一次真实执行的完整命令、输出、验收结果和页面截图见
[本地单节点部署走查](local-deployment-walkthrough.md)。

## 停止、清理与查看日志

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action down
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action status
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action config
```

`down` 保留命名卷。若要删除本地卷和数据：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action clean
```

查看受影响服务的 Docker Compose 日志：

```powershell
docker compose -f nexus-flow/deploy/docker-compose.yml --env-file nexus-flow/deploy/.env logs -f gateway
docker compose -f code-learning/docker-compose.yml -f code-learning/docker-compose.fusion.yml -f deploy/compose.local.yml --env-file nexus-flow/deploy/.env --project-name ascent-single logs -f backend
```

## 配置归属

### NexusFlow

- `JWT_ACTIVE_KID`
- `JWT_PUBLIC_KEYS_HOST_FILE`
- `JWT_SIGNING_KEY_HOST_FILE`
- `POSTGRES_PASSWORD`
- `SEED_ADMIN_PASSWORD`
- `AGENT_HUB_ADMIN_TOKEN`
- `WEBHOOK_EVENTS_TOKEN`
- `WEBHOOK_ENCRYPTION_KEY`
- 可选的模型、嵌入、重排、对象存储和可观测性凭据

私钥只挂载到 `auth-service`。网关和业务服务只接收公钥 JSON。

### code_learning

- `DATABASE_URL`
- `REDIS_URL`
- `NEXUSFLOW_BASE_URL`
- `NEXUSFLOW_SERVICE_TOKEN`
- `NEXUSFLOW_WEBHOOK_SECRET`
- `JWT_PUBLIC_KEYS_FILE`
- `CORS_ORIGINS`
- `COOKIE_SECURE`
- `SECRET_KEY` for non-JWT local state
- `NEXUSFLOW_AI_MODEL`，以及只包含公钥的 JWKS 挂载

融合覆盖层强制使用 JWT 模式，设置 `DB_MODE=postgres`，禁用 SQLite 降级和重复的
本地索引填充，设置 `VECTOR_MODE=nexusflow`，并把后端接入共享 NexusFlow 网络。
NexusFlow 以 `MEMORY_STRICT=true` 运行记忆 Agent，因此长期记忆使用已配置的 LLM、
嵌入端点、PostgreSQL 和 Qdrant，不回退到词法或 pgvector。

### 数字人 / Digital Human（`digital-human/`）

- `NEXUSFLOW_JWT` or `NEXUSFLOW_API_KEY`
- `NEXUSFLOW_TENANT_ID`
- `NEXUSFLOW_ACCOUNT_ID`
- `nexusflow.base_url` or `nexusflow.container_base_url`
- `nexusflow.chat_model`, `nexusflow.embedding_model`,
  `nexusflow.knowledge_base_id`

被 Git 忽略的 `digital-human/backend/configs/default.yaml` 通过
`nexusflow.enabled: true` 启用融合模式。启动 API 前，在
`digital-human/backend` 中运行
`python scripts/check_nexusflow.py --config configs/default.yaml`。该模式下，
应用健康端点分别报告“已配置、可达、已认证、就绪”。平台故障返回 HTTP `503` 和
`CAPABILITY_UNAVAILABLE`；ASR/TTS、形象和唱歌仍由本地独立提供。

LlamaIndex 把严格检索作为代码级不变量。不存在能够恢复应用侧 BM25、共现图或
仅 RRF 行为的运行时环境开关。缺少稀疏配套、嵌入/重排调用失败或图模型失败均返回
`503`。只有同时启用 `QUERY_GRAPH_ROUTE_ENABLED=true` 并配置可工作的
LightRAG/LLM 后端时，可选图路由才注册。

## 单节点与多副本对比

| 属性 | 本地单节点 | 本地高可用夹具 |
| --- | --- | --- |
| 入口 | `127.0.0.1:8080` | `127.0.0.1:18080` |
| Gateway / auth / user / query | 各 1 个 | 各 2 个 |
| 学习者后端/前端 | 各 1 个 | 各 2 个 |
| 处理 Worker | 1 个 | 2 个 |
| 路由 | 普通 Compose 服务名 | Nginx 边缘加 DNS 轮询 |
| 会话粘性 | 不需要 | 无 |
| 共享限流 | Redis | Redis 原子桶 |
| Redis 中断 | 需要认证事实时失败关闭 | 已显式演练：失败关闭 |
| 目标用途 | 开发和功能验收 | 本地正确性与故障回归 |

## 升级与回滚

1. 记录两个组件的提交和镜像摘要。
2. 备份 PostgreSQL 并验证恢复流程。
3. 使用 `config --quiet` 渲染两种 Compose 拓扑。
4. 启动数据服务并等待健康。
5. 应用幂等 schema 迁移；应用回滚时绝不能删除身份、审计或任务表。
6. API 契约变化时先部署平台，再部署学习者后端。
7. 运行登录、`/api/me`、上传、Webhook、检索、问答、沙箱、工作流和控制台冒烟
   检查。
8. 如需回滚，先切换应用镜像，保留当前数据库，并继续启用 RS256/公钥校验。不得
   退回共享 HS256 密钥。

成对检查表见[发布](release.md)，故障专项验收见[高可用验证](ha.md)。
