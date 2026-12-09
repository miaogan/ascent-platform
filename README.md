# Ascent

**Ascent** 是面向软件工程师的 AI 辅助职业成长平台。它把简历、目标岗位描述、面试
练习和学习计划组织为一个可追踪工作流，并由支持检索、Agent、工作流和隔离代码执行
的多租户 AI 平台支撑。

本仓库根目录是 Ascent 唯一的开发、发布和部署来源，合并了两个长期产品项目以及新
导入的数字人应用：

- `code-learning/` 是面向学习者的应用，负责简历解析、能力证据、面试与评估流程、
  报告、练习以及管理员产品体验。
- `nexus-flow/` 是 AI 平台，负责统一身份、网关、知识库、文档处理、检索与重排、
  Agent、工作流、沙箱执行、离线语音能力、计量和可观测性。
- `digital-human/` 是数字人应用，负责实时形象、采集、本地媒体传输、口型、唱歌、
  人格领域状态和本地语音工作流。融合模式下，其文本生成、嵌入、知识检索和长期
  记忆通过[集成契约](docs/digital-human-nexusflow-integration.md)调用 NexusFlow。

数字人内部按职责使用 `frontend/`、`backend/` 和 `docs/current|research|evidence/`；
顶层产品目录统一使用小写 `kebab-case`。数字人以浏览器 Web 产品形式提供，不包含
Electron 桌面发布链路或 Go 控制面。
入口与运行时目录见[数字人仓库导航](digital-human/README.md)。

Ascent 只支持融合运行时。学习者应用不会启动或降级到独立 Code Learning 栈、
本地 pgvector/FAISS/Milvus 索引、本地模型或本地长期记忆存储。完整失败契约见
[能力边界](docs/capability-boundary.md)。

导入的 `digital-human/` 快照包含 NexusFlow 融合适配器。旧本地适配器只用于显式
开发模式；融合开启时，绝不会在 NexusFlow 能力失败后提供降级。

不存在嵌套的 `ascent-platform` 检出。请从本仓库根目录运行文档命令；Code Learning
和 NexusFlow 的原始独立仓库仍作为归档来源。

## 能力与架构一览

> **一个共享 AI 底座，多个产品能力面。** NexusFlow 提供统一身份与权限、
> RAG/知识检索、记忆、共享语音、模型接入、工作流和审计等共用能力，支撑
> Code Learning、Digital Human 与 NexusFlow 企业 AI 控制面。

![Ascent 由 Code Learning、Digital Human、NexusFlow 和一个共享 AI 底座组成](docs/assets/ascent-capability-showcase/ascent-platform-overview.gif)

*Ascent 一屏看懂：产品卡片使用真实页面截帧，底座关系使用能力示意。*

<details>
<summary><strong>展开 4 张产品能力 GIF</strong></summary>

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/ascent-capability-showcase.md"><img src="docs/assets/ascent-capability-showcase/digital-human-interaction.gif" alt="Digital Human 从一句弹幕到形象反馈的能力链路" width="100%" loading="lazy"></a><br>
      <strong>Digital Human · 数字人交互</strong><br>
      从一句弹幕到完整形象反馈：人格选择、语音输入、ASR、检索、回复与 TTS、口型表情动作。
    </td>
    <td width="50%" valign="top">
      <a href="docs/ascent-capability-showcase.md"><img src="docs/assets/ascent-capability-showcase/code-learning-ai-learning.gif" alt="Code Learning 从简历到能力证据、面试与练习的闭环" width="100%" loading="lazy"></a><br>
      <strong>Code Learning · 能力证据闭环</strong><br>
      简历解析、画像与证据、对岗面试与报告、练习沙箱与补强教练。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/ascent-capability-showcase.md"><img src="docs/assets/ascent-capability-showcase/nexusflow-enterprise-ai-foundation.gif" alt="NexusFlow 的身份权限、工作流、RAG、记忆和审计链路" width="100%" loading="lazy"></a><br>
      <strong>NexusFlow · 企业 AI 底座</strong><br>
      统一身份与授权、工作流编排、混合检索、带来源回答和审计追踪。
    </td>
    <td width="50%" valign="top">
      <a href="docs/ascent-capability-showcase.md"><img src="docs/assets/ascent-capability-showcase/ascent-shared-voice-foundation.gif" alt="Ascent 共享语音从参考音到产品复用和审计的能力链路" width="100%" loading="lazy"></a><br>
      <strong>Ascent · 共享语音底座</strong><br>
      参考音、声线 Profile、模型版本、产品授权、跨产品复用与审计。
    </td>
  </tr>
