# RAG 评测与提示词全链路关联

> 本文把 [`rag-evaluation-closed-loop.md`](./rag-evaluation-closed-loop.md) 与
> [`prompt-governance.md`](./prompt-governance.md) 连成一张实施图。它回答两个
> 问题：一次回答使用了哪些版本，以及某次评测失败应如何定位、门禁、晋升或
> 回滚。基线仍为 ERIS-46 的
> `bb187c26fcf46f2bae9d35cac325565f6f53b56a`。

## 1. 端到端架构

```mermaid
flowchart LR
  PA[提示词资产<br/>id + version + hash] --> ALIAS[发布 alias]
  ALIAS --> RESOLVE[请求解析与安全渲染]
  DS[冻结数据集<br/>id + version + hash] --> EVAL[评测运行]
  RESOLVE --> REQ[RAG 请求]
  REQ --> RET[检索 / 融合 / 重排]
  RET --> GEN[回答生成]
  GEN --> TRACE[trace / 审计<br/>request + prompt + model + index]
  TRACE --> SAMPLE[RAGAS 样本转换]
  EVAL --> SAMPLE
  SAMPLE --> JUDGE[固定 evaluator / judge]
  JUDGE --> REPORT[不可变指标报告]
  REPORT --> GATE{阈值 / 回归门禁}
  GATE -->|通过| PROMOTE[晋升 alias / baseline]
  GATE -->|失败| ALERT[告警 / 失败归因]
  ALERT --> ROLLBACK[回滚 alias / 代码 / index]
  PROMOTE --> TRACE
  ROLLBACK --> TRACE
```

图中的“提示词资产”和“数据版本”是两个独立控制面，不能用一个 Git commit
代替。代码 commit 只能说明模板文件或服务代码状态；运行时 alias、租户覆盖、
索引模型和外部 judge 版本都必须另有不可变标识。

## 2. 关联对象

| 对象 | 不可变标识 | 主要事实 |
| --- | --- | --- |
| 数据集版本 | `dataset_id + version + sha256` | query、expected contexts、reference answer、评审 |
| 提示词版本 | `prompt_id + version + content_sha256` | 模板正文、变量、适用模型、审批 |
| 发布别名 | `alias + scope + resolver_rules_version` | alias 当前指向哪个版本 |
| RAG 运行快照 | `run_id` | 检索/模型/索引参数、代码 commit、开始结束时间 |
| 请求 trace | `trace_id` | 一次真实请求的检索、回答、模型、prompt 和引用 |
| 评测报告 | `report_id + run_id` | 指标、阈值、失败、evaluator 和退出状态 |
| 发布决策 | `decision_id` | 准入、豁免、baseline 切换和审批 |

关系应能双向查询：

```text
dataset_version -> run_ids -> report_ids -> decision_ids
prompt_version  -> trace_ids -> run_ids -> report_ids -> decision_ids
request trace   -> prompt/model/index/dataset/run/report/decision
```

## 3. 当前追溯路径与缺口

### 3.1 当前可用证据

从一次回答出发，现有系统可以找到：

- 响应中的 `trace_id`、conversation/message ID 和 citations。
- 对话消息持久化的 citations、usage 和 `trace_events`；事件含 intent、stage、
  tool 等运行阶段。
- Gateway/Query 的 trace span，包括检索结果、延迟和部分模型路由信息。
- `rag_feedback` 中的评分、纠正答案、query/answer 文本和 cited chunk IDs。
- 演示运行的 `demo_selfcheck.json`、四组评测报告、浏览器 E2E 和 ERIS-46
  结果评论。

### 3.2 当前不能直接回答

仅凭当前生产数据，通常不能可靠回答：

- 这条回答实际使用哪个提示词内容，而不是代码当前常量。
- 该提示词是否经过审批，属于哪个 alias/variant。
- 这次回答与哪一次 RAGAS report 的哪个样本对应。
- evaluator 的模型 revision、judge prompt hash 和双评一致性。
- 当前检索索引由哪个 embedding/reranker revision 构建。
- 某次阈值失败是否有人豁免，而非被跳过或服务不可用。

原因是：

- Agent Hub 的 prompt 是硬编码常量，`trace_events` 没有 prompt asset 字段。
- Go registry 只有 Answer 路径记录 name/version，没有 content hash。
- 评测 `/v1/chat` 调用与线上请求不是同一可复用 run snapshot。
- 报告保存在本地且没有 `run_id` 与 trace IDs 列表。

## 4. 目标查询示例

问题：“回答 `msg-123` 用了哪个提示词、模型、数据集和评测配置？”

目标解析步骤：

1. 从 message 读取 `trace_id=tr-abc`、citations 和 response digest。
2. 查 trace root，得到 prompt ID/version/hash、alias/variant、model/revision、
   embedding/reranker、index collection、tenant/product/language。
