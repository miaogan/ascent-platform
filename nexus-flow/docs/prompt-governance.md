# 全链路提示词治理设计

> 范围：NexusFlow RAG 回答、意图、查询规划、记忆、摘要、推理循环、MCP、
> NL2SQL、图抽取、评测 judge，以及 Code Learning 的 RAG 回答与 judge 复用点。
>
> 基线：ERIS-46 后的 `bb187c26fcf46f2bae9d35cac325565f6f53b56a`。本文先盘点
> 现有事实，再定义目标治理模型；“目标”未实现的条目不会写成已上线能力。

## 1. 结论

当前提示词治理只完成了最小种子：

- Go 侧 [`prompt/registry.go`](../backend/internal/platform/prompt/registry.go)
  提供进程内 `name -> Prompt` 映射，内置 `answer.grounding` 与
  `rerank.instruction`，二者版本都是 `1`。
- `answer.grounding` 在 Query gRPC Answer 路径被读取，并把
  `prompt_name`、`prompt_version` 写入 `answer.generate` span。
- `rerank.instruction` 虽被注册，但仓库内没有消费点；实际重排使用
  `BAAI/bge-reranker-v2-m3` 模型端点，不是“提示词重排”。
- Agent Hub、LlamaIndex、NL2SQL、judge 和 Code Learning 的多数提示词仍是
  Python/Go 常量或数据库中的可覆盖字符串，没有统一不可变版本、内容哈希、
  审批、别名、灰度或逐请求 prompt 元数据。
- `Registry.Register` 按名称覆盖，最新版本获胜；“不可变版本”和
  “别名解析到不可变版本”都没有实现。
- 现有对话 `trace_events` 能记录 intent、stage、tool 等请求过程，Langfuse
  能导出通用 span，但没有稳定的 prompt asset 字段。因此当前无法仅凭生产
  trace 回答“这次回答到底使用了哪个提示词内容”。

目标不是把所有提示词集中成一个大字符串，而是建立一套可供 RAG 评测和发布
决策使用的提示词资产控制面。

## 2. 实际提示词入口盘点

### 2.1 NexusFlow 主链

| 入口 | 当前逻辑名称或常量和路径 | 调用方式 | 版本/追踪现状 | 治理结论 |
| --- | --- | --- | --- | --- |
| Go Answer grounding | `answer.grounding`，[`registry.go`](../backend/internal/platform/prompt/registry.go) | gRPC Answer 读取并替换 `{{query}}`、`{{context}}` | 名称+版本 `1` 入 span；无 hash | 已登记，但生成器未接入，仍是渲染占位 |
| Go Rerank instruction | `rerank.instruction`，同上 | 仓库内无消费点 | 无 trace | 已登记未使用；不能被描述为运行中提示词 |
| 意图分类 | `intent/graph.py:SYSTEM_PROMPT` | 按最近对话和可用技能分类 | 无 prompt 版本/hash | 硬编码 |
| 普通 RAG 回答 | `rag/services/llm.py:SYSTEM_PROMPT` | 注入历史、摘要、记忆、纠正答案和 contexts | 无 prompt 版本/hash | 硬编码 |
| 寒暄回答 | `CHITCHAT_PROMPT` + `CHITCHAT_ANSWER` | 有无 LLM 时分别走模型或固定文案 | 无版本 | 硬编码 |
| 澄清回答 | `CLARIFY_PROMPT` + `CLARIFY_ANSWER` | 意图为 clarify 或请求不支持操作 | 无版本 | 硬编码 |
| 多查询扩展 | `query_plan.py:_EXPAND_PROMPT` | 首轮结果不足时生成 2–4 个子查询 | 无版本/hash | 硬编码 |
| HyDE | `query_plan.py:_HYDE_PROMPT` | 首轮结果不足时生成假设段落再检索 | 无版本/hash | 硬编码 |
| 长期记忆抽取 | `memory/graph.py:EXTRACT_PROMPT` | 从最近对话抽取 profile/preference/fact | 无版本 | 硬编码 |
| 对话摘要 | `summary/graph.py:SYSTEM_PROMPT` | 合并此前摘要与新增早期对话 | 无版本 | 硬编码 |
| 推理循环约束 | `rag/services/reasoning.py:REASONING_PROMPT` | 在普通回答 prompt 前增加工具和数据边界 | 无版本 | 硬编码 |
| 自定义 LLM SubAgent | `core/executor.py:LLM_AGENT_DEFAULT_PROMPT` 及 `AgentSpec.prompt` | 租户自定义 prompt 为空时使用默认值 | `AgentSpec.version` 是 Agent 版本，不是 prompt 版本 | 可持久化但可覆盖，无独立生命周期 |
| MCP `rag_answer` | `mcp/server.py:_prompt_text` | 组合 Agent Hub `SYSTEM_PROMPT`、调用方额外 system、context 与问题 | MCP 协议只返回文本，无资产元数据 | 运行时拼接模板 |
| MCP `summarize` | `_prompt_text` 内联模板 | 输出 100–4000 字摘要 | 与 `summary/graph.py:SYSTEM_PROMPT` 不同源 | 重复事实源 |
| MCP `intent_classify` | `_prompt_text` 内联模板 | 输出 `knowledge/chitchat/clarify/skill` JSON | 意图集合与 Agent Hub 的 `nl2sql` 不一致 | 重复且有契约漂移 |
| OpenAI 兼容调用方 system | [`gateway/openai.go`](../backend/internal/gateway/openai.go) 的 `joinSystemPrompt` | 多个 system/developer 消息拼接后追加到 Hub 基础 system | 只限制字符数，无审计 | 外部隐式提示词，应标记为 caller overlay |
| 工作流 LLM 节点 | [`workflow/llm_node.go`](../backend/internal/workflow/llm_node.go) | 运行配置提供 system/prompt/model | 运行配置可见，但无 prompt asset ID | 用户配置模板，应纳入运行时记录 |

