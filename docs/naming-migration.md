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

## 2026-12-08 Digital Human 语义化目录迁移

ERIS-44 以 `4b1059eb063d3a38bcdef2de1a3cb07806c88ba7` 为起点，盘点 473 个
`digital-human/` 受跟踪路径后，使用 `git mv` 把代码、文档和启停脚本按职责重排。
旧路径只在本节作为历史记录保留，不再是当前入口。

下表所有旧、新路径均来自受 Git 跟踪的文件或目录；未跟踪运行时目录不执行
`git mv`，其用途和忽略状态单列在运行时数据文档中。

| 旧路径 | 新路径 | 用途 |
| --- | --- | --- |
| `digital-human/ldt-mvp-desktop/` | `digital-human/frontend/` | React + Electron 桌面前端 |
| `digital-human/ldt-mvp/` | `digital-human/backend/` | FastAPI 主后端、领域逻辑和本地媒体服务 |
| `digital-human/ldt-mvp/orchestrator/` | `digital-human/control-plane/` | 独立 Go 编排/控制面实验模块 |

顶层启停脚本统一移入 `digital-human/scripts/`：

| 旧路径 | 新路径 |
| --- | --- |
| `digital-human/start-dev.sh` | `digital-human/scripts/start-dev.sh` |
| `digital-human/start-dev.bat` | `digital-human/scripts/start-dev.bat` |
| `digital-human/stop-dev.sh` | `digital-human/scripts/stop-dev.sh` |
| `digital-human/stop-dev.bat` | `digital-human/scripts/stop-dev.bat` |

文档按 `current`、`research`、`evidence` 分层。移动清单如下：

| 旧路径 | 新路径 | 分类理由 |
| --- | --- | --- |
| `digital-human/docs/import-provenance.md` | `digital-human/docs/current/import-provenance.md` | 当前公开树来源说明 |
| `digital-human/docs/live2d-avatar.md` | `digital-human/docs/current/live2d-avatar.md` | 当前技术边界和使用说明 |
| `digital-human/docs/live2d-scenarios.md` | `digital-human/docs/current/live2d-scenarios.md` | 当前浏览器场景索引 |
| `digital-human/docs/persona-evolution.md` | `digital-human/docs/current/persona-evolution.md` | 当前人格演化流程 |
| `digital-human/docs/persona-management.md` | `digital-human/docs/current/persona-management.md` | 当前管理控制台说明 |
| `digital-human/docs/scripts.md` | `digital-human/docs/current/scripts.md` | 当前脚本索引 |
| `digital-human/docs/user-guide.md` | `digital-human/docs/current/user-guide.md` | 当前用户与运维指南 |
| `digital-human/ldt-mvp/docs/avatar-media-output.md` | `digital-human/docs/current/avatar-media-output.md` | 当前媒体输出契约 |
| `digital-human/ldt-mvp/docs/capture-sop.md` | `digital-human/docs/current/capture-sop.md` | 当前采集操作流程 |
| `digital-human/ldt-mvp/docs/obs-checklist.md` | `digital-human/docs/current/obs-checklist.md` | 当前 OBS 操作清单 |
| `digital-human/ldt-mvp/docs/rbac-matrix.md` | `digital-human/docs/current/rbac-matrix.md` | 当前权限矩阵 |
| `digital-human/ldt-mvp/docs/service-contracts.md` | `digital-human/docs/current/service-contracts.md` | 当前服务契约 |
| `digital-human/ldt-mvp/docs/architecture.md` | `digital-human/docs/research/architecture.md` | 历史本地实时架构设计 |
| `digital-human/ldt-mvp/docs/architecture-review.md` | `digital-human/docs/research/architecture-review.md` | 历史架构现状核对 |
| `digital-human/ldt-mvp/docs/architecture-v2.md` | `digital-human/docs/research/architecture-v2.md` | 历史架构评估 |
| `digital-human/ldt-mvp/docs/digital-twin-roadmap.md` | `digital-human/docs/research/digital-twin-roadmap.md` | 历史路线图 |
| `digital-human/ldt-mvp/docs/effort-estimate.md` | `digital-human/docs/research/effort-estimate.md` | 历史工作量估算 |
| `digital-human/ldt-mvp/docs/persona-core-design.md` | `digital-human/docs/research/persona-core-design.md` | 人格内核设计记录 |
| `digital-human/ldt-mvp/docs/persona-tri-backup-design.md` | `digital-human/docs/research/persona-tri-backup-design.md` | 人格三备份设计记录 |
| `digital-human/ldt-mvp/docs/restyle-acestep.md` | `digital-human/docs/research/restyle-acestep.md` | 曲风改造实验记录 |
| `digital-human/ldt-mvp/docs/singing-engine-survey.md` | `digital-human/docs/research/singing-engine-survey.md` | 唱歌引擎调研 |
| `digital-human/ldt-mvp/docs/tts-engine-options-2026-10-28.md` | `digital-human/docs/research/tts-engine-options-2026-10-28.md` | 带日期的 TTS 选型记录 |
| `digital-human/ldt-mvp/docs/wheel-audit.md` | `digital-human/docs/research/wheel-audit.md` | 历史自造轮子审计 |
| `digital-human/ldt-mvp/docs/evidence/` | `digital-human/docs/evidence/backend-runtime/` | 后端长跑与口型运行证据 |