3. 由 trace 的 `run_id` 查 RAG run snapshot 和 dataset version/hash。
4. 由 run 查 report；report 中 `case_id` 和 response hash 与本条回答一致。
5. 由 report 查 evaluator name/version/model/prompt hash、指标和阈值。
6. 由 report 查 baseline 与 decision，确认当时是否通过、豁免或回滚。
7. 返回一个审计视图：输入版本、渲染摘要、上下文 chunk IDs、引用、各阶段
   span、指标、失败原因和审批人。

如果任一必要 ID 缺失，视图必须显示 `lineage_incomplete`，不能根据“当前代码
默认值”补猜历史版本。

## 5. 能力矩阵

| 能力 | 当前 | 缺口 | 目标 | 优先级 | 依赖 | 最小可交付 | 验收方法 | 阶段 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 数据版本与泄漏控制 | 120 条、manifest 和双阶段检查已有；双人独立评审缺失 | 无不可变 dataset version/sha、reference answer/expected contexts 不全 | 每版数据集有 hash、评审和分歧裁决，查询与索引隔离 | P0 | golden/manifest | 新 dataset schema + 120 条迁移报告 + 双人评审记录 | 重复 ID/泄漏/引用校验通过；两名评审记录存在 | S0–S1 |
| 真实 answer/judge 评分 | 自研 judge 可真实调用；ERIS-46 检索指标真实 | 非 RAGAS；缺 answer correctness 与双评校准 | 固定 RAGAS evaluator + judge，双评/裁决完整 | P0 | 数据集补齐、服务密钥 | RAGAS converter + shadow report + 30 条校准 | 120 样本 scored 或明确 invalid；errors=0；一致性达标 | S2 |
| 模型与 prompt 版本锁定 | Go Answer 记录 name/version；其余硬编码 | 没有内容 hash、alias、模型 revision 和 judge prompt hash | 请求 trace 锁定 prompt/model/index/evaluator | P0 | 持久化 registry、trace 扩展 | P0 prompt assets + resolver + trace metadata | 任一历史回答可查到不可变版本/hash | S1–S2 |
| 报告持久化和回归对比 | 本地 JSON、阈值退出码已有 | 无 run_id、commit/versions、历史 baseline、trace 列表 | 不可变报告存储 + baseline 链 + 分层对比 | P0 | run manifest、对象存储/DB | 保存 raw/manifest/report，建立首条 baseline | 两次运行可按指标和环境比较；报告 hash 可复核 | S2–S3 |
| CI 与真实环境分层 | CI 跑离线单测；真实全栈/模型人工证据存在 | 没有集中状态表达 pass/skip/not-run | CI、nightly、pre-release 各自明确边界 | P0 | run manifest | 状态表和独立 workflow/job 定义 | mock/单测不得标成真实 RAGAS；真实 job 产物可下载 | S3 |
| Prompt 不可变版本、alias、审批、灰度、回滚 | 仅 Go in-memory latest-wins；AgentSpec prompt 可覆盖 | 全部治理能力缺失 | draft→candidate→approved→published→deprecated + alias/variant | P0 核心，P1 灰度 | 持久化 registry、审计 | 版本不可覆盖、production alias 原子切换、紧急 disabled | 发布/回滚演练；历史 trace 不漂移 | S1–S4 |
| 全链路 trace 与租户隔离 | trace_id、检索 stage、citations、租户 header 已存在 | prompt/model/index/dataset lineage 缺失；跨语言字段不统一 | 统一 trace schema，所有 P0 调用带脱敏 lineage | P0 | 各调用点改造 | trace fields schema + span helper + e2e 关联 | 可从 message 追到 report；无 prompt 字段即测试失败 | S1–S3 |
| 审计、权限与敏感数据 | 反馈、审计日志、PII 脱敏和 RBAC 已有局部实现 | prompt/trace 无统一权限、保留和脱敏策略 | lineage/审计与普通用户可见数据分层；敏感内容 digest | P0 | 权限模型、trace schema | 查看权限、保留期、PII allowlist、审计事件 | 非授权用户不可读；日志扫描无 key/个人信息 | S1–S3 |
| 失败语义、告警和人工豁免 | 脚本退出码 0/1/2；单样本 judge error 可继续 | pending/skip/服务故障容易被误读；无豁免单 | 独立状态机、阻断范围和限时审批豁免 | P1 | 报告/门禁/审计 | error taxonomy + alert payload + waiver object | skip/not_run/error 永不显示 pass；豁免可到期 | S3–S4 |

## 6. P0 最小集合

P0 的目标是形成“真实闭环 + 可回滚治理”的最小集合，不追求一次覆盖所有
模型参数或复杂 A/B：

