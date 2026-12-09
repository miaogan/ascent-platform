# 文档中心

请先阅读根目录 [README](../README.md)。公开文档围绕运行、审查和发布 Ascent
所需的问题组织：

| 主题 | 文档 |
| --- | --- |
| 产品与系统边界 | [架构](architecture.md) |
| 运行时与失败边界 | [能力边界](capability-boundary.md) |
| 五种产品能力动效与素材边界 | [Ascent 能力展示](ascent-capability-showcase.md) |
| 数字人与 NexusFlow 集成 | [Digital Human 集成](digital-human-nexusflow-integration.md) |
| 离线 ASR/TTS 能力与失败契约 | [语音能力](../nexus-flow/docs/speech-capabilities.md) |
| 共享语音档案、授权、版本与迁移 | [共享语音底座](../nexus-flow/docs/shared-voice-foundation.md) |
| 共享语音引擎分发与真实运行证据 | [共享语音运行时](../nexus-flow/docs/shared-voice-runtime.md) |
| 数字人导入来源与排除项 | [导入来源](../digital-human/docs/current/import-provenance.md) |
| 公开数字人快速案例 | [绿色资产演示](public-digital-human-quick-case.md) |
| 数字人集成回归 | [集成回归](integration-regression.md) |
| 受管资产护照 | [资产控制](../assets/README.md) |
| 单节点与高可用运行 | [部署](deployment.md) |
| 单节点实跑命令、验收与截图 | [本地单节点部署走查](local-deployment-walkthrough.md) |
| 多副本验证 | [高可用验证](ha.md) |
| 本地性能证据 | [容量](capacity.md) |
| 测试矩阵与证据 | [测试](testing.md) |
| 分场景全栈证据 | [ERIS-21 E2E 场景](e2e-scenarios/README.md) |
| RAGAS 评测闭环与实施验收 | [RAGAS 完整闭环](../nexus-flow/docs/rag-evaluation-closed-loop.md) |
| 提示词资产、发布与回滚治理 | [全链路提示词治理](../nexus-flow/docs/prompt-governance.md) |
| 评测、提示词与 trace 端到端关联 | [RAG 评测与提示词全链路关联](../nexus-flow/docs/rag-eval-prompt-traceability.md) |
| 公开树审计与安全态势 | [安全审计](security.md) |
| 成对发布清单与回滚 | [发布](release.md) |
| 第三方与内容许可 | [许可](licensing.md) |
| 仓库路径与文件命名 | [命名规范](naming.md) |
| 路径改名与保留例外清单 | [命名迁移清单](naming-migration.md) |

历史内部任务目录不属于公开仓库。权威架构、证据、发布边界和回滚规则统一维护
在本目录，避免出现两份会漂移的副本。

根仓库是唯一开发和发布检出目录。合并历史包含来自原 `code_learning` 和
`NexusFlow` 分支的路径范围导入；[发布](release.md)记录分支末端和验证命令。
