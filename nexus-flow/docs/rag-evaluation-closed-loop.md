# RAGAS 完整闭环补齐设计

> 适用范围：NexusFlow RAG 检索、回答与评测主链，以及 Code Learning 的 RAG
> 检索评测复用点。基线为 ERIS-46 完成后的 `origin/main`
> `bb187c26fcf46f2bae9d35cac325565f6f53b56a`。
>
> 状态说明：ERIS-46 已验证 120 条无答案泄漏的合成金标、真实 embedding、
> reranker、混合检索和可复现指标；当前仓库没有启用真实 RAGAS 执行器，也没有
> 固定 evaluator、版本化运行清单、跨运行基线比较或发布门禁。本文把已验证能力
> 作为上游事实，把 RAGAS 闭环剩余部分写成可实施、可验收的目标方案。

## 1. 结论先行

当前已经具备 RAGAS 闭环的“输入侧”和“规则评测侧”，但还不能称为 RAGAS
完整闭环：

- ERIS-46 已产出 120 条金标、13 篇确定性演示文档、真实 `BAAI/bge-m3`
  embedding 和可选 `BAAI/bge-reranker-v2-m3` 重排结果；应直接复用这些真实
  输入，不再生成第二套演示数据。
- [`eval/rag_eval.py`](../eval/rag_eval.py) 已实现 Recall@k、MRR、nDCG@k、
  引用有效性、引用精确率、无答案拒答率和租户隔离率。
- [`eval/judge.py`](../eval/judge.py) 已实现自研 LLM-as-judge，输出
  faithfulness、relevancy、completeness；它没有使用 RAGAS 库，也没有计算
  RAGAS 的 context precision、context recall 和 answer correctness。
- 运行报告写入被 Git 忽略的本地 JSON，缺少不可变运行 ID、代码 commit、
  prompt/index/reranker 版本、开始结束时间、失败数和退出码。
- CI 当前只稳定执行数据、指标算法和归因单测；真实服务评测与真实模型 judge
  属于人工运行。不能把单测、跳过项或服务不可用写成 RAGAS 通过。
- 金标只完成双阶段内部编写/一致性检查，`human_reviewers` 仍为空。ERIS-46
  因此保持 `blocked`；本文沿用其真实局部结果，不把待评审数据写成完成验收。

最小 P0 目标是形成一条真实、可关联、可回滚的闭环：

```text
冻结数据集与来源
  -> 冻结被测运行快照
  -> 真实回答、contexts、citations
  -> 固定 evaluator 和 prompt
  -> 计算与重试
  -> 不可变报告
  -> 阈值门禁和基线对比
  -> trace/审计/人工接受或回滚
```

## 2. ERIS-46 已验证输入

### 2.1 数据与运行边界

唯一演示数据清单是
[`examples/demo/manifest.json`](../examples/demo/manifest.json)，版本
`2026.12.1`。它记录 13 篇文档：12 篇主租户文档和 1 篇隔离租户负样本，覆盖
Markdown、CSV、确定性 PDF、多跳、版本冲突、租户负样本、安全运维和不可回答
问题。问题集位于 [`eval/golden.jsonl`](../eval/golden.jsonl)，共 120 条。

评测脚本用 manifest 把逻辑文档 ID 解析为索引侧 `file_name`，避免把文档原文
直接塞进 query。当前类别包括 `exact_fact`、`paraphrase`、`multihop`、
`table`、`version_conflict`、`tenant_negative`、`unanswerable`、
`security_ops` 和 `pdf_faq`。

ERIS-46 的一键演示、18 项 RAG 自检和浏览器证据分别见
[`rag-demo-acceptance.md`](./rag-demo-acceptance.md) 与
[`docs/e2e-scenarios/23-rag-demo-acceptance.md`](../../docs/e2e-scenarios/23-rag-demo-acceptance.md)。
这些结果证明当前全栈可运行，不等同于 RAGAS 标准指标已经通过。

### 2.2 可复现指标

ERIS-46 在 `k=5` 时得到的本地合成语料结果如下：

