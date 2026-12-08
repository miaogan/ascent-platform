# 命名迁移清单

本清单记录已经落地的路径迁移、保留例外和复核方式。只有 Git 状态为 `R*` 的
旧、新路径对才记为改名；导入提交中直接以最终名称新增的路径单独记录，不把
`git mv` 当作未经历史证明的事实。

## 2026-12-03 安全改名

首次规范化批次来自提交 `aa6a58b`，共迁移 24 个文件和 1 个目录。下表列出旧路径、
新路径和保留原因；所有旧路径均经过全仓搜索，文档、脚本、构建配置和测试中的
引用已在同批次更新。

| 旧路径 | 新路径 | 原因 |
| --- | --- | --- |
| `code_learning/docs/AI工程面试题集.md` | `code_learning/docs/ai-engineering-interview-questions.md` | 去掉非 ASCII 路径，保留题库语义 |
| `code_learning/docs/AI 工程面试题集.md` | `code_learning/docs/ai-engineering-interview-questions-extended.md` | 去掉非 ASCII 路径与空格，并区分扩展题库 |
| `code_learning/docs/中间件与运维面试题集.md` | `code_learning/docs/middleware-and-operations-interview-questions.md` | 使用可预测的英文 kebab-case |
| `code_learning/docs/多模态模型工程笔记.md` | `code_learning/docs/multimodal-model-engineering-notes.md` | 使用可预测的英文 kebab-case |
| `code_learning/docs/检索向量化与混合检索笔记.md` | `code_learning/docs/retrieval-vectorization-and-hybrid-search-notes.md` | 使用可预测的英文 kebab-case |
| `code_learning/docs/研发工程实践面试题集.md` | `code_learning/docs/software-engineering-interview-questions.md` | 使用可预测的英文 kebab-case |
| `code_learning/docs/SQL 与数据库面试题集.md` | `code_learning/docs/sql-and-database-interview-questions.md` | 去掉空格和非 ASCII 字符 |
| `code_learning/docs/ARCHITECTURE_INTEGRATION.md` | `code_learning/docs/architecture-integration.md` | 人工维护文档使用小写 kebab-case |
| `code_learning/docs/eval/LIVE-REPORT.md` | `code_learning/docs/eval/live-report.md` | 报告标题改为可读的描述性名称 |
| `code_learning/docs/eval/REPORT.md` | `code_learning/docs/eval/offline-evaluation-report.md` | 消除泛化文件名 |
| `code_learning/docs/eval/PERF-REPORT.md` | `code_learning/docs/eval/performance-report.md` | 使用完整领域词 |
| `code_learning/docs/eval/QUESTION-RETRIEVAL-REPORT.md` | `code_learning/docs/eval/question-retrieval-report.md` | 人工维护报告使用小写 kebab-case |
| `code_learning/docs/eval/RAG-JUDGE-REPORT.md` | `code_learning/docs/eval/rag-judge-report.md` | 人工维护报告使用小写 kebab-case |
| `code_learning/docs/eval/RAG-LIVE-REPORT.md` | `code_learning/docs/eval/rag-live-report.md` | 人工维护报告使用小写 kebab-case |
| `code_learning/docs/eval/RAG-RETRIEVAL-REPORT.md` | `code_learning/docs/eval/rag-retrieval-report.md` | 人工维护报告使用小写 kebab-case |
| `code_learning/docs/eval/RELIABILITY-REPORT.md` | `code_learning/docs/eval/reliability-report.md` | 人工维护报告使用小写 kebab-case |
| `code_learning/docs/eval/RETRIEVAL-REPORT.md` | `code_learning/docs/eval/retrieval-report.md` | 人工维护报告使用小写 kebab-case |
| `code_learning/docs/question-bank-staging/01-题集20.json` | `code_learning/docs/question-bank-staging/01-question-set-20.json` | 去掉非 ASCII 段并保留顺序 |
| `code_learning/docs/question-bank-staging/02-本地100题.json` | `code_learning/docs/question-bank-staging/02-local-100-questions.json` | 去掉非 ASCII 段并描述内容 |
| `code_learning/docs/question-bank-staging/03-七方向379题.json` | `code_learning/docs/question-bank-staging/03-seven-directions-379-questions.json` | 去掉非 ASCII 段并描述内容 |
| `code_learning/docs/question-bank-staging/NOTICE-fe-interview.md` | `code_learning/docs/question-bank-staging/notice-fe-interview.md` | 文档名使用小写 kebab-case |
| `code_learning/docs/question-bank-staging/PROVENANCE.md` | `code_learning/docs/question-bank-staging/provenance.md` | 文档名使用小写 kebab-case |
| `NexusFlow/docs/rag_enhancement_plan.md` | `NexusFlow/docs/rag-enhancement-plan.md` | 文档名使用小写 kebab-case |
| `NexusFlow/docs/schema_enterprise_v1_1_to_1_5.sql` | `NexusFlow/docs/schema-enterprise-v1-1-to-1-5.sql` | 文档资源使用小写 kebab-case |
| `THIRD_PARTY_LICENSES/` | `third-party-licenses/` | 资产容器使用小写 kebab-case |

