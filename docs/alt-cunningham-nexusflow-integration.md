# Alt Cunningham 与 NexusFlow 集成

本文是 ERIS-8 的实现契约与运行指南，说明原始调用面、目标责任边界、
NexusFlow API 映射和迁移门禁。ERIS-9 导入了源码，ERIS-8 现已实现下述融合运行时。

## 实现状态

| 门禁 | 状态 | 实现 |
| --- | --- | --- |
| 中心客户端 | 已实现 | `ldt-mvp/libs/nexusflow.py` 负责 base URL、认证、租户/委托用户头、trace ID、重试、SSE 解析、结构化错误和健康探测。 |
| 问答 / SSE | 已实现 | `nexusflow.enabled: true` 时，对话、Cortex、反思、主动生成和分类使用 NexusFlow 问答适配器。 |
| 嵌入 | 已实现 | 需认证的 `POST /v1/embeddings` 由计量 NexusFlow 网关注册。 |
| RAG / 知识 | 已实现 | `knowledge.search` 调用认证后的 `POST /v1/search`；无匹配仍是成功的空结果。 |
| 长期记忆 | 已实现 | `ldt-mvp/libs/nexusflow_memory.py` 使用 `/v1/memories/search|extract|list/delete`；关系值和审计保留在本地。 |
| 作用域强制 | 已实现 | 请求携带 `account_id`、`persona_id`、`team_id`、`profile` 和 `shareable`；NexusFlow 在排序前过滤，并把账号绑定到有效主体。 |
| 失败关闭 | 已实现 | 平台故障映射为结构化 401/403/429/503。融合路径不调用本地 LLM、向量、启发式或静默媒体降级。 |
| 本地媒体 | 已保留 | ASR、TTS、口型、Live2D/VRM 渲染和唱歌转换保留在本地。 |

## 当前能力清单

### LLM 调用

| 能力 | 当前实现 | 当前行为 |
| --- | --- | --- |
| 主文本问答 | `alt-cunningham/ldt-mvp/services/dialogue/main.py`（`_llm_stream`、`_run_turn`） | 直接 OpenAI 兼容调用，然后进入 `BackendChain` |
| Agent/推理问答 | `alt-cunningham/ldt-mvp/libs/cortex.py`（`LLMReasoner`） | 直接 OpenAI 兼容 `/chat/completions`，然后使用启发式推理器 |
| 人格向导草稿 | `alt-cunningham/ldt-mvp/services/api/routers/wizard.py`（`persona_wizard_draft`）经 `Cortex.run` | 模型草稿，然后模板降级 |
| 反思 | `alt-cunningham/ldt-mvp/libs/reflect.py`（`LLMReasoner`、`reflect_once`） | 模型审阅，然后启发式反思 |
| 主动消息 | `alt-cunningham/ldt-mvp/libs/autonomy.py`（`make_proactive_message`） | 注入由问答降级链支撑的 completion 函数 |
| 合规分类 | `alt-cunningham/ldt-mvp/services/api/main.py`（`_gate_output`）和 `libs/redline.py`（`llm_classify`） | 关键词门禁后可选模型分类；当前模型失败为放行 |
| 代码提案审阅 | `alt-cunningham/ldt-mvp/libs/intent_review.py` | 可选 LLM 审阅；模型不可用时交人工审阅 |
| 沙箱/本地开发问答 | `alt-cunningham/ldt-mvp/libs/sandbox.py` 和 `/sandbox/chat` 路由 | 根据沙箱配置构建 OpenAI 兼容客户端 |

共享开发客户端是
`alt-cunningham/ldt-mvp/libs/backends.py::OpenAICompatChat`。其 `BackendChain`
目前可以依次尝试远端模型，然后进入 `HeuristicChat`。

### 嵌入、RAG 与记忆

| 能力 | 当前实现 | 当前行为 |
| --- | --- | --- |
| 嵌入 | `alt-cunningham/ldt-mvp/libs/memory.py`（`Crc32Embedder`、`SentenceEmbedder`）和 `memory_pg.py` | 默认 crc32 哈希向量；可选本地 BGE-small-zh |
| 检索 | `MemoryStore.recall`、`MemoryStorePG.recall`、`libs/profile.py` | 在进程内对记忆行做余弦扫描，并按 profile/persona/team 过滤 |
| 记忆写入 | `services/dialogue/main.py::_queue_episode`、`MemoryStore.write_episode`、`add_fact` | 本地敏感过滤、摘要和 SQLite/PostgreSQL 持久化 |
| 反思写回 | `libs/reflect.py::reflect_once` | 抽取事实、改变自我叙事、限制亲密度并写本地记忆 |
| 自主记忆 | `libs/autonomy.py::tick` 和 `run_autonomous_reflect` | 读取本地记忆、生成主动文本并写本地事件 |
| 飞升记忆 | `services/api/routers/ascend.py` | 把里程碑事实和事件写入本地记忆 |
| 群组/团队召回 | `libs/groups.py`、`libs/group_hub.py` | 通过本地记忆召回给候选打分 |

