# 架构

Ascent 将学习者产品与可复用平台能力分离。两者一起部署，但依赖方向是明确的：
学习者产品调用平台 API，平台服务不导入学习者应用代码。

## 职责

### code_learning

- 学习者控制台和面向管理员的产品壳层；
- 简历上传、解析状态、带证据的能力画像、JD 对位、面试/评估流程、报告、学习计划
  和 Leap 档案；
- 在服务端调用 NexusFlow，完成检索、RAG 问答、沙箱、工作流、任务事件和统一身份
  校验；
- 在共享权威数据库中维护学习者产品的 PostgreSQL schema。

### NexusFlow

- API 网关、RS256 认证服务、用户/RBAC 服务、租户计量和 API Key；
- 知识库管理、入库、文档解析、处理 Worker 和 Webhook 分发；
- Qdrant 检索、稀疏/BM25 融合、重排、父级上下文扩展和 RAG；
- Agent Hub、工作流引擎、本地/远端沙箱适配器和管理控制台；
- 共享语音底座：租户范围内的参考资产、语音档案与授权、产品授权、模型版本、
  训练任务、离线推理、配额和只追加审计。参见
  [共享语音底座](../nexus-flow/docs/shared-voice-foundation.md)。

### 数字人 / Digital Human（`digital-human/`）

- 数字人 FastAPI 后端、React/Vite 浏览器客户端、实时形象驱动、采集和媒体同步；
- 本地口型、形象驱动、唱歌和实时交互流水线。声音克隆与 TTS 授权/推理调用
  NexusFlow 共享语音边界；本地 TTS 引擎只能随完整产品版本回滚，不再是当前语音
  控制面；
- 人格参考音与模型生命周期固定使用稳定共享 ID；产品只保留人格到
  Profile/版本/参考资产的映射，不再维护本地参考音目录、voice model 表或训练进程；
- 人格领域数据、关系状态、授权记录和 AIGC 标识；
- 导入基线仍包含集成前的模型与记忆适配器；ERIS-8 通过 NexusFlow 替换可移植 AI
  和记忆能力，同时把媒体与领域层保留在本地。

## 运行时拓扑

```mermaid
flowchart TB
  Browser[Browser] --> Front[code_learning frontend]
  Front --> Backend[code_learning backend]
  Front --> Admin[NexusFlow management console]
  Backend --> Gateway[NexusFlow Gateway]
  Gateway --> Auth[Auth Service]
  Gateway --> User[User Service]
  Gateway --> Query[Query Service]
  Gateway --> Workflow[Workflow Engine]
  Gateway --> Sandbox[Sandbox Execution]
  Gateway --> Ingest[Ingestion Service]
  Gateway --> Hub[Agent Hub]
  Gateway --> Speech[Speech Service]
  Speech --> VoiceDB[(Voice / Asset Metadata)]
  Speech --> Objects[(Objects / S3 / MinIO)]
  Speech --> VoiceWorkers[VoxCPM2 / CosyVoice / RVC workers]
  VoiceWorkers --> GPU[(GPU model runtime)]
  Ingest --> Rabbit[(RabbitMQ)]
  Rabbit --> Worker[Processing Worker]
  Worker --> Llama[LlamaIndex]
  Query --> Llama
  Llama --> Qdrant[(Qdrant)]
  Backend --> PG[(PostgreSQL)]
  Auth --> PG
  Gateway --> Redis[(Redis)]
  Worker --> Objects
  Human[Digital-human client] --> HumanAPI[digital-human API]
  HumanAPI --> Gateway
  HumanAPI --> Media[Local media pipeline]
  LearnerTTS[code_learning TTS batch] --> Gateway
```

单节点配置为每个应用服务运行一个实例。本地高可用配置增加 Nginx 边缘，并把
网关、学习者后端/前端、认证、用户、查询和处理 Worker 各运行两个副本。本地夹具
中的 PostgreSQL、Redis、RabbitMQ、Qdrant 和对象存储仍为单实例。

## 身份信任边界

1. 只有 Auth Service 持有 RSA 签名私钥。
2. 所有校验方只接收 `jwt_public_keys.json`。
3. 令牌携带 `kid`；轮换时可以先发布新公钥，再切换活动签名密钥。
4. 登出、改密、重置、停用和刷新令牌重放均查询共享撤销状态。
5. 无法读取撤销状态或必要认证事实时，受保护请求返回 `503`。

生产配置拒绝共享密钥 HS256 模式。RSA 私钥绝不能挂载到网关、学习者后端或其他
非认证服务。

## 数据边界

融合与高可用模式使用 PostgreSQL 作为唯一权威应用存储。`code_learning` 的 SQLite
降级被禁用，因为第二份可变副本会与平台数据库产生分歧。Qdrant 保存检索向量，
PostgreSQL 保存身份、学习者数据、工作流事实、任务状态和审计元数据。

上传文档和解析产物属于数据平面对象，不是源码产物，绝不能提交到仓库。公开仓库
只包含合成示例数据以及自建或明确署名的题库数据。

## 失败语义

| 依赖故障 | 预期行为 |
| --- | --- |
| Redis 不可用 | 受保护认证、撤销和共享限流请求以 `503` 失败关闭；恢复后不接纳无法验证的状态。 |
| PostgreSQL 不可用 | 依赖持久事实的请求失败；融合路径不会静默切换到 SQLite。 |
| RabbitMQ 延迟或不可用 | 生产侧行为有界；失败任务重试到上限后进入 DLQ。 |
| 重复任务事件 | 共享幂等键和单调终态防止重复索引和状态回退。 |
| 应用副本终止 | 边缘重试其他健康副本；运行时支持时，就绪状态会把终止中的副本移出新流量。 |
| NexusFlow、LlamaIndex、Qdrant 或模型服务不可用 | 受影响的学习者能力返回 `503 CAPABILITY_UNAVAILABLE`；不使用本地向量库、本地模型或空结果降级。 |
| 长期记忆服务不可用 | 记忆读写删除显式失败；学习者记忆绝不会静默复制到本地存储。 |

这些行为的测试位置记录在[测试](testing.md)和[高可用验证](ha.md)中。

数字人应用不会建立第二套 AI 拓扑。融合模式下，其文本、嵌入、检索和长期记忆
调用经过同一 NexusFlow 网关；只有实时媒体保留在本地。API 映射、隔离规则、
失败契约和上线边界见
[Digital Human 与 NexusFlow 集成](digital-human-nexusflow-integration.md)。

## 详细组件参考

- 学习者架构与端点契约：`code-learning/docs/teamflow/architecture/ARCHITECTURE.md`
  因含内部运行历史而有意不公开。公开契约以本文件及后端、前端源码为准。
- 平台设计：[NexusFlow 架构](../nexus-flow/docs/architecture.md)。
- 平台部署细节：[NexusFlow 部署](../nexus-flow/docs/deployment.md)。
- Agent 执行协议：`nexus-flow/services/agent-hub/` 和
  `nexus-flow/proto/vectorization/v1/`。