1. 冻结 120 条数据集并通过 schema、泄漏和双人评审。
2. 运行清单锁定代码、数据、检索配置、embedding、reranker、generator、
   index 和 evaluator。
3. P0 提示词拥有不可变版本、内容 hash、production alias 和逐请求 trace。
4. 自研指标与真实 RAGAS shadow 在同一报告并列，失败样本带 trace 和归因。
5. 建立 baseline、逐项门禁和“错误/未运行不等于通过”的状态机。
6. alias 和 baseline 都能原子回滚，历史报告与请求版本不变。

P1 补齐审批工作流、多租户 override 的管理界面、自动告警、限时豁免和灰度
A/B。P2 再考虑跨提供方自动晋升、成本优化和更大规模分层评测。

## 7. 实施顺序

### S0：冻结与证据整理

- 记录 ERIS-46 commit、120 条数据、四份报告摘要和评审缺口。
- 将现有 prompt 常量、模型调用和 trace 字段生成 migration inventory。
- 为每个逻辑 prompt 建 `legacy-v1` 资产记录，不改变运行行为。

退出条件：所有 P0 调用点都有 owner、逻辑名称和内容 hash；未使用项单独标记。

### S1：可观测与治理骨架

- 持久化 prompt version/alias/approval 表。
- 在模型调用处旁路记录 prompt lineage，使用 feature flag。
- 扩展 span 字段，统一 NexusFlow 与 Code Learning 的字段名。

退出条件：任一新请求可以显示 prompt/version/hash、model、tenant、index 和
dataset 候选版本；旧行为不变。

### S2：RAGAS shadow

- 冻结 dataset v1，转换 chat/search/citation 为 RAGAS samples。
- 固定 evaluator，双评并做人工校准。
- 同一批数据并行跑旧规则和 RAGAS shadow，只观察不阻断。

退出条件：转换完整率、错误率、双评一致性达标；报告可由 run ID 复现。

### S3：门禁与报告

- 建立 baseline、阈值比较和失败归因。
- 引入 `passed/threshold_failed/execution_failed/not_run/waived`。
- 把 report/run ID 写回发布审计和请求 trace 关联。

退出条件：门禁失败真实阻断；服务不可用、skip、缺字段不会显示通过。

### S4：发布与回滚

- 启用 production alias、审批、禁用和回滚。
- 按风险等级迁移 RAG answer、意图、NL2SQL、judge 和安全拒答。
- 做一次代码回滚和一次 prompt-only 回滚演练。

退出条件：两种回滚互不覆盖，历史 trace/report 保持可查。

### S5：灰度与优化

- 启用租户/环境 override、A/B 和自动停止条件。
- 根据 RAGAS、安全、延迟和成本共同决定晋升。

退出条件：实验失败可自动停止，baseline 不被实验自动改写。

## 8. 回滚矩阵

| 变更 | 首选回滚 | 保留证据 | 禁止动作 |
| --- | --- | --- | --- |
| 提示词内容 | alias 指回已验证版本并失效缓存 | 旧/新版本、hash、发布单 | 覆盖版本正文 |
| 数据集 | 把门禁/baseline 指回旧冻结版本 | 新版本和转换失败样本 | 删除新数据或改历史报告 |
| 代码 | Git revert 对应 commit，必要时先停不兼容 alias | CI/trace/report/commit | 强推或覆盖他人提交 |
| 模型/索引 | 把 alias 指回旧模型版本，按旧 fingerprint 重建 | 模型 revision、index built_at | 让新向量与旧模型混用 |
| evaluator/judge | 门禁读取旧 evaluator 版本 | 原始 judge 响应与校准结果 | 把失败样本改成跳过 |
| 发布决策 | 撤回 decision，恢复到上一 baseline | 豁免、审批、告警和失败样本 | 删除 trace 或重写报告 |

文档本身无需专用回滚工具，可直接 revert 本次提交。必须保留新文档、schema
和示例以支持历史审计，不能通过删除文档隐藏未实现项。

## 9. 验收清单

- 从评测集、运行配置、RAGAS 评分、报告、门禁到回滚，读者无需口头补充即可
  完成一次闭环。
- 从任一被选中回答可回答“哪个提示词版本、哪个模型、哪个数据集、哪个评测
  配置”，并找到 trace/审计字段。
- 每个现状判断可追溯到 ERIS-46 结果或当前仓库文件。
- 每个计划项都标明未实现，不把 mock、离线单测、静态示意写成真实能力。
- 数据、提示词、模型、索引和报告没有互相矛盾的版本来源。
- Mermaid 语法可通过现有 Markdown 渲染；本地链接、命名、敏感信息和 JSON
  示例验证通过。
- 结果明确区分本地静态/单测、真实服务、真实模型评测和 GitHub Actions。