本项目目前没有专用的 NexusFlow 知识库调用。既有检索面主要是长期记忆和本地嵌入。

### 人格、自主性与安全

| 能力 | 当前实现 | 当前行为 |
| --- | --- | --- |
| 人格生成 | 向导和 `libs/persona_compiler.py` | LLM 草稿、模板、校验和本地持久化 |
| 人格飞升 | `services/api/routers/ascend.py` 和 `_analyze_answers` | 问卷合并、人格更新和记忆里程碑 |
| 反思 | `libs/reflect.py`、`services/reflect/main.py` | 定期或手动审阅本地经历 |
| 主动消息 | `libs/autonomy.py`、`services/api/main.py` 中的心跳函数 | 本地调度、配额、红线门禁和本地 LLM completion |
| 敏感记忆过滤 | `libs/memory.py::SensitiveFilter` | 持久化前执行硬拒绝和软保留规则 |
| Profile 隔离 | `libs/profile.py::ProfileGuard` 和记忆 `recall(profile=...)` | 公开 Profile 只读取 `shareable` 记录 |
| 内容门禁 | `libs/redline.py` 和 `_gate_output` | 关键词失败关闭加可选语义分类器 |
| AI 内容标识 | `libs/compliance.py`、`/compliance/*`、`components/AiLabel.tsx` | 显式视觉/音频提示和隐式文件元数据 |

### 实时媒体

| 能力 | 当前实现 | 目标所有者 |
| --- | --- | --- |
| ASR | `services/audio/asr.py`、faster-whisper、对话服务链 | 本地 |
| TTS | `services/audio/tts.py`；CosyVoice、Kokoro、Edge、GPT-SoVITS 适配器 | 本地 |
| 口型 | `services/avatar/wav2lip.py`、`services/avatar/musetalk.py`、`libs/viseme.py` | 本地 |
| Live2D/VRM 驱动 | `ldt-mvp-desktop/src`、WebSocket 驱动帧 | 本地 |
| 唱歌转换 | `services/singing/`、SoulX-Singer 和 RVC 适配器 | 本地 |
| AI 内容标识 | `libs/compliance.py` | 本地，因为处理对象是生成媒体 |

## 目标责任归属

### 迁移到 NexusFlow

- 问答、人格草稿、反思、主动消息、合规分类和提案审阅使用的所有文本生成调用。
- 知识或记忆使用的所有嵌入和语义检索操作。
- 知识库文档入库、检索、重排、引用和用量记账。
- 长期记忆抽取、召回、列表和删除操作。
- 必须跨进程重启存续的人格创建、反思和其他多步骤任务，改由持久 Agent/工作流
  执行。
- Trace、租户归因、令牌/用量记账和审计记录。

### 保留在本地

- 麦克风采集、VAD、实时节奏、WebSocket 帧生成、形象渲染和 AEC/媒体同步。
- ASR、TTS、口型、面部渲染、唱歌转换和媒体导出。
- 人格领域规则、关系值、授权记录、UI 状态和产品特定校验。
- 本地媒体标签和用户可见的 AI 披露。

### 需要新增或向后兼容扩展的 NexusFlow 接口

1. 网关公开、接受 JWT 或 API Key 身份的嵌入端点。
2. 由服务端强制执行的 `account_id`、`persona_id`、`team_id`、`profile` 和
   `shareable` 记忆请求/响应元数据。
3. 隔离记忆记录的范围删除/更新契约；当前公开能力在搜索、抽取、列表和删除方面
   最完整。
4. 文档化的服务令牌问答契约，在 trace 和用量归因中保留委托最终用户身份。
5. 只有在 ASR/TTS/口型 GPU、流式与延迟 SLO 单独设计后才考虑平台媒体接口，
   ERIS-8 不能等待这些接口。

## NexusFlow 端点映射