本次没有移动被 Git 忽略的运行时数据。`backend/data/`、`backend/models/`、
`backend/out/`、`backend/outputs/`、`frontend/public/models/` 和数字人根目录
`outputs/` 的实际用途记录在
[运行时数据目录](../digital-human/docs/current/runtime-data.md)；源码路径变化不改变这些
本地目录中的既有业务数据。

同步更新了根 README、资产登记、CI、Docker Compose、NexusFlow 集成文档、E2E
工作目录、脚本索引、测试夹具和 Electron 后端路径。`docs/naming-migration.md`
与本页引用的 `alt-cunningham/ldt-mvp/...` 仅用于说明导入历史，其他旧路径引用
由一致性检查拒绝。

回滚方式是正常的新提交：把本表右侧路径逐项用 `git mv` 移回左侧，并恢复同一提交
中的引用修改；不得强推或删除他人提交。

### ERIS-44 本地验证

| 检查 | 结果 |
| --- | --- |
| `python scripts/check-naming.py` | 通过，1,909 个受跟踪路径 |
| `python scripts/check-naming-migration.py` | 通过，31 个 Digital Human 语义化移动与迁移清单一致 |
| `python scripts/check-docs.py` | 通过，286 个本地链接、84 个权威文件和 93 个人工维护文档 |
| `python scripts/check-public.py` | 通过，1,909 个公开文件 |
| `python scripts/check-assets.py` | 通过，20 个受管资产 |
| `python scripts/check-e2e-scenarios.py` | 通过，22 个场景 |
| `python -m pytest tests/test_asset_gate.py -q` | 12 个测试通过 |
| Digital Human 前端 `npm test` | 5 个 Node 测试和 44 个 Vitest 测试通过 |
| Digital Human 前端 lint、typecheck、build | 通过 |
| Digital Human 后端路径、提案、快照、口型和 TTS 聚焦测试 | 139 个通过 |
| Digital Human 控制面 `go test ./...`、`go vet ./...` | 通过 |
| 单节点和 speech-local Compose | 均成功渲染 |

后端契约、配置和一个 runtime-host 用例共 41 个测试中有 40 个通过；唯一失败是
本机被忽略的 `backend/configs/default.yaml` 缺少远端 LLM `api_key`，配置校验
按既有失败关闭规则拒绝加载。本轮没有修改该本地配置，也没有把此项计为通过。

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

以下路径和显示方式记录 ERIS-40 完成时点；ERIS-44 的目录变化见上一节。