</table>

</details>

完整能力链路、素材来源与使用边界见[能力展示详解](docs/ascent-capability-showcase.md)；
统一身份与权限、RAG/知识检索、记忆、共享语音、模型接入和审计共同构成上述产品面
的共用底座。运行时组件关系见后文[架构](#架构)。

这些 GIF 由真实页面截帧与明确标注的能力示意组成，不是同一时点采集的端到端运行
录屏；未展示实际模型生成、检索、ASR/TTS、训练或播放成功的环节，不作为已经执行
的证据。可运行范围以[能力边界](docs/capability-boundary.md)和[测试](docs/testing.md)
为准。

## 当前成熟度

这是已经在本地验证的公开预览，不代表具备生产规模就绪能力。

已在组合栈上端到端执行以下闭环：

1. 通过 NexusFlow RS256/JWKS 身份服务登录。
2. 上传并解析简历。
3. 接收 `task.completed` Webhook，并幂等持久化状态。
4. 检索有依据的证据并使用 RAG 问答。
5. 运行沙箱代码操作和 Leap 工作流。
6. 打开学习者控制台和内嵌管理控制台。
7. 验证 NexusFlow/Qdrant/模型依赖缺失时返回 `CAPABILITY_UNAVAILABLE`，且不进入
   本地降级。

本地多副本夹具还验证了跨副本登录和令牌失效、Redis 失败关闭、共享租户/API Key
限流、并发 schema 初始化、重复任务投递、滚动替换，以及通过单一入口运行相同业务
E2E 路径。

### 已在本地验证

- RS256 access/refresh 令牌、仅公开校验密钥、Key ID 和轮换。
- 登出、改密、管理员重置或账号停用后的即时失效。
- PostgreSQL 为权威存储；融合/高可用模式禁用 SQLite 降级。
- Redis 撤销与限流；Redis 不可用时受保护请求返回 `503`，而不是绕过校验。
- 幂等文档处理、Broker 重试、死信处理和单调任务状态。
- 本地高可用覆盖层中，网关、学习者后端/前端、认证、用户、查询和处理 Worker
  各有两个副本。
- 离线 ASR/TTS 资产流、严格不可用错误、原生工作流节点和能力级计费/审计记录。
  ERIS-18 还验证了本地 Kokoro WAV 经原生 `tts -> asr` 工作流进入 CUDA 上的
  faster-whisper `large-v3-turbo`；配置与限制见
  [本地语音](nexus-flow/docs/local-faster-whisper-asr.md)。
- 共享语音档案、同意与产品授权、版本化模型产物、训练任务、跨产品推理与审计，见
  [共享语音底座](nexus-flow/docs/shared-voice-foundation.md)。
- 当前测试证据汇总在[测试](docs/testing.md)。

### 尚未完成生产验证

- 高并发、多租户容量或线性横向扩展。
- 真实外部模型吞吐、成本、延迟和配额行为。
- PostgreSQL、Redis、RabbitMQ、Qdrant 或对象存储高可用。
- 公共 DNS、TLS 终止、生产 `CORS_ORIGINS`、WAF 和密钥管理器集成。
- 服务令牌代表学习者执行沙箱或工作流调用时的委托用户归因。

[容量](docs/capacity.md)中的数字来自本地 Docker Desktop 机器。模拟或本地模型以及
合成评估数据不构成生产容量承诺。

## 架构

```mermaid
flowchart LR
  User[Learner / administrator] --> Web[Code Learning web]
  Web --> Backend[Code Learning backend]
  Web --> Gateway[NexusFlow Gateway]
  Backend --> Gateway
  Gateway --> Auth[Auth Service]
  Gateway --> UserSvc[User Service]
  Gateway --> Query[Query Service]
  Gateway --> Workflow[Workflow Engine]
  Gateway --> Sandbox[Sandbox Execution]
  Gateway --> Speech[Speech Service]
  Gateway --> Ingest[Ingestion Service]
  Ingest --> MQ[(RabbitMQ)]
  MQ --> Worker[Processing Worker]
  Worker --> Llama[LlamaIndex Service]
  Query --> Llama
  Query --> Qdrant[(Qdrant)]
  Gateway --> AgentHub[Agent Hub]
  Backend --> PG[(Shared PostgreSQL)]
  Auth --> PG
  Gateway --> Redis[(Redis)]
  Worker --> Object[(Object storage)]
  Speech --> Object
  Speech --> Model[ASR / TTS provider]
  Human[digital-human Web browser] --> HumanAPI[Digital Human FastAPI]
  HumanAPI --> Gateway
  HumanAPI --> Media[Local ASR / TTS / avatar / singing]
```

组件边界、信任边界和目标部署形态见[架构](docs/architecture.md)。

## 仓库布局

```text
.
├── code-learning/          学习者产品、API、Web UI、测试和 Compose 覆盖层
├── nexus-flow/              AI 平台、Go 服务、Python AI 服务和控制台
├── digital-human/         数字人 Web 前端、FastAPI 后端、分层文档和媒体服务
├── deploy/                 Ascent 级本地 Compose 覆盖层和发布资产
├── docs/                   权威公开架构、部署、高可用和证据
└── scripts/                初始化、生命周期、文档和公开树检查
```

常用入口：

- `code-learning/backend/` — FastAPI 学习者后端
- `code-learning/frontend/` — React 学习者 UI
- `nexus-flow/backend/` — Go 网关和平台服务
- `nexus-flow/services/` — LlamaIndex 和 Agent Hub 服务
- `nexus-flow/web/` — React 平台控制台
- `digital-human/backend/` — Python 对话、形象、媒体和 API 服务
- `digital-human/frontend/` — React + Vite 浏览器数字人客户端
- `digital-human/docs/current/` — 当前接口、运行、权限和用户说明

## 快速开始：本地单节点栈

### 一键部署（Linux / macOS / Windows）

```bash
python scripts/quickstart.py --check       # 只检查前置条件
python scripts/quickstart.py --prebuilt    # 推荐：拉取预构建镜像，首次约 3–5 分钟
python scripts/quickstart.py               # 从源码构建，首次约 20–30 分钟
```

默认 `demo` 模式会启动本地 `BAAI/bge-m3` 与重排 profile，等待 Web/Gateway
健康检查，执行数据库初始化、幂等演示数据导入，并运行上传解析、vector/BM25、
混合检索、引用、长期记忆、租户隔离和 `503 CAPABILITY_UNAVAILABLE` 自检：

```bash
python scripts/quickstart.py --mode smoke   # 只启动并验证服务健康
python scripts/quickstart.py --mode demo    # 默认：加载并验证完整 RAG 演示
python scripts/quickstart.py --mode eval    # 再跑 120 条、四组检索评测
```

完整 Web 演示路径、数据 manifest、模型许可、重置命令和已知限制见
[RAG 一键演示与验收](nexus-flow/docs/rag-demo-acceptance.md)。
当前自研检索指标与 RAGAS 目标闭环的边界见
[RAGAS 完整闭环](nexus-flow/docs/rag-evaluation-closed-loop.md)；提示词版本、
发布、trace 与回滚设计见
[全链路提示词治理](nexus-flow/docs/prompt-governance.md)。

该脚本是 `setup-local.ps1` 与 `local.ps1` 的跨平台等价物：生成强随机密钥、不覆盖
已有配置、不打印密钥值。其他动作：`--status`、`--down`、`--clean`、`--no-wait`。

`--prebuilt` 拉取 15 个预构建镜像，跳过本地构建。镜像默认来自 GitHub Container
Registry 的仓库级路径 `ghcr.io/miaogan/ascent-platform/*`（公开可匿名拉取，存储与
流量免费、无匿名限流），可用 `--registry` / `--namespace` / `--tag` 切换来源：

```bash
python scripts/quickstart.py --prebuilt                              # ghcr.io/miaogan/ascent-platform/*:latest
python scripts/quickstart.py --prebuilt --registry dockerhub         # miaogan/*:latest（Docker Hub）
python scripts/quickstart.py --prebuilt --registry registry.example.com:5000 --namespace team
```

不经过脚本、直接用 compose 时，用 `ASCENT_IMAGE_PREFIX`（注册表 + 命名空间 [+ 仓库名]，
不要带结尾斜杠）指定来源，例如 `ASCENT_IMAGE_PREFIX=miaogan` 走 Docker Hub。

发布镜像分两步，顺序不能颠倒：

1. 先跑一次 `.github/workflows/publish-images.yml`（Actions 手动触发），用
   `GITHUB_TOKEN` 建立包——只有这样包才会**自动关联仓库并默认公开**。命令行推送的包
   默认 private 且不关联仓库，而包可见性没有 API 可改（只能网页手工改，且改公开不可逆）。
2. 再用 `python scripts/push-images.py --namespace miaogan --registry ghcr
   --repo-path ascent-platform` 把真实镜像推到同一路径，覆盖占位镜像。

### 分步执行（Windows PowerShell）

前置条件：使用 Linux 容器引擎的 Docker Desktop、Windows PowerShell 5.1 或
PowerShell 7、Python 3（需已安装 `cryptography` 包，用于生成 RS256 密钥：
`pip install cryptography`），以及至少 6 GiB 可用内存。启用本地嵌入/重排或完整
可观测性配置时，组合栈需要更多内存。

首次启动会在容器内从 PyPI 拉取依赖并构建 15 个镜像，耗时约 20–30 分钟；镜像缓存
命中后重启会快很多。19 个容器全部就绪通常需要 16 GiB 级别的 Docker 内存分配，
6 GiB 仅够启动最小依赖集。

在仓库根目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/setup-local.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action up
```

初始化命令只创建被忽略的本地文件：

- `nexus-flow/deploy/.env`
- `nexus-flow/deploy/secrets/jwt_public_keys.json`
- `nexus-flow/deploy/secrets/jwt_signing_key.pem`
- `code-learning/backend/.env.fusion`

它会生成强本地密码和密钥，不覆盖已有配置，也不打印密钥值。从
`nexus-flow/deploy/.env` 读取生成的初始管理员密码。

打开 <http://127.0.0.1:8080>。默认种子用户名为 `admin`；首次登录后修改生成的
密码。学习者 API 位于 `/api` 后，平台 API 位于 `/admin/engine/api/v1` 后——学习者
入口只代理 `/api/`，入口根路径的 `/v1/*` 会回落到前端页面，不是平台 API。

检查栈状态：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action status
Invoke-WebRequest http://127.0.0.1:8080/health
```

停止并保留数据：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action down
```

删除本地栈及其命名卷：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action clean
```

`clean` 会破坏本地数据，但不会影响已有高可用项目。

## 多副本高可用验证

仓库内高可用夹具启动独立项目，不会触碰单节点栈：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./code-learning/scripts/ha/local_ha.ps1 -Action up -Replicas 2
powershell -NoProfile -ExecutionPolicy Bypass -File ./code-learning/scripts/ha/local_ha.ps1 -Action verify -Replicas 2
powershell -NoProfile -ExecutionPolicy Bypass -File ./code-learning/scripts/ha/local_ha.ps1 -Action down
```

高可用入口为 <http://127.0.0.1:18080>。拓扑、故障演练、容量重跑、已知限制和清理
行为见[部署](docs/deployment.md)和[高可用验证](docs/ha.md)。

## 配置

重要配置分组：

- 身份：`JWT_ACTIVE_KID`、公钥与签名密钥路径、`SEED_ADMIN_PASSWORD`。
- 数据：`POSTGRES_PASSWORD`、`DATABASE_URL`、`REDIS_URL`、
  `TOKEN_BLACKLIST_DRIVER=redis`.
- 消息：`QUEUE_DRIVER=rabbitmq`、RabbitMQ 连接配置、重试和 DLQ 策略。
- Webhook：`WEBHOOK_EVENTS_TOKEN`、`WEBHOOK_ENCRYPTION_KEY`，以及学习者后端中匹配
  的 `NEXUSFLOW_WEBHOOK_SECRET`。
- 检索：Qdrant、嵌入、重排和可选模型提供方凭据。
- 公开部署：`CORS_ORIGINS`、`COOKIE_SECURE=true`、TLS 和非默认管理员密码。

配置模板：

- `nexus-flow/.env.example`
- `nexus-flow/.env.production.example`
- `code-learning/backend/.env.example`
- `code-learning/backend/.env.production.example`
- `code-learning/docker.env.example`

真实密钥、生成密钥、本地数据库、上传文档、日志和构建输出均被忽略。发布或部署前
阅读[安全](docs/security.md)。

## 测试与静态检查

公开树与根文档检查：

```powershell
python ./scripts/check-public.py
python ./scripts/check-docs.py
python ./scripts/check-naming.py
python ./scripts/check-naming-migration.py
```

Compose 渲染检查：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action config
```

子项目测试入口：

```powershell
cd code-learning/backend
python -m pytest -q
python -m ruff check app tests

cd ../../nexus-flow/backend
go test ./...
go vet ./...

cd ../web
npm ci
npm test
npm run build
```

本发布附带的本地证据不能替代在候选发布上重跑完整矩阵。参见[测试](docs/testing.md)。

## 故障排查

- **缺少必需 Compose 变量**：运行 `scripts/setup-local.ps1`，或在不打印密钥值的情况下
  检查生成的 `nexus-flow/deploy/.env`。
- **登录后返回 `401`**：核对公钥文件和活动 Key ID 是否匹配；生产中不得重新引入共享
  HS256 密钥。
- **受保护请求返回 `503`**：Redis 不可用或不健康。这是预期的失败关闭行为；恢复
  Redis 后重试。
- **登录看似成功但浏览器丢失会话**：生产模式要求 HTTPS 和
  `COOKIE_SECURE=true`；本地 HTTP 模式使用本地覆盖层和 `COOKIE_SECURE=false`。
- **端口已被占用**：停止冲突的本地栈，或通过相应 Compose 环境变量传入文档化的
  替代端口。
- **上传成功但未收到 Webhook 状态**：检查 Webhook 事件令牌、加密密钥、订阅密钥和
  `task.completed` 死信。

## 发布谱系

合并树基于 Code Learning、NexusFlow 和 Digital Human 三个产品根目录各自的归档
来源与导入基线，具体源仓库、分支、commit、路径范围和回滚契约见[发布](docs/release.md)。

单一根仓库包含两个项目的路径范围历史。公开历史在所有提交中排除内部任务目录、
Agent 指令、本地路径和仅内部使用的源文档。谱系检查、成对清单和回滚契约见
[发布](docs/release.md)。

`digital-human/` 快照导入时未带原 Git 历史，因为原历史可能包含受限媒体。过滤后的
源码基线、排除项和命名变更记录在
[导入来源](digital-human/docs/current/import-provenance.md)。

## 许可证与安全

第一方代码使用 MIT 许可证。第三方组件保留各自许可证；参见
[NOTICE](NOTICE) 和[许可](docs/licensing.md)。

请按 [SECURITY.md](SECURITY.md) 私下报告漏洞。贡献规则见
[CONTRIBUTING.md](CONTRIBUTING.md)，其中包含新文件和安全路径迁移的
[命名规范](docs/naming.md)。