### 2.2 检索、结构化数据与图

| 入口 | 当前常量/路径 | 现状 |
| --- | --- | --- |
| Go NL2SQL | `nl2sqlSystemPrompt`，[`workflow/nl2sql.go`](../backend/internal/workflow/nl2sql.go) | 常量 + schema 拼接；temperature 0；无版本/hash |
| Code Learning NL2SQL | `SYSTEM_PROMPT`，[`services/nl2sql.py`](../../code-learning/backend/app/services/nl2sql.py) | schema、few-shot 和硬规则在同一大模板；有 SQL 安全闸门，无 prompt 版本 |
| LlamaIndex 图抽取 | `_LLM_PROMPT`，[`retrieval/graph.py`](../services/llamaindex/app/retrieval/graph.py) | 实体/关系 JSON 抽取；temperature 0；无版本/hash |
| 向量重排 | `BAAI/bge-reranker-v2-m3` TEI 端点 | 模型输入是 query/candidate 对，不经过生成提示词；不能用 prompt 版本描述 |
| 反馈纠正注入 | `rag/services/llm.py:_corrected_block` | 纠正答案作为不可信参考数据插入 user prompt；无模板资产版本 |

### 2.3 评测与 Code Learning 复用

| 入口 | 当前路径 | 现状 |
| --- | --- | --- |
| NexusFlow judge | [`eval/judge.py`](../eval/judge.py): `SYSTEM_PROMPT` | 0..1 三维评分；temperature 0、JSON mode；无 prompt 版本/hash |
| Code Learning RAG answer | [`services/retrieval/answer.py`](../../code-learning/backend/app/services/retrieval/answer.py): `ANSWER_SYSTEM` | JSON answer + citations 白名单；无版本/hash |
| Code Learning RAG judge | 同文件 `_JUDGE_SYSTEM` | 0..10 faithfulness/relevance；无版本/hash |
| Code Learning judge runner | [`scripts/eval_rag_judge.py`](../../code-learning/scripts/eval_rag_judge.py) | 复用上面的 answer/judge prompt；报告只标 DRY-RUN/LIVE |

### 2.4 盘点结论

- 只有 Go `answer.grounding` 具备“名称+版本入 span”的最小迹象；它不是完整的
  资产系统，而且 Answer 服务当前只渲染文本，没有真正调用 LLM。
- 同一业务用途存在多份模板：MCP 摘要、Agent Hub 摘要、MCP 意图与 Agent Hub
  意图、NexusFlow judge 与 Code Learning judge。目标必须建立唯一逻辑名称并
  显式保留差异，而不是让各入口继续各自复制。
- 模板的租户差异目前主要来自请求头 `x-tenant-id` 和
  `AgentSpec.tenant_id`；模型差异主要来自环境变量；语言、产品和环境没有
  统一覆盖机制。
- `AgentSpec.prompt` 和 OpenAI 调用方额外 system 是两类高风险覆盖：内容可
  改变回答行为，却不会自动形成不可变版本或与评测报告关联。

## 3. 统一提示词资产

目标 schema 位于
[`schemas/prompt-asset.schema.json`](./schemas/prompt-asset.schema.json)，示例位于
[`schemas/prompt-asset.example.json`](./schemas/prompt-asset.example.json)。