| ERIS-40 当时路径 | 旧展示方式 | 当时展示方式 |
| --- | --- | --- |
| 根 `README.md` | `alt-cunningham/` 模块、目录树和集成链接 | `digital-human/` 与数字人应用说明 |
| `docs/architecture.md`、`docs/deployment.md` | `digital-human` 仅作为目录段标题 | “数字人 / Digital Human（`digital-human/`）” |
| `CONTRIBUTING.md` | “仅有的两个顶层项目目录” | 三个顶层目录，并列出当前产品显示名 |
| `digital-human/README.md` | “Alt Cunningham”标题 | “Digital Human”标题；兼容目录标识单独说明 |
| `digital-human/backend/README.md` | “LDT MVP 后端”标题 | “Digital Human 后端”标题 |
| `docs/digital-human-nexusflow-integration.md` | “Alt Cunningham 与 NexusFlow 集成” | “Digital Human 与 NexusFlow 集成” |
| `digital-human/docs/user-guide.md` | “LDT 数字分身”标题和“数字分身”任务名 | “数字人 / Digital Human”标题与“数字人”任务名 |
| `digital-human/ldt-mvp/docs/architecture.md` | “LDT-MVP 本地实时数字分身”标题 | “Digital Human 本地实时数字人”，并单独标注历史代号 |
| `digital-human/ldt-mvp/docs/rbac-matrix.md` | “LDT 数字分身”标题 | “数字人 / Digital Human”标题 |
| `digital-human/ldt-mvp/docs/obs-checklist.md` | `LDT` 音频源和数字分身演示 | `Digital Human Audio` 与数字人演示 |
| Web/Electron/API/Control/CLI | `LDT-MVP 数字人` 或 `LDT 数字人` | “数字人”或 `Digital Human`；兼容标识不变 |

## 2026-12-09 Digital Human Web-only 收敛

ERIS-45 按产品决策删除数字人桌面形态和 Go 控制面实验链。`digital-human/` 从
“浏览器 Web + Electron 桌面壳 + Go control-plane”收敛为浏览器 Web 产品：

| 已移除路径或能力 | 替代或保留项 |
| --- | --- |
| `digital-human/control-plane/` | 浏览器和 FastAPI 主链路；历史决策保留在 `digital-human/docs/research/go-orchestration-decision.md` |
| `digital-human/frontend/electron/main.cjs` | 标准 Vite Web 开发、`dist/` 静态构建和同源反向代理 |
| `digital-human/frontend/electron/preload.cjs` | 浏览器直接使用既有 HTTP/WebSocket/SSE API，无 IPC bridge |
| `electron`、`electron-builder` 依赖、脚本、`appId` 和 `dist-electron` 构建配置 | `package.json` 仅保留浏览器依赖；lockfile 同步删除桌面包 |
| `backend/services/runtime.py`、`tests/test_runtime_host.py` | Python `services/supervisor.py` 和既有本地媒体链路 |
| `backend/libs/contracts.py`、`backend/contracts/services.json`、`tests/test_contracts.py` | 当前 Web/FastAPI 服务边界文档；无跨语言注册表 |
| `tests/test_shm_cross_language.py`、Go `shmprobe` | 纯 Python `libs/shm_ring.py` 原型与历史基准；未接入生产链路 |
| `backend/.ldt-python.example` | Python 启动由现有脚本和环境选择逻辑负责 |
| `digital-human-control-plane` CI job | `digital-human-web` 中的 lint、typecheck、测试和生产 Web 构建检查 |

保留的浏览器能力包括文件上传/下载、录音、WebSocket、SSE、Live2D/WebGL、本地会话
存储和无障碍行为。`8765` 仅保留给可选的 Python 本地诊断入口；Go 服务不再占用该
端口，`start-dev` 主链路仍使用 FastAPI 和 Vite。

回滚方式是恢复本表左侧路径和同一提交中的引用修改，重新安装 lockfile 依赖并运行
前端、后端和 CI 检查；不得强推或覆盖后续提交。历史实现通过 Git 追溯，不再作为
当前运行入口。
