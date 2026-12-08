# 测试与证据

公开预览由组件测试和一次组合本地 E2E 运行支撑。本文记录证据边界，不承诺每个
测试都快速、完全隔离或不依赖本地模型与缓存。

## 组件结果

发布快照上的结果：

- 学习者后端：收集 1,473 个 Python 测试，一个条件跳过；非工程测试在隔离数据库
  分片中通过，42 个工程/静态门禁在主机通过，Ruff 通过。
- NexusFlow 后端：`go test ./...`、`go vet ./...` 和 `go build ./...` 通过。
- 学习者 Web：类型检查、Lint、构建以及 58 个测试文件共 734 个测试通过，超时
  设置为 15 秒。
- Compose：单节点融合配置和本地高可用配置均成功渲染。

### ERIS-18 本地语音闭环

ERIS-18 分支增加了独立 faster-whisper 模型服务和可独立路由的 ASR/TTS 端点。
记录的 Windows / RTX 4070 Laptop 本地运行结果如下：

- Python ASR 服务协议与负路径测试 14 个通过，Ruff 通过。
- 受影响的 NexusFlow Go 包通过，包括独立提供方路由、单能力不可用行为以及原生
  `tts -> asr` DAG 测试。
- 直接 HTTP 测试用 Kokoro 合成了 5.0 秒非静音中文 WAV，并通过
  faster-whisper `large-v3-turbo` 转写回来。
- 真实 NexusFlow DAG 测试经过 `TTSNode -> speech-service -> Kokoro`，返回新的
  `asset_id`，再通过 `ASRNode -> speech-service -> faster-whisper` 传递该 ID。
  工作流不交换 base64 音频。GPU 设备、模型摘要、WAV 哈希和耗时记录在 ERIS-18。
- 基础 Compose 和本地语音覆盖层均通过 `docker compose config --quiet`。

CI 在没有模型权重的情况下运行协议与 Go 路由测试。真实推理使用显式的
`SPEECH_REAL_E2E=1` 运行，不是隐藏的 CI 跳过。参见
[本地 faster-whisper ASR](../nexus-flow/docs/local-faster-whisper-asr.md)。

## 安全与可靠性场景

- RS256 签发与校验、未知 `kid`、密钥轮换、仅公开 JWKS，以及拒绝生产 HMAC 模式。
- 登出、改密、管理员重置和账号停用后的 access/refresh 失效。
- 网关和学习者后端同时中断 Redis：受保护请求失败关闭，Redis 恢复后恢复服务。
- 重复完成的任务投递不会重复发布索引或使状态回退。
- 延迟失败不能覆盖成功的终态。
- 重试耗尽进入死信路径；工作流覆盖取消和重试。
- 学习者后端并发启动使用 PostgreSQL advisory lock 完成 schema/seed 初始化。
- 融合学习者 AI、RAG、嵌入和长期记忆路径以 `CAPABILITY_UNAVAILABLE` 失败关闭；
  测试断言不会调用本地向量、模型或记忆降级。
- Digital Human 的中心 NexusFlow 客户端覆盖成功问答/SSE、401、403、429、5xx、
  连接失败、无效 JSON、断流、作用域传递、健康和禁止本地记忆降级。
- NexusFlow 记忆作用域测试在排序前隔离人格与团队读取，拒绝 JWT 切换账号，同时
  允许有界的 API Key 委托。
- 离线语音测试覆盖租户范围 `asset_id` 存储、音频头校验、OpenAI 兼容 ASR/TTS
  适配器、优先级准入边界、能力计费记录、原生 DAG 节点和完整 ASR/TTS 资产往返。
  模型响应为模拟数据；真实提供方延迟和容量仍需目标环境测试。
- LlamaIndex 严格检索测试覆盖稀疏配套缺失、稀疏查询失败、图抽取失败、重排失败
  和 Qdrant 就绪状态；这些情况都不得返回共现图、scroll-BM25 或仅 RRF 的成功。
- 历史独立 `code_learning` Compose 项目已不存在，但其命名卷仍可用于恢复。

## 融合边界回归

收尾验证运行包含：

- NexusFlow 的 `go test ./...` 和 `go vet ./...`。
- 261 个 Agent Hub 测试通过，3 个记录在案的跳过；其中包括 Qdrant、嵌入和抽取
  LLM 缺失时的严格记忆失败关闭测试。