| 模式 | Recall@5 | MRR | nDCG@5 | 引用精确率 | 无答案拒答率 | 租户隔离 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Keyword | 0.915094 | 0.938679 | 0.890881 | — | — | 1.000 |
| Semantic | 0.959119 | 0.906289 | 0.880930 | — | — | 1.000 |
| Hybrid | 0.941824 | 0.927201 | 0.915943 | — | — | 1.000 |
| Hybrid + rerank + chat | 0.951258 | 0.962579 | 0.977497 | 0.824561 | 0.928571 | 1.000 |

Hybrid + rerank 的引用有效性为 `1.000`，正文引用标记率为 `0.963303`。四组
报告均未触发当时配置的阈值。该结果是合成演示语料上的可复现结果，不是生产
语料质量承诺，也不能替代双人独立金标评审。

## 3. 目标闭环

```mermaid
flowchart LR
  D[冻结评测集 vN] --> R[冻结 RAG 运行快照]
  P[提示词不可变版本] --> R
  R --> O[回答 / contexts / citations]
  O --> A[样本转换与校验]
  D --> A
  A --> J[固定 evaluator / judge]
  J --> M[指标计算与重试]
  M --> S[不可变报告 vN]
  S --> G{阈值与回归门禁}
  G -->|通过| T[trace / 审计 / 发布决策]
  G -->|失败| F[失败样本归因]
  F --> H[人工复核 / 豁免 / 回滚]
  T --> N[新 baseline]
```

关键约束：

1. 数据集、运行配置、evaluator 和 prompt 都必须有不可变 ID 与内容摘要。
2. evaluator 缺失、超时、解析失败或样本字段不完整时，该样本状态是失败或
   未运行；不能用默认 `0`、`1` 或跳过状态填充。
3. 报告是只追加记录；baseline 只由显式审批动作切换，不能由“最新一次运行”
   自动覆盖。
4. 每次发布决策必须能从报告 `run_id` 回到请求 trace、提示词版本、模型版本、
   数据集版本和代码 commit。

## 4. 版本化评测集

### 4.1 当前格式

当前 [`eval/golden.jsonl`](../eval/golden.jsonl) 每行一个 JSON 对象，由
`rag_eval.Case` 读取：

| 字段 | 当前用途 | 目标要求 |
| --- | --- | --- |
| `id` | 唯一查询 ID | 必须全局唯一且在数据集版本内不可复用 |
| `query` | 用户问题 | 不得直接复制索引正文或答案句 |
| `relevant_ids` | 期望命中文档 | 可细化为 expected contexts |
| `answerable` | 是否可回答 | 必填语义标签 |
| `forbidden_ids` | 租户负样本禁止命中文档 | 必填于隔离测试 |
| `kb` / `kb_id` | 逻辑或真实知识库 | 记录运行解析前后值 |
| `filters` | 检索过滤条件 | 纳入运行配置摘要 |
| `category` | 场景分类 | 纳入分层报告 |

当前格式没有 `expected_contexts`、`reference_answer`、`language`、
`tenant_id`、`dataset_version` 和 reviewer/裁决字段。Target schema 必须补齐，
并保留旧字段读取适配器，避免 ERIS-46 数据一次性失效。

### 4.2 目标样本契约

```json
{
  "schema_version": "rag-eval-case/v1",
  "dataset_id": "ascent-rag-acceptance",
  "dataset_version": "2026.12.2",
  "id": "q065",
  "query": "当前版本重排超时配置是几秒？",
  "language": "zh-CN",
  "scene": "version_conflict",
  "tenant_id": "code_learning",
  "kb_id": "${demo_main}",
  "answerable": true,
  "expected_contexts": [
    {
      "document_id": "nf-release-v2",
      "required": true,
      "evidence": "当前版本使用 1.2 秒重排超时"
    }
  ],
  "reference_answer": "当前版本默认重排超时为 1.2 秒。",
  "forbidden_contexts": [],
  "review": {
    "status": "approved",
    "reviewers": ["reviewer-a", "reviewer-b"],
    "disagreements": [],
    "adjudication": ""
  }
}
```

`reference_answer` 必须依据 expected contexts 编写；不可回答样本的
`reference_answer` 固定表达“知识库无依据”，不得给模型暗示一个不存在的事实。

### 4.3 版本与泄漏控制

- `dataset_id` 表达长期主题，`dataset_version` 使用不可变语义版本；内容哈希
  同时记录到运行清单和报告。
