# 命名规范

Ascent 由 Go 服务平台、Python 服务、TypeScript 前端、部署资源、生成代码和
学习内容共同组成。本规范统一可自由调整的路径，同时保留语言生态、构建工具和
对外兼容契约要求的名称。

## 规范性规则

| 范围 | 规则 | 示例 |
| --- | --- | --- |
| 普通目录 | 小写 `kebab-case`；不得包含空格或非 ASCII 字符 | `processing-worker`、`question-bank-staging` |
| Markdown 与文档 | 小写 `kebab-case.md`；根治理文件沿用生态通用名 | `retrieval-report.md`、`README.md`、`CONTRIBUTING.md` |
| 静态资源 | 小写 `kebab-case`；不得使用 `new`、`final`、`copy` 等无语义名称 | `poster.png`、`platform-health.json` |
| Go 包 | 包名使用简短小写；文件名使用 `snake_case` | `internal/llmgateway`、`knowledge_base_test.go` |
| Python 包 | 包名使用小写 `snake_case`；测试文件使用 `test_*.py` | `nexusflow_agents`、`test_question_merge.py` |
| TypeScript/React 组件 | 组件模块使用 `PascalCase.tsx` | `AdminConsolePage.tsx`、`ConfirmModal.tsx` |
| 其他 TypeScript 模块 | `camelCase.ts`；Hook 以 `use` 开头 | `activityEvents.ts`、`useModalFocus.ts` |
| 前端测试 | 与被测模块同名，使用 `.test.ts` 或 `.test.tsx` | `activityEvents.test.ts`、`Guardrail.test.tsx` |
| 工具与配置文件 | 严格沿用工具要求 | `Dockerfile`、`Makefile`、`go.mod`、`pyproject.toml`、`vite.config.ts` |
| 环境变量 | `UPPER_SNAKE_CASE` | `DATABASE_URL`、`SEED_ADMIN_PASSWORD` |
| 生成文件 | 保留生成器输出名称，不手工改名 | `*.pb.go`、`*_grpc.pb.go`、锁文件 |
| 脚本 | Python 和 Shell 文件沿用语言规则；跨语言入口使用小写描述性名称 | `check-docs.py`、`seed_demo_data.py` |

单一概念使用单数名称；集合或暴露集合的 HTTP 路由组才使用复数。优先使用完整的
领域词，不使用只在本机有意义的缩写。只有顺序本身属于契约时才使用数字前缀，
例如数据库迁移和分阶段输入。

## 目录例外

以下目录名是兼容或语言生态契约，不按普通目录规则改名：

| 路径或名称 | 保留原因 |
| --- | --- |
| `code-learning/backend/qbank_mcp/` | 可导入的 Python 包名 |
| `nexus-flow/services/agent-hub/src/nexusflow_agents/` | 可发布 Python 包名 |
| `nexus-flow/web/src/components/ui/__tests__/` | Vitest 约定的测试目录名 |
| `.github/` 等点开头目录 | Git、编辑器和 CI 工具的约定目录 |

顶层第一方产品容器同样使用小写 `kebab-case`：`code-learning/`、`nexus-flow/`
和 `digital-human/`。`NexusFlow` 仍可作为产品显示名、服务名和代码标识符使用，
但不得再作为真实文件系统目录名；旧顶层目录 `alt-cunningham/` 也被禁止重新出现。
产品根内部新增的普通目录也须使用小写 `kebab-case`。Python 包、React 组件、Go
测试、迁移文件和受工具控制的文件继续遵循各自生态规则。

## 保留的历史和外部契约名称

`alt-cunningham` 不再表示当前第一方模块、目录或产品显示名。以下值不是本地
文件系统路径，改名会破坏历史证据或外部契约，因此保留：

- `alt_cunningham`：本地导入源仓库名、历史发布谱系和持久化产品/人格标识；
- NexusFlow 语音请求中的 `product_id=alt_cunningham` 及其授权、审计记录；
- `nexusflow_voice.py` 写入的 `reference_source` 和版本 metadata，供 NexusFlow
  识别既有参考音来源；