| Alt Cunningham 需求 | NexusFlow 接口 | 契约说明 |
| --- | --- | --- |
| 文本问答与 SSE | `POST /v1/openai/chat/completions` | OpenAI 兼容；设置 `stream=true`；需要带依据的检索时传 `kb_id` |
| Agent/RAG 问答 | `POST /v1/chat` 和 `POST /v1/chat/stream` | 需要工具、引用、Agent intent 或工作流上下文时使用 |
| 嵌入 | `POST /v1/embeddings` | 由计量 LLM 网关支撑的认证网关路由 |
| 知识检索 | `POST /v1/search` | 需要租户/KB 作用域；返回融合候选和引用；不使用本地向量降级 |
| 记忆召回 | `POST /v1/memories/search` | 发送 query、top-k 和隔离作用域扩展；过滤在服务端执行 |
| 记忆抽取 | `POST /v1/memories/extract` | 发送消息、抽取策略和隔离元数据 |
| 记忆列表/删除 | `GET /v1/memories`、`DELETE /v1/memories/{id}` | 按认证身份限定作用域，并保留本地审计归因 |
| Agent 调用 | `POST /v1/agents/{name}/call` | 需要 `search:use`；沙箱 Agent 还需要 `sandbox:execute` |
| 工作流执行 | `POST /v1/workflows/run`；定义和运行位于 `/v1/workflows/*` | 需要持久执行时，用于人格飞升/反思编排 |
| Trace 与审计 | `GET /v1/capability-calls`、`GET /v1/capability-calls/me`、`GET /v1/audit` | 管理 Trace 需要 `trace:read`；所有者范围用量需要 `usage:read` |
| 配额与用量 | `GET /v1/usage` | 需要 `usage:read`；配额错误不得伪装为空结果 |

## 身份与隔离

### 认证

- 交互用户优先使用 NexusFlow JWT。
- 只有无法携带用户 JWT 的专用租户集成才使用 NexusFlow API Key。
- 密钥只能存放在环境变量或部署密钥库。
- 在平台边界校验 Key 撤销状态。
- 不得把 API Key 持久化到 `default.yaml`、测试、日志、浏览器存储或本仓库。

### 作用域映射

| 本地字段 | NexusFlow 必须强制的内容 |
| --- | --- |
| JWT 主体 | 权威 `tenant_id` 和 `user_id`；绝不信任客户端覆盖值 |
| `account_id` | 必须等于认证主体或显式获授权的委托主体 |
| `persona_id` | 必须属于该租户/账号，并在读写前校验 |
| `team_id` | 必须属于该租户，并且只授予团队共享范围 |
| `profile` | `private` 或 `public`；拒绝未知值 |
| `shareable` | 由服务端强制；公开检索绝不返回 false 的记录 |

当前 NexusFlow 记忆网关从令牌注入 `tenant_id` 和 `user_id`。ERIS-8 必须在记忆
Agent 中扩展其余作用域字段，而不是把它们放入未校验的自由文本提示词。

建议的请求扩展：

```json
{
  "query": "最近聊过什么",
  "top_k": 5,
  "scope": {
    "account_id": "acct-123",
    "persona_id": "persona-123",
    "team_id": "team-123",
    "profile": "private",
    "shareable": false
  }
}
```

平台从凭据推导 `tenant_id` 和 `user_id`，校验所有作用域引用，并在排序前过滤。
先进行宽范围召回、再在客户端过滤是不可接受的。

## 失败契约

融合运行时必须提供稳定错误封装：

```json
{
  "error": {
    "code": "CAPABILITY_UNAVAILABLE",
    "message": "该能力当前不可用，请稍后重试",
    "retryable": true
  }
}
```

NexusFlow、LlamaIndex、Qdrant、嵌入服务、已配置模型或必需凭据不可用时返回 HTTP
`503`。前端必须显示带重试操作的中文不可用状态。

其他状态保持区分：

- 身份缺失、过期或撤销时返回 `401 AUTH_REQUIRED`。
- 身份有效但无权限时返回 `403 CAPABILITY_FORBIDDEN`。
- 配额或限流时返回 `429 CAPABILITY_THROTTLED`，并给出重试建议。
- 检索成功但无匹配是正常空结果，不是服务不可用。

融合模式禁止以下替代：

- `HeuristicChat` 或任何规则生成回复；
- 直接本地模型或第二云模型降级；
- 把 crc32/BGE 本地嵌入作为主检索路径；
- SQLite/PostgreSQL 暴力向量召回；
- FAISS、Milvus、pgvector 或其他应用本地向量索引；
- `StubASR` 静默返回空转写并声称成功；
- `SilentTTS` 或 `PassthroughTTS` 静默假装语音成功；
- 把空数组、过期缓存或默认文本作为成功生成；
- 吞掉 NexusFlow 错误并继续给出低质量答案。

