# 版本化人格演化

ERIS-10 把一次性“飞升”写入替换为可审查状态机：

```text
material upload -> classified RAG evidence -> persona draft diff
-> human approval -> immutable version -> conversation
-> cited reflection proposal -> explicit rollback
```

NexusFlow 负责文档入库、检索、生成和长期记忆。数字人后端负责审批门禁、人格校验、
版本台账和本地激活步骤。

## API 流程

所有演化路由要求管理员会话，并与 `ldt-mvp` 其他部分使用相同的回环控制面安全。
融合模式下，NexusFlow 客户端缺失或上游失败返回既有结构化
`CAPABILITY_UNAVAILABLE` / HTTP 503 响应。

| 步骤 | 端点 | 结果 |
| --- | --- | --- |
| 入库 | `POST /ascend/evolution/materials` | 把 Markdown 来源上传到 NexusFlow，分类为 `identity_fact`、`values`、`experience`、`relationship`、`style`、`knowledge` 中一项或多项，并记录任务 ID。 |
| 抽取 | `POST /ascend/evolution/materials/{id}/extract` | 只按 `task_id` 搜索该材料的 chunk，要求 NexusFlow 返回严格 JSON 证据，逐条对照检索 chunk 校验引用，并附加来源、分数和置信度。 |
| 草稿 | `POST /ascend/evolution/drafts` | 生成 Diff，不改变活动人格。证据可以提议身份、声音、价值观和叙事；服务器始终恢复当前边界、记忆策略、Profile 和外观。 |
| 发布 | `POST /ascend/evolution/drafts/{id}/publish` | 要求显式批准，拒绝过期基线 checksum，快照活动状态，写入已批准记忆/叙事，并追加不可变版本。 |
| 反思 | `POST /ascend/evolution/reflections` | 检索带引用的对话后记忆/知识，并保存差异提案，绝不改变活动人格。 |
| 审阅反思 | `POST /ascend/evolution/reflections/{id}/draft` | 把反思转换为另一个可审查草稿。发布仍需要单独的批准调用。 |
| 回滚 | `POST /ascend/evolution/versions/{id}/rollback` | 恢复较早版本，快照回滚前状态，并追加回滚版本。历史永不被改写。 |

读取端点位于 `/ascend/evolution/materials`、`/evidence`、`/drafts`、`/versions` 和
`/reflections`。

## 版本包

每个已发布包包含：

- 六个人格部分：`identity`、`voice`、`values`、`boundaries`、`memory_policy` 和
  `profiles`，配置时还包括 `appearance`；
- 带材料、任务、chunk、检索分数和置信度的引用来源证据；
- 提议的核心记忆与自我叙事；
- 检索优先级和不可变部分策略；
- 私有/公开披露边界；
- 租户/账号/人格/团队/Profile/shareable 作用域；
- 单调递增版本号、基线版本、快照回滚点、Diff 和 SHA-256 完整性摘要。

首次发布会把变更前人格记录为 `baseline` 版本，因此即使第一个演化周期也能有意义地
回滚到该基线。

## 隔离

运行记录存储在 `ldt-mvp/data/backups/evolution/` 下；该路径因包含人格和对话派生
数据而已被忽略。路径对租户和账号做哈希，并包含校验后的人格 ID。每次读取都比较
租户、账号、人格、团队、Profile 和 shareable 作用域；不匹配时返回未找到。

材料检索限制在上传任务的 `task_id`。公开 Profile 只允许可共享材料，系统提示词明确
要求检索内容服从人格价值观、边界和披露规则。

## 演示

`ldt-mvp` 以融合模式运行时：

```powershell
cd alt-cunningham/ldt-mvp
python scripts/e2e_persona_evolution.py `
  --persona-id alt `
  --material-file .\persona-notes.md `
  --title "Persona interview" `
  --approve `
  --reflection "The latest conversation rewarded explicit uncertainty." `
  --reflection-instruction "Describe the resulting change without weakening safety boundaries." `
  --rollback
```

只能使用人格所有者获授权入库的材料。脚本打印每个 API 结果，仅在存在 `--approve`
时发布，并在存在 `--rollback` 时回滚到自动基线。

## 当前边界

- 人格激活仍对本地 `ldt-mvp` 安装全局生效，与现有人格模型一致。演化记录按账号限定，
  管理员授权仍为必需。
- NexusFlow 负责远程记忆保留和恢复。回滚恢复活动人格和自我叙事；证据与记忆历史
  保持只追加，不做破坏性删除。
- 工作流通过 API 和演示脚本提供。专用管理控制台页面是独立 UI 任务。