- `LDT-MVP`：旧技术代号，仅在架构说明、兼容目录、包名、应用 ID 和环境变量中
  保留，不作为当前第一方产品显示名；
- “Alt Cunningham”仅可在导入历史、旧验收记录或迁移审计中作为历史名称出现，
  且必须能从上下文区分它不是当前产品名。

## 对外契约例外

以下名称属于公开或持久化契约，不能以“统一外观”为由修改：

- API 路由、JSON 键、数据库 schema、数据库对象和持久化路径；
- 已发布环境变量、Compose 服务名、容器名、端口、卷名和外部 URL；
- 已发布脚本命令和非桌面 Web 契约；历史桌面打包标识自 ERIS-45 起不再有效；
- 框架强制名称及生成文件名；
- `third_party/`、`vendor/`、`third-party-licenses/`、外部许可证和明确生成的
  文件；
- `test_r12_*` 等历史回归标识。它们是稳定锚点，新测试应描述可观察行为，不得
  继续增加发布日期或迭代号。

这些边界不是未完成的命名问题。若未来确需迁移，必须提供兼容层、迁移说明和
独立评审，不能在一次外观整理中批量替换。

## 文档语言

仓库内人工维护的 README、架构、部署、迁移、安全、发布、开发说明、产品说明、
运行手册和文档索引默认使用简体中文。以下内容保持原文：

- 代码块、命令、文件路径、API 名称、状态码、配置键和命令行参数；
- 产品名、标准名、引用标题和无法可靠翻译的专有名词；
- `third_party/`、`vendor/`、许可证原文和明确生成的报告或证据文件。当前生成
  例外包括 `assets/asset-register.md`、`assets/attribution.md`、
  `nexus-flow/docs/e2e-evidence.md`、`docs/e2e-scenarios/` 下的编号场景记录、
  `code-learning/docs/eval/` 报告和
  `digital-human/docs/evidence/backend-runtime/` 的
  长跑证据。

翻译时必须同步核对事实，不得只替换语言。端口、权限、路径、命令和限制以当前
代码及可复现检查结果为准。

## 安全迁移流程

1. 将目标归类为内容、源码、生成输出或兼容契约。
2. 使用 `git mv` 保留历史；大小写不敏感文件系统上的纯大小写改名需要先改为
   临时名称。
3. 在同一提交中更新导入、路由、构建配置、脚本、测试、文档和生成输出路径。
4. 全仓搜索旧路径，并运行相关构建、测试和文档链接检查。
5. 运行 `python ./scripts/check-naming.py`、`python ./scripts/check-naming-migration.py`
   和 `python ./scripts/check-docs.py`。
6. 永不为了统一路径而改写 Git 历史。

## 当前审计与安全清理

2026-12-03 的审计覆盖全部受跟踪目录、源码、测试、配置、部署资源、文档、静态
资产和离线夹具。语言生态明确要求的 `snake_case`、`PascalCase`、产品根和运行
契约均保留原名。

首批安全迁移共改名 24 个文件和 1 个目录：

| 迁移前 | 迁移后 |
| --- | --- |
| 两个中文 AI 工程面试题库 Markdown | `ai-engineering-interview-questions*.md` |
| 另外五个中文 Markdown 学习文档 | 描述性的小写 `kebab-case.md` |
| `code_learning/docs/ARCHITECTURE_INTEGRATION.md` | `architecture-integration.md` |
| `LIVE-REPORT.md`、`REPORT.md`、`PERF-REPORT.md` 等九个全大写评测报告 | 描述性的小写 `kebab-case.md` |
| `code_learning/docs/question-bank-staging/NOTICE-fe-interview.md` | `notice-fe-interview.md` |
| `code_learning/docs/question-bank-staging/PROVENANCE.md` | `provenance.md` |
| 三个以 `01-` 至 `03-` 开头的中文离线输入 | 有序、描述性的 `kebab-case.json` |
| `NexusFlow/docs/rag_enhancement_plan.md` | `rag-enhancement-plan.md` |
| `NexusFlow/docs/schema_enterprise_v1_1_to_1_5.sql` | `schema-enterprise-v1-1-to-1-5.sql` |
| `THIRD_PARTY_LICENSES/` | `third-party-licenses/` |