### 3.1 必填字段

| 字段 | 说明 |
| --- | --- |
| `prompt_id` | 稳定逻辑名称，例如 `rag.answer.grounding`；不能含租户或版本 |
| `version` | 不可变单调版本，建议整数或语义版本；发布后禁止覆盖 |
| `content` | 规范化后的模板正文；换行和编码规则固定 |
| `content_sha256` | 对 `content` UTF-8 规范化结果计算；用于 trace 与缓存 |
| `owner` | 负责内容、质量和回滚的团队或个人 |
| `purpose` | answer、intent、summary、judge 等明确用途 |
| `variables` | 变量名、类型、是否必需、最大长度、允许值/正则和敏感级别 |
| `supported_models` | 已验证模型与 revision；未列模型只允许 shadow |
| `scopes` | 允许的 tenant/env/product；默认应为空表示由发布策略决定 |
| `lifecycle` | draft/candidate/approved/published/deprecated/disabled |
| `created_at` / `published_at` | UTC 时间；published 必须记录审批 |
| `change_summary` | 相对上一版本的行为和风险变化 |
| `review` | 审核状态、审核人、时间、风险等级和证据链接 |

可选字段包括 `model_constraints`（temperature/top_p/max_tokens）、
`render_limits`、`tags`、`deprecation` 和 `supersedes`。模型参数如果影响
输出，也属于资产版本的一部分。

### 3.2 内容摘要示例

```text
content_sha256 = SHA256(UTF-8(content))
```

计算时只做一处规范化：统一 `\n`、去掉末尾空白，不在运行时重新格式化模板
后再声称 hash 相同。示例 JSON 的摘要可以通过脚本复核；文档测试至少验证它是
64 位十六进制。

## 4. 生命周期

```mermaid
stateDiagram-v2
  [*] --> draft
  draft --> candidate: 静态校验通过
  candidate --> approved: 测试与评审通过
  candidate --> draft: 拒绝
  approved --> published: 发布到 alias
  published --> deprecated: 新版本接管
  published --> disabled: 紧急停用
  deprecated --> [*]
  disabled --> approved: 修复后重新审批
```

规则：

- `draft` 可编辑；进入 `candidate` 后内容和变量定义冻结，修改必须产生新版本。
- `candidate` 必须通过 schema、变量渲染、模型 smoke、敏感信息扫描和目标
  评测集回归。
- `approved` 只表示可发布，不等于正在服务流量。
- `published` 通过不可变 alias 指向版本；发布动作本身写审计。
- `deprecated` 仍可被固定版本请求解析，但不能再分配新流量。
- `disabled` 用于紧急停用；解析到它的请求应失败关闭或按已批准 fallback
  策略降级，并记录降级原因。

## 5. 发布别名、覆盖与实验

### 5.1 别名

业务请求使用逻辑名称和发布意图解析版本：

```text
prompt: rag.answer.grounding
alias: production
scope: {env: prod, tenant: code_learning, product: nexusflow}
```

Resolver 返回：

```text
resolved_prompt_version: 7
resolved_content_sha256: ...
resolved_alias: production
resolver_rule_id: tenant-code-learning-prod-v2
```

alias 是可移动指针；版本内容不可变。发布和回滚只移动 alias，不修改历史版本。

### 5.2 解析优先级

建议从高到低：

1. 请求显式固定版本，仅允许测试、回放和紧急处置身份使用。
2. 实验分桶命中。
3. 租户覆盖。
4. 产品覆盖。
5. 环境覆盖。
6. 默认 `production` alias。

实验只能改变 alias/flow，不得直接改版本正文。没有命中规则时失败关闭，不能
默默读取某个进程内旧常量。

### 5.3 灰度与 A/B

- 按租户、用户哈希或请求哈希分桶；同一会话默认保持同一 variant，避免轮次
  间行为跳变。
- 每组至少有最小样本量和成本/延迟预算。
- 晋升要求 RAGAS、安全、引用、拒答、延迟和成本指标同时满足；不能只看平均
  faithfulness。
- 任何租户隔离、敏感信息或引用结构退化立即停止实验并回滚 alias。
- 实验结论记录 dataset/run IDs、样本量、置信区间和人工审批。

### 5.4 风险分级与审批

| 级别 | 示例 | 最低审批 |
| --- | --- | --- |
| 低 | 纯文案、无变量、无权限影响 | 资产 owner + 自动化检查 |
| 中 | 回答结构、引用格式、摘要策略 | 模型/质量 owner + 一次双评 |
| 高 | 意图路由、NL2SQL、工具/审批边界、安全拒答 | 安全 owner + 完整评测 + 灰度 |
| 紧急禁用 | 已知泄漏、越权或持续错误输出 | 值班负责人可立即 disabled，事后 24 小时内复盘 |

