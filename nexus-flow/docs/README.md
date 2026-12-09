# NexusFlow 文档中心

按你的角色选择入口：

| 角色 | 推荐阅读 | 内容 |
| --- | --- | --- |
| 共享语音运行时 | [运行时与迁移](./shared-voice-runtime.md) | 引擎分发、Worker 环境、真实 E2E、兼容清理与回滚 |
| 首次体验 | [快速上手](./quickstart.md) | 10 分钟启动、导入示例数据、走通上传→检索→问答→工作流→审批 |
| 业务/运营 | [用户使用指南](./user-guide.md) | 控制台各页面、知识库与权限、检索问答、审批、API Key、Webhook、连接器、常见问题 |
| 调试/排障 | [用户使用指南 · 智能问答](./user-guide.md#33-智能问答) | 运行轨迹坞、调试画布、步骤回放、子 Agent 内部循环、上下文统计、重新问答与回退 |
| 集成开发 | [用户使用指南 · API 速查](./user-guide.md#4-api-速查) | 认证方式、接口清单、OpenAI 兼容端点、Webhook 签名 |
| 运维/SRE | [部署指南](./deployment.md) | Kubernetes 部署、HPA、存储、沙箱后端、功能开关与回滚 |
| RAG 演示与检索评测 | [一键演示与验收](./rag-demo-acceptance.md) | manifest、真实模型、120 条金标、自检、指标和已知边界 |
| RAGAS 闭环设计 | [RAGAS 完整闭环](./rag-evaluation-closed-loop.md) | 数据集/运行快照/指标/报告/门禁/迁移和验收 |
| 提示词治理 | [全链路提示词治理](./prompt-governance.md) | 实际入口盘点、不可变版本、alias、审批、渲染、trace 和回滚 |
| 评测与提示词关联 | [全链路关联](./rag-eval-prompt-traceability.md) | 端到端架构、能力矩阵、P0 范围和分阶段实施 |
| 语音能力 | [离线 ASR/TTS](./speech-capabilities.md) | `asset_id`、应用接口、工作流节点、队列/超时、计费审计与失败语义 |
| 语音工作台 | [共享语音训练与产物](./voice-workbench.md) | 素材/授权、能力 schema、训练任务、产物、版本、grant 与归档 |
| 共享声线 | [共享语音底座](./shared-voice-foundation.md) | Profile、授权、模型版本、训练、产品 grant、审计、迁移与回滚 |
| 安全/合规 | [LLM 内容门禁设计](../.trae/documents/llm_guardrail_design.md) | 输入/输出规则、观察与强制模式、租户策略、事件审计 |
| 架构评审 | [系统架构](./architecture.md) | 服务边界、数据流、检索与 Agent 调度设计 |
| 数据/平台 | [数据模型](./schema-enterprise-v1-1-to-1-5.sql) | 企业版表结构（身份、知识库、审批、审计等） |
| 质量验证 | [全流程验证证据](./e2e-evidence.md) | 一次真实运行的 ID、召回数量、引用与工作流结果 |
| 项目展示 | [项目海报（HTML）](./poster.html) | 一页式项目介绍；公开版不含预置口令或截图导出 |

其他资源：

- [README](../README.md)：仓库总览、服务目录、开发者命令、实现边界
- [LLM 内容门禁设计](../.trae/documents/llm_guardrail_design.md)：本地规则引擎、租户策略、事件与分阶段方案
- [示例数据](../examples/demo)：示例文档与可运行工作流
- [种子脚本](../scripts/seed_demo_data.py)：一键导入示例知识库、账号与 API Key
- [全流程脚本](../scripts/e2e_demo.py)：生成最新验证证据

## 文档维护约定

- 用户可见的行为、权限、默认开关发生变化时，同步更新 `user-guide.md` 与 `quickstart.md`。
- 新增网关端点、持久化字段或调试能力时，同步根 [`README.md`](../README.md) 的接口表、Agent Hub 协议与「当前实现边界」。
- 新增示例或调整示例目录结构时，更新 `examples/demo/README.md`。
- 发布前运行 `python scripts/e2e_demo.py --output docs/e2e-evidence.md` 刷新证据。