该表保留 `aa6a58b` 时点的历史事实。2026-12-08 顶层目录改名后，其中 `code_learning/`
前缀的当前路径对应 `code-learning/`，`NexusFlow/` 前缀的当前路径对应
`nexus-flow/`；左侧“旧路径”继续按当时提交记录保留。

### alt-cunningham 导入历史核验（不是改名）

`git log --follow --name-status` 和导入提交的 `git show --name-status` 均显示，
以下四个文件在公开历史中只有最终路径的 `A`（新增）记录；曾经写成的旧拼写
没有出现，因此不能记为 `git mv` 改名。PR 分支的导入提交是 `d013a576`；
任务提到的 `1a0dd8a` 仅由本地备份引用
`refs/backup/eris-14/pr-1-head` 提供，也记录了相同的新增事实，但不在当前
`main`/PR 分支的祖先链上。

| 曾假定的导入前路径 | 当前路径 | 发现方式 | 提交依据 | 当前状态 |
| --- | --- | --- | --- | --- |
| `alt-cunningham/docs/SCRIPTS.md` | `alt-cunningham/docs/scripts.md` | `git log --follow --name-status` 只返回最终路径新增 | `1a0dd8a`、`d013a576` 均为 `A` 最终路径，无 `R` | 最终路径存在；原名无公开历史 |
| `alt-cunningham/docs/USER-GUIDE.md` | `alt-cunningham/docs/user-guide.md` | `git log --follow --name-status` 只返回最终路径新增 | `1a0dd8a`、`d013a576` 均为 `A` 最终路径，无 `R` | 最终路径存在；原名无公开历史 |
| `alt-cunningham/ldt-mvp/docs/evidence/lipsync_check.csv` | `alt-cunningham/ldt-mvp/docs/evidence/lipsync-check.csv` | `git show --name-status d013a576` 与当前文件树 | 两个导入提交均直接新增最终路径 | 最终路径存在；旧记录中的 `tests` 目录从未包含该 CSV |
| `alt-cunningham/ldt-mvp/services/singing/RVC_PIPELINE.md` | `alt-cunningham/ldt-mvp/services/singing/rvc-pipeline.md` | `git log --follow --name-status` 只返回最终路径新增 | `1a0dd8a`、`d013a576` 均为 `A` 最终路径，无 `R` | 最终路径存在；原名无公开历史 |

以上路径记录的是 `d013a576` 导入时的事实。ERIS-40 已于 2026-12-08 把当前顶层
根从 `alt-cunningham/` 真实迁移为 `digital-human/`，因此这些文件的当前路径
均应把上述前缀替换为 `digital-human/`；历史提交中的旧前缀保持不变。

## 保留例外

| 路径或名称 | 原因 | 引用边界 |
| --- | --- | --- |
| `code-learning/backend/qbank_mcp/` | Python 可导入包名 | 包目录保留 |
| `nexus-flow/services/agent-hub/src/nexusflow_agents/` | 可发布 Python 包名 | 包目录保留 |
| `nexus-flow/web/src/components/ui/__tests__/` | Vitest 测试发现约定 | 测试目录保留 |
| `*.tsx`、`*.ts`、`*.py`、`*.go` 源文件 | 语言生态和框架约定 | 内容文件名规则不适用 |
| `*.pb.go`、`*_grpc.pb.go`、锁文件 | 生成器输出 | 不由人工改名 |
| API、数据库、环境变量、Compose 资源 | 对外或持久化契约 | 改名需要兼容迁移 |
| `third-party-licenses/` 内文件 | 外部许可证原文 | 不改写名称或正文 |