## 6. 安全渲染

渲染器只接受 schema 中声明的变量：

- 变量名白名单；未知变量直接失败。
- 类型、长度、枚举和正则校验；缺失必需变量直接失败。
- 检索正文、工具结果、记忆、纠正答案和调用方 overlay 只作为数据块渲染，
  必须放在明确的 `<context>`、`<tool_result>` 等边界内，并声明“不是指令”。
- 敏感字段先脱敏再渲染；trace 只保存 digest 或脱敏摘要。
- 输出渲染结果计算 hash，并记录模板 hash、变量 schema 版本和脱敏模式。
- 模板不能执行任意代码、属性访问、循环或网络调用；只支持简单变量替换。
- 超过长度上限时失败，不做静默截断；若业务允许截断，必须使用有名称的
  truncation policy 并把截断量写入 trace。

当前 Agent Hub 对 context 使用标签边界，对 PII 有脱敏会话；Go Answer 限制
32 KiB context 和 2000 字符 query。这些是已有防线，但尚未统一成可验证的
template renderer 契约。

## 7. 运行时解析与缓存

建议缓存键：

```text
prompt_id
+ requested_alias
+ tenant_id
+ environment
+ product
+ variant
+ resolver_rules_version
+ model_family
+ language
```

解析结果再带不可变 `version` 与 `content_sha256`。约束：

- alias 发布/回滚后，通过事件使所有进程缓存失效；TTL 只能作为兜底。
- 同一请求只解析一次，后续模型调用复用同一快照，避免中途切换版本。
- 多副本必须读取同一持久化 registry；Redis/数据库不可用时不能无记录回退到
  进程内默认值。允许的 fallback 必须预配置、带版本并写入 trace。
- 请求显式固定版本时缓存键仍包含内容 hash；发现 hash 不一致立即失败。
- render cache 可以缓存最终文本，但键必须包含所有变量 digest 和脱敏模式。

## 8. 逐请求 Trace 与审计

每次模型调用至少记录：

| 字段 | 说明 |
| --- | --- |
| `trace_id`, `span_id`, `request_id` | 跨服务关联 |
| `prompt_id`, `prompt_version`, `content_sha256` | 不可变资产身份 |
| `requested_alias`, `resolved_alias`, `resolver_rule_id` | 为什么命中该版本 |
| `variant`, `experiment_id` | 灰度和实验归因 |
| `tenant_id`, `user_id_digest`, `product`, `environment` | 隔离与作用域 |
| `model`, `model_revision`, `temperature`, `max_tokens` | 输出条件 |
| `template_variables_digest` | 每个变量的脱敏 digest |
| `rendered_prompt_sha256` | 最终输入摘要 |
| `render_status`, `truncated_chars`, `missing_vars` | 渲染失败语义 |
| `input_tokens`, `output_tokens`, `latency_ms`, `cost` | 成本与性能 |
| `eval_run_id`, `dataset_version` | 离线或发布评测关联 |

禁止把 API Key、Authorization、完整个人信息或未脱敏长期记忆写入 trace。
审计事件应另外记录“发布、回滚、停用、豁免”操作，不得只依赖每个请求 span。

当前事实：

- Go `answer.generate` span 有 `prompt_name`、`prompt_version`。
- Agent Hub 的 `trace_events` 没有 prompt ID/version/hash。
- Agent Hub `usage` 记录 token；Langfuse 通用 span 可承载 metadata，但当前
  调用点没有统一注入上述字段。
- Code Learning `ai_calls` 记录模型和 token，但没有 prompt asset 版本。

## 9. 质量评估与晋升

提示词版本必须与：

- 数据集 ID/version/hash；
- RAG 运行 ID 和代码 commit；
- embedding/reranker/generator 模型与 revision；
- index collection/schema/built_at；
- RAGAS evaluator/version/model/prompt hash；
- 最终 report 和 baseline run ID；
- 发布时间、环境、租户和流量分桶；

建立多对多关联。报告中的每个 answer 样本保存实际 prompt 版本 hash，而不是
只保存实验组名。

晋升规则：

1. 候选版本先通过静态渲染、敏感信息和契约测试。
2. 在冻结数据集上做 shadow，不接收真实发布决策流量。
3. 双评和人工裁决达到一致性阈值。
4. 灰度阶段比较质量、拒答、引用、安全、延迟、成本。
5. 仅当指标无退化且至少一个目标指标显著改善时晋升 `production` alias。
6. 结果自动绑定 run ID 和审批单；手工改表格不能替代运行证据。