健康状态必须区分已配置、可达、已认证和能力就绪。仅配置 URL 不足以报告健康。

## 分阶段迁移

### 阶段 0：配置与客户端

模块：

- `ldt-mvp` 下新的集中式 NexusFlow 客户端；
- `libs/config.py`;
- `configs/default.example.yaml`;
- health and diagnostics.

兼容性：

- 默认 base URL 支持 `http://127.0.0.1:18080` 和容器地址 `http://edge:8080`；
- JWT 与 API Key 模式使用独立配置；
- 现有领域对象和 API 路由保持稳定。

验收：

- 一个客户端负责 base URL、认证、租户、超时、`trace_id`、重试分类、SSE 解析和
  结构化错误；
- 仓库中不写入密钥；
- 健康状态可见连接性和认证结果；
- 机器可读测试覆盖 200、401、403、429、5xx、超时、断裂 SSE 和无效 JSON。

回滚：

- 客户端保留在部署功能开关后，但融合模式启用时绝不能开启本地 AI 降级。

### 阶段 1：问答与流式输出

模块：

- `services/dialogue/main.py`;
- `libs/cortex.py`;
- `libs/backends.py`;
- frontend chat and error components.

兼容性：

- 保留本地请求/响应 schema 和人格提示词组装；
- 保留取消和部分响应语义；
- 保留关闭、断开和超时行为。

验收：

- 问答和增量流式内容来自 NexusFlow；
- trace/用量记录能够识别最终用户；
- NexusFlow 超时、5xx 和断裂 SSE 返回 `CAPABILITY_UNAVAILABLE`；
- 模拟 HTTP 测试证明融合模式绝不调用 `HeuristicChat`；
- 人格/私有/公开提示词校验保持不变。

回滚：

- 回退问答客户端接线和部署开关；生产中不得回退到启发式问答。

### 阶段 2：RAG、嵌入与记忆

模块：

- `libs/memory.py`, `libs/memory_pg.py`, `libs/profile.py`;
- `services/dialogue/main.py`;
- `libs/cortex.py`, `libs/groups.py`, `libs/group_hub.py`;
- memory routes and frontend memory views.

兼容性：

- 保留本地关系值、人格配置和授权数据；
- 保留 `account_id`、`persona_id`、`team_id`、`profile` 和 `shareable`；
- 保留删除/遗忘语义和审计归因。

验收：

- 嵌入与记忆搜索/抽取使用 NexusFlow；
- 公开 Profile 查询不能取得不可共享记忆；
- 请求篡改不能选择其他账号、人格或团队；
- API 与 UI 测试区分无匹配和服务不可用；
- 已删除记忆不再出现在未来召回中；
- NexusFlow 失败后不会访问本地向量存储。

回滚：

- 只有非生产本地开发才恢复旧读取适配器。生产回滚应回到上一已验证发布，而不是
  本地降级。

### 阶段 3：人格飞升与工作流

模块：

- `services/api/routers/wizard.py`;
- `services/api/routers/ascend.py`;
- `libs/persona_compiler.py`;
- `libs/reflect.py`, `libs/autonomy.py`;
- NexusFlow workflow definitions.

兼容性：

- 人格 schema 和安全校验保留在本地；
- 关系/亲密度状态保留在本地；
- 工作流输入/输出适配现有本地 API 契约。

验收：

- 人格草稿、反思和主动生成调用 NexusFlow；
- 持久步骤使用工作流/Trace ID，并可检查；
- 平台不可用时报告失败并保留原人格状态；
- 工作流重启和重复投递不会重复事实或里程碑；
- 公开/私有披露和红线检查仍为必需。

回滚：

- 保留上一人格快照和本地关系状态；
- 取消或放弃平台运行；
- 只恢复领域状态，不恢复本地 LLM 降级。

### 阶段 4：合规、测试与灰度发布

模块：

- `libs/redline.py`, `libs/compliance.py`;
- backend tests, frontend tests, health checks, Compose and operator docs.

兼容性：

- 保留显式 AI 标签和本地媒体标记；
- 通过 NexusFlow 分类内容，必需分类器不可用时失败关闭；
- ASR/TTS/口型不依赖 NexusFlow 可用性。

验收：

- 正常问答、流式输出、记忆写入/召回、知识检索、人格草稿、反思和主动生成均通过
  已配置 NexusFlow 入口验证；