所有代码与文档引用均在同批次更新，问题 ID、题目内容、生成报告数据、路由、
服务名、环境变量和容器资源均未改变。精确的旧、新路径、原因和验证记录见
[命名迁移清单](naming-migration.md)。

`digital-human` 的 `scripts.md`、`user-guide.md`、`rvc-pipeline.md` 和
`docs/evidence/lipsync-check.csv` 在导入提交中直接以最终名称新增，不是 Git
检测到的 rename。公开历史没有这些路径的旧拼写，不能倒推或虚构一次 `git mv`。
精确的新旧路径、提交依据和当前状态见[导入历史核验](naming-migration.md)。
产品根、模块根、Python 包、React 组件、TypeScript 模块、锁文件、数据库标识、
环境变量和对外契约继续保留生态名称。

2026-12-08 的 ERIS-38 审计重新扫描全部受 Git 跟踪路径，并迁移了此前错误保留的
两个顶层产品目录；ERIS-40 随后按同一安全流程把 `alt-cunningham/` 迁移为
`digital-human/`：

| 原路径 | 当前路径 | 处理 |
| --- | --- | --- |
| `alt-cunningham/` | `digital-human/` | ERIS-40 使用 `git mv` 迁移全部受跟踪文件 |
| `NexusFlow/` | `nexus-flow/` | 使用 `git mv` 迁移全部受跟踪文件 |
| `code_learning/` | `code-learning/` | 使用 `git mv` 迁移全部受跟踪文件 |

同步更新了 CI 工作目录、Go/Python/TypeScript 路径消费者、Compose bind mount、
PowerShell 初始化与高可用脚本、E2E 夹具、Markdown 链接和文档命令。
`NexusFlow` 品牌名、`code_learning` 租户/产品和指标标识不属于文件系统路径，
保持原值。当前普通受跟踪目录均符合小写 `kebab-case`；剩余非 kebab-case 目录只限
上表的 Python、Vitest 和工具约定例外。

源码模块、Compose 服务名、容器名、卷名、环境变量、租户 ID、产品 ID、指标名和
已公开脚本命令仍是外部或持久化契约，本轮没有按外观做无依据的字符串替换。

## 检查方式

```powershell
python ./scripts/check-naming.py
python ./scripts/check-naming-migration.py
```

检查器会拒绝受 Git 跟踪路径中的非 ASCII 字符、空格、不安全字符、
大小写不敏感的路径冲突、未登记例外中的大写或非 kebab-case 目录段，以及文档、
资产和音频树中不符合命名规则的内容文件名。语言源文件按各自扩展名与生态规则
检查，不会套用内容文件规则。迁移记录检查器再以 Git 状态核对 rename 与导入新增
事实。根仓库 CI 运行上述检查。

## 不支持或已移除的运行名称

下列名称描述已移除的运行模式，不得重新用于受支持入口：

- `docker-compose.standalone.unsupported.yml`
- `docker-compose.dev.unsupported.yml`
- `docker-compose.prod.unsupported.yml`
- `rag_legacy_unsupported.py`
- `rag_api_unsupported.py`

这些文件仅作为 `code-learning/legacy/` 或
`code-learning/backend/tests/legacy/` 中的历史资料保留。
`code-learning/docker-compose.yml`、`docker-compose.fusion.yml` 和
`docker-compose.ha.yml` 是受支持的部署入口。`VECTOR_MODE=nexusflow` 是兼容标记，
不是可选模式；生产启动会拒绝 pgvector、SQLite、FAISS 和 Milvus 配置。