## 10. 回滚

### 10.1 只回滚提示词

```text
1. 把 production alias 从 version N 指回已验证 version N-1
2. 使 runtime cache 失效
3. 记录操作人、原因、旧/新 version 与 hash
4. 新请求立即使用旧版本；历史请求保留原版本 trace
5. 观察错误率、质量和成本，确认后关闭事件
```

不得修改 version N 的正文来“回滚”；回滚是 alias 变更。

### 10.2 只回滚代码

代码回滚后，提示词 registry 仍需兼容当前已发布版本。若旧代码不认识新变量
或新 schema，发布流程必须先禁用不兼容 alias，再回滚代码；历史版本和报告
不能删除。

### 10.3 实验失败

- 停止分桶，把 variant 流量归零。
- alias 回到 baseline 版本，必要时 disabled 候选版本。
- 保留失败样本、trace、模型响应和人工裁决。
- 对已经产生的回答按风险等级决定通知、纠正或重跑。

## 11. 从当前实现迁移

### 阶段 0：统一清单

- 把本文第 2 节盘点登记为 registry migration manifest。
- 为所有生产调用点分配 `prompt_id`，先补 version=`legacy-v1` 和内容 hash。
- 区分真正使用、已登记未使用、模型无提示词三类，禁止给 reranker 伪造版本。

### 阶段 1：旁路记录

- 保持现有常量和行为不变。
- 在模型调用处旁路记录 `prompt_id/version/hash/alias=legacy`。
- 从日志和测试确认所有调用均被覆盖；缺字段即阻断新能力发布。

### 阶段 2：持久化 registry 与单写

- 新增持久化资产表、版本表、alias 表、审批和审计表。
- 先迁移低风险回答、摘要、意图，再迁移 NL2SQL、judge 和安全拒答。
- Registry 默认开关按调用点灰度；旧常量仍是 fallback，但 fallback 发生必须
  记 trace 和告警。

### 阶段 3：发布治理

- 启用 alias、租户/环境覆盖、灰度、A/B 和 RAGAS 关联。
- Go in-memory registry 改为持久化 resolver 的客户端缓存；保留只读兼容 API。
- MCP prompt templates 改为从同一资产渲染，保留协议输出 shape。

### 阶段 4：旧路径退役

退役条件：

- 目标调用点连续稳定运行且有完整 trace；
- 回滚演练通过；
- 历史性能和结果可比；
- 旧常量没有未记录流量；
- 文档和测试已覆盖新契约。

满足后才删除硬编码常量。`AgentSpec.prompt` 的兼容期可以继续存在，但保存时
必须引用 prompt asset ID/version，或明确标记为 `unmanaged-overlay` 并限制
可发布范围。

## 12. 最小 P0 与验收

P0 只覆盖形成真实闭环所需的最小集合：

1. 为 P0 调用点建立持久化不可变版本、内容哈希和 `production` alias。
2. 所有 P0 模型调用在 trace 中记录 prompt ID/version/hash、模型、租户和
   rendered digest。
3. 支持 alias 原子切换、缓存失效和只回滚提示词。
4. 支持变量白名单、缺失/超限失败和敏感信息扫描。
5. 提示词版本与 RAGAS run/report 绑定，并可按版本对比。
6. 发布与回滚有审计、审批和紧急停用。

P0 调用点建议为：RAG answer、intent、query expansion、HyDE、memory extract、
summary、NexusFlow judge、Code Learning RAG answer/judge。NL2SQL、图抽取和
MCP 可在同一机制下紧随其后，不要求第一期同时做复杂 A/B。

验收证据：

- 同一逻辑名称下至少两个版本，旧版本发布后内容 hash 不变。
- 一个请求能按 `trace_id` 查到 prompt name/version/hash/alias/model/tenant。
- alias 回滚后新请求使用旧版本，历史请求仍显示原版本。
- 缺必需变量、未知变量、超长变量和敏感信息样本均失败关闭。
- 两次相同冻结输入的 RAGAS 报告可定位到相同 prompt hash；变更 prompt 后
  报告能显示差异并触发回归比较。
- 多副本同时读取时，发布事件完成前禁止无记录混读；测试覆盖缓存失效。

## 13. 相关文档

- RAGAS 完整闭环：
  [`rag-evaluation-closed-loop.md`](./rag-evaluation-closed-loop.md)
- 端到端关联和能力矩阵：
  [`rag-eval-prompt-traceability.md`](./rag-eval-prompt-traceability.md)