- 学习者后端聚焦测试覆盖融合 RAG、NexusFlow 配置/客户端、生产启动防护、记忆
  转发、简历轮询失败语义和工程门禁。
- 58 个学习者 Web 测试文件共 734 个测试，另含类型检查、Lint 和生产构建。
- 单节点、高可用和生产覆盖层均通过 `docker compose config --quiet`。
- 公开树、文档链接、命名和 `git diff --check` 门禁通过。

## 组合 E2E

候选发布的分场景记录、截图、通过/失败/阻塞摘要和重跑命令索引在
[ERIS-21 全栈证据](e2e-scenarios/README.md)。该套件从统一产品入口开始，采集
浏览器和 API 证据，覆盖单节点、本地高可用、真实本地语音和数字人公开案例路径。

最终本地栈验证：

1. 管理员使用 RS256 和 `kid=jwt-2026-12` 登录。
2. 网关 `/v1/me` 和学习者 `/api/me`。
3. Markdown 上传、解析、产生 25 个索引分块，任务达到 `COMPLETED`。
4. 真实 `task.completed` 投递持久化为 `succeeded`。
5. RAG 检索与问答。
6. 沙箱代码执行。
7. Leap/空操作工作流执行。
8. 学习者前端和 `/admin/engine/` 管理入口。
9. 本地 RAG 索引变更被 `CAPABILITY_UNAVAILABLE` 拒绝。
10. 长期记忆仅通过 NexusFlow 完成抽取、列表和删除。
11. Digital Human 的问答、SSE、嵌入/知识检索和记忆调用均使用同一认证
    NexusFlow 网关；平台故障返回 `503`，绝不调用本地启发式、模型或向量存储。

验证后已删除临时知识库和上传测试文件。

### ERIS-8 Digital Human 验收（当时称 Alt Cunningham）

本地高可用栈已使用最终网关和记忆 Agent 代码重建，并通过真实管理员 JWT 验证：

- `/health` 和认证后的 `/v1/models` 探测均通过。
- `POST /v1/embeddings` 返回 1,024 维向量。
- OpenAI 兼容问答和 SSE 均通过 NexusFlow 网关返回内容。
- 作用域记忆抽取、列表、语义召回和删除成功；检查后已删除合成标记。
- 知识搜索返回成功结果。
- `/v1/capability-calls/me` 返回预期的问答、LLM 和搜索记录。

公开快照说明：在本克隆中直接对 `digital-human/ldt-mvp` 运行全量测试，结果为
`1744 passed, 29 skipped, 32 failed, 8 errors`。失败和错误来自依赖资产的测试，
它们期待被公开树排除的本地 `configs/default.yaml` 以及人格/媒体夹具。聚焦的
ERIS-8 套件、本地媒体套件、NexusFlow Go 测试、Agent Hub 测试和前端构建不依赖
这些私有夹具，均通过。

## 高可用证据

高可用夹具报告：

- 共 24 个容器，每个必需应用服务都有两个健康副本。
- 跨副本登录、登出、改密、刷新和失效。
- 共享限流不会随副本数倍增。
- Redis 失败关闭与恢复。
- 十二个应用目标滚动替换，没有未处理的 5xx。
- 跨后端上传/读取和重复 Webhook 幂等投递。

命令与拓扑见[高可用验证](ha.md)。

## 复现

```powershell
python ./scripts/check-public.py
python ./scripts/check-docs.py
python ./scripts/check-naming-migration.py
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action config

cd code-learning/backend
python -m pytest -q
python -m ruff check app tests

cd ../../nexus-flow/backend
go test ./...
go vet ./...
go test ./internal/asset ./internal/speech ./internal/workflow ./internal/gateway ./internal/capability

cd ../web
npm ci
npm test
npm run build

cd ../../digital-human/ldt-mvp
python -m pytest tests/test_nexusflow.py -q
python -m pytest tests -q

cd ../ldt-mvp-desktop
npm ci
npm run build
```

依赖 PostgreSQL、Redis、RabbitMQ、Qdrant、模型端点、Docker 或 Git 访问的测试对
环境敏感。必须记录跳过项和环境，不得笼统报告为全部通过。

## 限制

- 本地基准仅使用一台机器，并使用本地模型或不调用外部模型。
- 高可用夹具不测试中间件故障切换或多可用区网络。
- 本地 FakeAI 和合成证据不能证明生产模型行为。
- 每个候选发布都必须重跑完整测试矩阵。