- 平台中断产生 503 和用户可见中文消息；
- 失败路径测试不会调用本地模型、向量存储、ASR stub 或静默 TTS；
- trace 和用量覆盖成功与失败调用；
- 灰度租户可回滚到上一发布，且不改变媒体资产或人格数据。

回滚：

- 把灰度租户路由回上一 Ascent 发布；
- 保留 trace、人格快照和非媒体业务数据；
- 绝不在事故处置中启用本地 AI 降级。

## 数字人资产与授权边界

第三方角色模型、肖像、声音样本、人格记录、录制视频、截图和生成媒体仅限本地，
不属于公开、可交付或商业材料。公开仓库只包含源码、schema、配置模板和最少量的
合成夹具。

ERIS-8 必须：

- 把受限材料保存在被忽略的本地目录；
- 记录本地人格/媒体资产的授权范围、到期和撤销；
- 不在日志或 issue 附件中放置真实本地路径或个人信息；
- 在不发布资产的前提下测试缺失资产行为；
- 使用本地媒体时保留 AI 生成内容标识。

## 配置与预检

把 `alt-cunningham/ldt-mvp/configs/default.example.yaml` 复制为被忽略的
`configs/default.yaml`，然后设置 `nexusflow` 块。融合模式要求：

- `enabled: true`；
- `NEXUSFLOW_JWT` 或 `NEXUSFLOW_API_KEY` 提供 bearer 密钥；
- `NEXUSFLOW_TENANT_ID` 和 `NEXUSFLOW_ACCOUNT_ID` 标识租户与委托最终用户；
- 主机使用 `base_url: http://127.0.0.1:18080`，容器使用
  `use_container_url: true` 对应 `http://edge:8080`；
- `chat_model`、`embedding_model` 和 `knowledge_base_id` 必须指向该租户启用的资源。

启动数字人服务前运行快速失败的预检：

```powershell
cd alt-cunningham/ldt-mvp
python scripts/check_nexusflow.py --config configs/default.yaml
```

除非 NexusFlow 已配置、可达且已认证，否则命令以非零状态退出。`/health` 暴露相同
的已配置/可达/已认证/就绪状态以及最近失败信息，但不回显凭据。

API Key 轮换：在 NexusFlow 创建替代 Key，更新本地密钥环境中的
`NEXUSFLOW_API_KEY`，重启集成，验证预检，然后撤销旧 Key。JWT 轮换遵循 Auth
Service 密钥集和配置的令牌环境；不得把任一凭据放入 YAML 或 Git。

## 已确定决策

1. 生产环境为交互用户支持 NexusFlow JWT，为专用 `alt-cunningham` 集成支持租户
   API Key。密钥只来自 `NEXUSFLOW_JWT` 或 `NEXUSFLOW_API_KEY`；通过替换环境密钥
   并重启集成完成轮换。
2. 记忆作用域扩展已批准。账号绑定到认证或委托主体，拒绝未知 Profile，所有作用域
   过滤在排序前运行。
3. 记忆文本和向量保存在 NexusFlow。本地 PostgreSQL/SQLite 保留关系值、人格配置、
   授权和审计记录。
4. 人格与关系领域状态保留本地；文本检索与向量召回迁移到 NexusFlow。
5. 人格飞升仍由 ERIS-10 负责。本阶段反思和主动生成使用直接 NexusFlow 问答；
   持久工作流迁移延后。
6. 数字人知识使用已配置的租户知识库 `nexusflow.knowledge_base_id`。
7. API Key 调用可携带有边界的委托最终用户 ID。JWT 调用不能切换身份，trace、用量
   和能力记录使用有效用户。
8. 融合模式强制使用语义分类器。超时、输出格式错误或服务失败抛出
   `CAPABILITY_UNAVAILABLE`，不得放行。
9. NexusFlow 负责远程记忆、trace 和上传文档的保留。本地关系/审计记录遵循现有
   数字人策略。
10. 公开源码只包含合成或最小夹具。受限媒体和人格数据保留本地。

## ERIS-8 完成证据

只有报告以下内容时，ERIS-8 才算完成：

- 中心客户端和所有已迁移调用点；
- 实际使用的 NexusFlow 端点与作用域字段；
- 成功的认证、问答/SSE、记忆、检索、trace 和用量证据；
- 超时、连接错误、401、403、429、5xx、断裂 SSE 和无效载荷的失败路径证明；
- 不进入任何禁止降级的证明；
- 目标后端、前端、构建和配置检查；
- 租户/人格/团队/公开记忆隔离测试；
- 已验证的回滚点及任何未解决的平台缺口。