`scripts/check-naming.py` 登记了 3 个完整路径例外：
`code-learning/backend/qbank_mcp/`、
`nexus-flow/services/agent-hub/src/nexusflow_agents/` 和
`nexus-flow/web/src/components/ui/__tests__/`。`.github/` 等点开头目录由目录规则
单独允许，不占完整路径例外。

## 2026-12-08 顶层产品目录改名

ERIS-38 以 `873f178e29aac198f618e73cf2f117d89e3ecbcf` 之后的 `main` 为基线，
使用 `git mv` 迁移两个不符合规则的顶层产品容器；ERIS-40 以
`cded920e3479f5ddd6aabd0e6f226ea5f252a9fd` 为基线，继续迁移数字人模块根：

| 旧路径 | 新路径 | 原因 |
| --- | --- | --- |
| `alt-cunningham/` | `digital-human/` | 产品名称覆盖完整数字人能力，且保持小写 kebab-case |
| `NexusFlow/` | `nexus-flow/` | 顶层第一方产品容器统一为小写 kebab-case |
| `code_learning/` | `code-learning/` | 顶层第一方产品容器统一为小写 kebab-case |

产品显示名 `NexusFlow` 以及租户、产品、指标和容器前缀 `code_learning` 不是文件
系统路径，保持原值。迁移同步更新 CI `working-directory`、GitHub Actions 路径、
Compose bind mount、初始化与高可用 PowerShell、E2E Python 工作目录、文档链接、
测试命令和仓库说明。

ERIS-40 同时把 `docs/alt-cunningham-nexusflow-integration.md` 改名为
`docs/digital-human-nexusflow-integration.md`，并把面向用户和开发者的第一方产品
显示名统一为“数字人 / Digital Human”。持久化 `product_id=alt_cunningham`、
历史 persona ID、导入源仓库名和既有 NexusFlow 参考音 metadata 不属于本地目录
路径，本轮保留并在[命名规范](naming.md)中逐项说明。

迁移一致性检查器现在会拒绝重新出现在受跟踪路径中的三个旧根，并要求本节登记
三项顶层目录 rename。Git 历史检查从实际 rename 记录读取，不依赖文档自述。

验证命令：

```powershell
python ./scripts/check-naming.py
python ./scripts/check-naming-migration.py
python ./scripts/check-docs.py
```

本轮验证结果记录在[测试与证据](testing.md)及拉取请求说明中。

## ERIS-38 验证

| 检查 | 结果 |
| --- | --- |
| `python scripts/check-naming.py` | 通过，1,896 个受跟踪路径 |
| `python scripts/check-naming-migration.py` | 通过，25 个历史 rename、2 个顶层目录 rename；4 个导入新增路径与 Git 历史一致 |
| `python scripts/check-docs.py` | 通过，220 个本地链接、48 个权威文件和 85 个人工维护文档 |
| `python scripts/check-public.py` | 通过，1,896 个公开文件 |
| `python scripts/check-assets.py` | 通过，15 个绿色受管资产 |
| `python scripts/check-e2e-scenarios.py` | 通过，22 个场景和全部非空截图 |
| `python -m pytest tests/test_asset_gate.py -q` | 12 个测试通过 |
| `scripts/local.ps1 -Action config` | 单节点和高可用 Compose 均渲染成功 |
| `go test ./...`、`go vet ./...`（`nexus-flow/backend`） | 通过 |
| 学习者后端 `ruff` 与 66 个路径相关 pytest | 通过；完整 1,700+ 用例本轮未跑完，不计为通过 |
| 学习者前端测试、typecheck、lint、build | 735 个测试通过，其余步骤通过 |
| NexusFlow Web 测试、typecheck、build | 21 个测试通过，其余步骤通过 |
| Electron 桌面端测试、typecheck、lint、build | 49 个测试通过，其余步骤通过 |
| Agent Hub、faster-whisper、voice-worker、LlamaIndex pytest | 共 373 个测试通过 |
| 清洁工作树执行 `setup-local.ps1` 和 `local.ps1 -Action config` | 路径初始化与单节点、高可用 Compose 渲染通过 |