- 查询、金标、manifest 和索引使用不同目录与不同版本号。查询只引用逻辑 ID，
  运行前再解析为索引 ID。
- 新增或修改样本必须经过“编写”和“独立复核”两个角色。复核人看不到另一位
  的评分时可降低锚定偏差；分歧和裁决必须落库。
- 发布前执行重复 ID、空查询、可回答/不可回答标签冲突、expected/forbidden
  重叠、引用不存在、答案句泄漏和 manifest 解析检查。
- 数据集一变即产生新版本；不得原地覆盖历史版本。旧版本至少保留到对应上线
  决策被审计关闭。

## 5. 运行快照与样本转换

### 5.1 运行清单

目标运行清单 schema 位于
[`schemas/ragas-run.schema.json`](./schemas/ragas-run.schema.json)，示例位于
[`schemas/ragas-run.example.json`](./schemas/ragas-run.example.json)。必填字段：

| 分组 | 字段 | 说明 |
| --- | --- | --- |
| 身份 | `run_id`, `started_at`, `finished_at`, `status` | 不可变运行身份与真实生命周期 |
| 代码 | `code.commit`, `code.dirty`, `code.image_digest` | 工作树必须 clean；镜像摘要用于服务型运行 |
| 数据集 | `dataset.id`, `version`, `sha256`, `sample_count` | 冻结输入和样本数 |
| RAG 运行 | `rag.routes`, `top_k`, `score_threshold`, `filters`, `kb_ids` | 实际被测检索配置 |
| 模型 | `models.embedding`, `models.reranker`, `models.generator` | 名称、revision、维度或摘要 |
| 提示词 | `prompts[].name`, `version`, `content_sha256`, `alias` | 实际请求使用的不可变资产 |
| 索引 | `index.collection`, `index.schema_version`, `index.built_at` | 防止拿旧向量冒充新配置 |
| evaluator | `evaluator.name`, `version`, `model`, `prompt_sha256`, `temperature`, `seed` | 固定评分器 |
| 执行 | `command`, `timeout_seconds`, `retry_policy`, `cache_policy` | 可复跑和成本边界 |
| 结果 | `sample_count`, `passed`, `failed`, `errors`, `skipped`, `exit_code` | 失败与未运行必须分开 |
| 产物 | `report.path`, `report.sha256`, `trace.query_ids` | 报告与 trace 关联 |

运行清单只描述一次真实尝试。重试必须产生新的 `run_id` 并通过
`retry_of_run_id` 关联，不能在原记录上覆盖开始、结束或退出码。

### 5.2 从当前脚本生成标准样本

现有 `/v1/chat` 返回 `answer`、`citations`、`trace_id`；检索报告还保存
`relevant`、`retrieved` 和指标。目标适配层应做以下映射：

| RAGAS 输入 | NexusFlow 来源 | 校验 |
| --- | --- | --- |
| `user_input` | golden 的 `query` | 必须与冻结数据集完全一致 |
| `response` | chat 的 `answer` | 空回答不得记为通过 |
| `retrieved_contexts` | chat citations 的 `content`，或明确标注的 search chunks | 必须与 trace 中 chunk IDs 一致 |
| `reference` | golden 的 `reference_answer` | answer correctness 必需；缺失时该指标为 not-run |
| `reference_contexts` | golden 的 `expected_contexts` | context recall 必需；逻辑 ID 在运行前解析 |

转换后先做逐样本校验，再调用 evaluator：

- 缺 `response`、contexts 或 reference 时，样本状态为 `invalid_input`。
- citation 的 chunk 不在本次 trace 中时，状态为 `trace_mismatch`。
- 可回答样本没有 expected context 时，数据集校验失败，整次运行不得开始。
- 不可回答样本不能把空 contexts 改写成 positive sample；拒答是独立指标。

示例契约可以直接校验 JSON：

```bash
python -m json.tool nexus-flow/docs/schemas/ragas-run.example.json >/dev/null
python -m json.tool nexus-flow/docs/schemas/prompt-asset.example.json >/dev/null
```

## 6. 指标映射

### 6.1 RAGAS 标准指标