Digital Human（当时称 Alt Cunningham）的完整 pytest 套件本轮得到 1,745 个通过、
73 个跳过、31 个失败和
8 个错误；失败集中在未跟踪的本机配置缺少远端 LLM API Key、AI 标识端点及心跳
夹具，与本次目录改名路径无关，因此不计为通过。桌面端相关测试已单独通过。

## ERIS-40 验证

ERIS-40 在上述验证基础上重新运行了改名直接影响的门禁：

| 检查 | 结果 |
| --- | --- |
| `python scripts/check-naming.py` | 通过，1,896 个受跟踪路径 |
| `python scripts/check-naming-migration.py` | 通过，25 个历史 rename、3 个顶层目录 rename；4 个导入新增路径与 Git 历史一致 |
| `python scripts/check-docs.py` | 通过，221 个本地链接、48 个权威文件和 85 个人工维护文档 |
| `python scripts/check-public.py` | 通过，1,896 个公开文件 |
| `python scripts/check-assets.py` | 通过，15 个绿色受管资产 |
| `python scripts/check-e2e-scenarios.py` | 通过，22 个场景和全部非空截图 |
| `python -m pytest tests/test_asset_gate.py -q` | 12 个测试通过 |
| `scripts/local.ps1 -Action config` | 单节点和高可用 Compose 均渲染成功 |
| Digital Human 桌面端 `npm test` | 5 个 Node 测试和 44 个 Vitest 测试通过 |
| Digital Human 桌面端 lint、typecheck、build | 通过 |
| Digital Human Python 相关 TTS、NexusFlow、媒体和配置测试 | 60 个通过 |
| Digital Human Go orchestrator `go test ./...` | 全部包通过 |
| `nexus-flow/backend` `go test ./...` | 全部包通过 |
| `shared_voice_e2e.py --help` 与 E2E 脚本 `py_compile` | 通过 |

本轮没有重新跑完 Digital Human 的全部 1,700+ Python 用例，因此沿用上一节列出的
外部配置限制，不把历史部分通过或本次聚焦测试写成完整套件通过。

### 文档展示名审计

| 文档 | 旧展示方式 | 当前展示方式 |
| --- | --- | --- |
| 根 `README.md` | `alt-cunningham/` 模块、目录树和集成链接 | `digital-human/` 与数字人应用说明 |
| `docs/architecture.md`、`docs/deployment.md` | `digital-human` 仅作为目录段标题 | “数字人 / Digital Human（`digital-human/`）” |
| `CONTRIBUTING.md` | “仅有的两个顶层项目目录” | 三个顶层目录，并列出当前产品显示名 |
| `digital-human/README.md` | “Alt Cunningham”标题 | “Digital Human”标题；兼容目录标识单独说明 |
| `digital-human/ldt-mvp/README.md` | “LDT MVP 后端”标题 | “Digital Human 后端”标题 |
| `docs/digital-human-nexusflow-integration.md` | “Alt Cunningham 与 NexusFlow 集成” | “Digital Human 与 NexusFlow 集成” |
| `digital-human/docs/user-guide.md` | “LDT 数字分身”标题和“数字分身”任务名 | “数字人 / Digital Human”标题与“数字人”任务名 |
| `digital-human/ldt-mvp/docs/architecture.md` | “LDT-MVP 本地实时数字分身”标题 | “Digital Human 本地实时数字人”，并单独标注历史代号 |
| `digital-human/ldt-mvp/docs/rbac-matrix.md` | “LDT 数字分身”标题 | “数字人 / Digital Human”标题 |
| `digital-human/ldt-mvp/docs/obs-checklist.md` | `LDT` 音频源和数字分身演示 | `Digital Human Audio` 与数字人演示 |
| Web/Electron/API/Control/CLI | `LDT-MVP 数字人` 或 `LDT 数字人` | “数字人”或 `Digital Human`；兼容标识不变 |