| RAGAS 指标 | 评估对象 | 必需输入 | 当前等价能力 | 状态 |
| --- | --- | --- | --- | --- |
| Faithfulness | 回答是否由 contexts 支撑 | response, contexts | `judge.py.faithfulness` | 自研近似，非 RAGAS |
| Answer relevancy | 回答是否直接回应问题 | user_input, response | `judge.py.relevancy` | 自研近似，非 RAGAS |
| Context precision | 相关 context 是否排在前面且噪声少 | user_input, contexts, reference contexts | `rag_eval.py` nDCG/引用精确率 | 可从现有标签推导，未用 RAGAS 命名 |
| Context recall | 回答所需证据是否都被召回 | reference/reference contexts, contexts | `rag_eval.py` Recall@k | 文档级近似，非 context 级标准实现 |
| Answer correctness | 回答与参考答案的一致性和完整性 | user_input, response, reference | `judge.py.completeness` | 只覆盖部分语义，缺 reference |

标准指标计算前统一规范化到 `[0,1]`，同时在报告中保留原始分值、量纲、样本数
和 evaluator 版本。Code Learning 当前 judge 使用 `0..10` 整数，接入时必须显式
除以 10 并记录 `scale=0..10 -> 0..1`；不能与 NexusFlow 的 `0..1` 直接混算。

### 6.2 项目自定义指标

| 指标 | 作用 | 不能替代的指标 |
| --- | --- | --- |
| Recall@k | 标注文档是否进入前 k | 不能证明回答忠实 |
| MRR | 首个相关结果的排名质量 | 不能衡量多证据覆盖 |
| nDCG@k | 二值相关性下排序质量 | 不能替代 context precision 的标准定义 |
| 引用精确率 | 实际引用中与金标相关的占比 | 不能证明所有结论都被引用支持 |
| 引用有效性 | citation 是否含有效 `chunk_id` | 只验证结构，不验证语义 |
| 无答案拒答率 | 不可回答问题是否被拒绝 | 不能代表全部 answer correctness |
| 租户隔离率 | 禁止文档是否零命中 | 是安全门禁，不是质量均分 |

检索指标和生成指标必须分开报告。可以生成综合 dashboard，但门禁不能用一个
加权总分掩盖租户隔离、引用结构或 evaluator 执行失败。

## 7. Evaluator 与 Judge 治理

每个 evaluator/judge 必须固定以下内容：

- `name`、不可变 `version`、模型提供方与模型名、模型 revision 或发布日期。
- system/user prompt 的逻辑名称、版本和 SHA-256；不允许运行时无记录拼接。
- `temperature`、`top_p`、`seed`、最大输出 token、响应格式。
- 每个请求超时、总运行超时、最大并发、重试次数和退避策略。
- 缓存键和 TTL；缓存键至少包含样本 ID、响应哈希、contexts 哈希、reference
  哈希、evaluator 版本和 prompt 哈希。
- 成本预算：输入/输出 token 上限、单样本成本上限、整次运行成本上限。
- 解析失败、拒绝回答、JSON 不完整和服务不可用时的错误语义。

当前 [`eval/judge.py`](../eval/judge.py) 在 `temperature=0` 下请求 JSON，请求
超时默认 60 秒；单样本异常会写入 `error` 并继续。报告聚合只平均已评分样本，
同时记录 `errors`。这是可用的失败隔离，但还没有每请求重试、缓存、模型版本
或 judge prompt 哈希。目标实现必须保留“errors 不进入均值”的规则，并在门禁
中要求 `errors=0` 或显式人工豁免。

### 7.1 单评、双评与分歧

- 开发调试可用单评，但报告标记 `review_mode=single`，不能直接作为发布证据。
- 发布门禁默认双评：两个独立 evaluator 版本或两个独立模型/提供方对同一
  样本评分。
- 数值评分差异大于配置容忍度（建议初始 `0.10`）时进入分歧样本；分类判断用
  Cohen's kappa，目标不低于 `0.70`。
- 第三评审或人工裁决只处理分歧样本；裁决结果记录 reviewer、理由、时间和
  最终分值。
- 上线前用至少 30 条已人工裁决样本校准。报告 MAE、偏差方向、Spearman 相关
  和分歧率；未达校准线的 judge 只能用于观察，不能作为阻断门禁。

### 7.2 缺失字段

缺 response、reference、expected context 或 evaluator 输出时，不得生成分数。
样本状态使用 `invalid_input`、`evaluator_error` 或 `not_run`；整次门禁状态
使用 `execution_failed` 或 `not_run`，不能使用 `pass`。

## 8. 结果持久化与版本化报告

当前本地报告示例：

- [`eval/rag_eval.py`](../eval/rag_eval.py) 输出 `config`、`metrics`、
  `thresholds`、`failures`、`failure_samples` 和逐样本结果。
- [`eval/judge.py`](../eval/judge.py) 输出 `generated_at`、模型配置、
  `metrics`、`thresholds`、`failures` 和逐样本评分。
- 这些文件位于 Git 忽略的 `eval/report*.json` / `eval/judge_report.json`，
  适合本地调试，不适合作为长期发布 SSOT。

目标存储分两层：

1. 运行事实源：对象存储或数据库保存不可变 run manifest、raw samples、标准
   report 和 evaluator 原始响应；对象键包含 `run_id`。
2. 发布索引：PostgreSQL 保存 `run_id`、dataset/model/prompt/index 版本、
   门禁状态、baseline 指针、审批和 trace 索引，支持跨运行查询。

报告至少包含：

```json
{
  "schema_version": "rag-report/v1",
  "run_id": "rag-20261209-0001",
  "status": "threshold_failed",
  "dataset": {"id": "ascent-rag-acceptance", "version": "2026.12.2", "sha256": "..."},
  "config_sha256": "...",
  "evaluator": {"name": "ragas", "version": "...", "judge_model": "..."},
  "metrics": {},
  "thresholds": {},
  "failures": [],
  "samples": {"total": 120, "scored": 120, "failed": 0, "skipped": 0},
  "baseline_run_id": "rag-20261201-0003",
  "decision": {"status": "blocked", "approved_by": "", "reason": ""},
  "trace": {"query_ids": [], "trace_ids": []}
}
```

逐样本记录必须包含 `case_id`、`trace_id`、context IDs、answer hash、reference
hash、各指标原始值与规范化值、错误类别和简短原因。完整回答正文按敏感数据
策略决定是否落库；即使不保存正文，也必须保存可复核哈希和 trace。

### 8.1 Baseline 更新

- 初次 baseline 由人工选择一次全绿、双评通过、数据双人评审完成的运行。
- 后续运行自动与当前 baseline 比较每项指标、分层指标、错误率和成本。
- 指标改善且无安全指标退化时，评审人显式把新运行设为 baseline。
- 任何租户隔离失败、evaluator error 或数据版本变化都不自动晋升 baseline。
- 回归基线不可覆盖；报告通过 `baseline_run_id` 形成链。

## 9. CI、PR、Nightly 与发布前边界

| 运行面 | 必须稳定离线 | 真实模型/服务 | 触发方式 | 可阻断范围 |
| --- | --- | --- | --- | --- |
| CI | JSONL/schema 校验、指标数学、失败状态、报告序列化、链接/命名门禁 | 否 | 每次 push/PR | 代码、数据格式、确定性单测失败 |
| PR 评测 | 可运行 mock evaluator 的流水线契约测试 | 默认否 | PR 需要时 | 不得以 mock 分数宣称质量通过 |
| Nightly | 固定 Compose、固定模型缓存、真实 RAGAS + 双评 | 是 | 定时或人工补跑 | 回归、成本、显著质量退化 |
| 发布前 | 冻结 commit/镜像/index/prompt 的完整真实运行 | 是，必须人工确认配额 | 人工审批 | 可阻断发布；pending/skip/error 均非通过 |

GitHub Actions 当前 `repository-checks` 只运行 RAG 离线单测，不启动真实
embedding、reranker、gateway 或 judge。真实服务型评测应使用独立 workflow/job，
需要缓存模型、固定镜像和明确预算，不能把现有单测 job 改名后冒充完整评测。

## 10. 门禁、失败语义与豁免

### 10.1 状态机

```mermaid
stateDiagram-v2
  [*] --> not_started
  not_started --> running
  running --> passed: 全部检查通过
  running --> threshold_failed: 指标低于阈值
  running --> execution_failed: 服务/模型/解析失败
  running --> not_run: 必需依赖缺失
  threshold_failed --> waived: 人工风险接受
  threshold_failed --> failed: 无有效豁免
  execution_failed --> failed
  not_run --> failed
  waived --> passed: 豁免有效且范围允许
```

门禁结果只有 `passed` 可进入发布。`waived` 必须单独展示豁免人、理由、到期时间、
影响指标和补偿措施；它不能把原始报告改写为通过。

### 10.2 阻断范围

- `tenant_isolation_pass_rate < 1.0`：一律阻断，不允许质量豁免。
- 引用有效性、trace 关联、evaluator 执行完整性和数据集完整性失败：阻断。
- faithfulness、answer relevancy、context precision/recall、answer correctness
  低于阈值：阻断；仅可由有权限的负责人做限时豁免。
- 成本或延迟超预算：按环境决定阻断或告警；生产发布默认阻断。
- 数据/模型/prompt 版本与运行清单不一致：执行失败，不进入指标比较。
- 告警必须链接 `run_id`、失败样本、trace 和责任人；仅发一条“评测失败”文本
  不满足验收。

## 11. 从当前脚本迁移到 RAGAS

### 阶段 0：冻结现状

- 保留 `rag_eval.py` 和 `judge.py`，为它们增加标准化的 run manifest 导出。
- 冻结 ERIS-46 120 条数据和 commit；不修改其指标来“适配”新框架。

### 阶段 1：双写适配器

- 新增 RAGAS dataset converter，读取 golden、manifest、chat/search trace 和
  citation 正文。
- 同一批样本同时跑现有规则指标和 RAGAS shadow 指标，只观察、不阻断发布。
- 报告并列展示旧指标和新指标，记录样本映射失败。

### 阶段 2：门禁接管

- 固定 RAGAS、judge 模型、prompt 和依赖版本；双评一致性达到校准线。
- RAGAS 指标与项目安全/引用门禁共同构成发布检查，不替代租户隔离和 trace
  完整性检查。
- 建立 baseline 和逐项回归比较。

### 阶段 3：旧路径退役

- 只有在连续多个发布周期结果一致、回滚演练通过后，才移除旧 judge 的阻断权。
- 保留旧脚本读取历史报告至少一个稳定版本周期；退役条件是新的 converter 和
  报告测试全部通过，不是“RAGAS 已安装”。

### 兼容与回滚

- 旧字段 `relevant_ids` 映射到 `expected_contexts`；无法映射的旧样本进入
  quarantine，不静默删除。
- 0..10 和 0..1 分制在适配层显式规范化，原始值始终保留。
- 回滚到旧评测器时，保留新 run manifest 与报告；不得删除或覆盖历史，只切换
  发布门禁读取的 evaluator 版本。
- 代码回滚不能回滚数据/模型/提示词事实；必须另行把 release alias 指回批准
  版本，并记录原因。

## 12. 最小实施与验收

### P0

1. 补齐可回答样本的 `reference_answer`、`expected_contexts`，完成双人评审和
   分歧裁决。
2. 实现 run manifest 与 RAGAS converter，所有 120 条样本可转换或明确进入
   quarantine。
3. 固定一个 RAGAS evaluator/judge 版本、prompt 哈希、随机性和超时/预算。
4. 将五项 RAGAS 指标、现有安全/引用指标写入同一不可变报告。
5. 建立 baseline、逐项回归门禁和失败样本归因。
6. 每份报告能从 `run_id` 追到代码 commit、数据集、prompt、model、index 和
   request trace。

### 验收命令

```bash
# 离线结构与指标算法
cd nexus-flow
python -m unittest discover -s eval -p 'test_*.py' -v

# 文档与 JSON 示例
cd ..
python scripts/check-docs.py
python -m json.tool nexus-flow/docs/schemas/ragas-run.example.json >/dev/null
```

真实 RAGAS 运行属于目标实现，当前仓库没有可执行入口。实施完成前，结果评论
必须写成“RAGAS 未运行”，而不是截取自研 judge 或规则单测作为 RAGAS 通过。

## 13. 相关文档

- 一键演示与当前检索评测：
  [`rag-demo-acceptance.md`](./rag-demo-acceptance.md)
- 提示词资产、发布、回滚与运行时治理：
  [`prompt-governance.md`](./prompt-governance.md)
- 端到端关联、能力矩阵与实施阶段：
  [`rag-eval-prompt-traceability.md`](./rag-eval-prompt-traceability.md)
