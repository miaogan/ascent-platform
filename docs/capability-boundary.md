# 能力边界

Ascent 只支持一种运行架构：融合栈。`code_learning` 是学习者应用；NexusFlow 负责
身份、知识库、文档处理、检索、模型、沙箱执行、工作流和长期记忆。

## 支持的拓扑

| 拓扑 | 入口 | 状态 |
| --- | --- | --- |
| 融合单节点 | `http://127.0.0.1:8080` | 支持 |
| 融合本地高可用夹具 | `http://127.0.0.1:18080` | 支持 |
| 使用本地 PostgreSQL/pgvector 的独立学习者后端 | 无 | 不支持 |
| 使用 FAISS、SQLite 向量或 Milvus 的独立学习者后端 | 无 | 不支持 |
| 带有本地模型降级的学习者后端 | 无 | 不支持 |

`code_learning/legacy/` 下的文件是历史迁移参考，不受支持的启动脚本引用，也不得
用于创建第二套应用栈。

`alt-cunningham/` 导入与学习者应用使用同一融合 AI 边界。融合模式下，文本生成、
嵌入、知识检索和长期记忆均调用 NexusFlow；媒体流水线保留在本地。旧模型、嵌入、
检索和记忆适配器只是显式开发模式兼容代码，绝不能作为生产降级。完整契约见
[Alt Cunningham 与 NexusFlow 集成](alt-cunningham-nexusflow-integration.md)。

## 融合模式的必需依赖

- NexusFlow Gateway 和经过认证的 RS256 身份。
- 由 PostgreSQL、LlamaIndex 和 Qdrant 支撑的 NexusFlow 知识库 API。
- Qdrant 稠密与稀疏配套索引。缺少稀疏配套的稠密知识库属于索引失败，不能成为
  在应用内扫描并评分的理由。
- 已配置的嵌入服务；请求重排时还需要已配置的重排器。两者都不能被低质量排序
  替代。
- NexusFlow LLM 网关或其已配置的模型提供方。
- 离线语音能力所需的 NexusFlow speech-service 及其已配置 ASR/TTS 提供方。
- 共享 Redis 与 PostgreSQL。
- 负责记忆召回、抽取、列表和删除的 NexusFlow 长期记忆 Agent。

Ascent Compose 配置设置 `MEMORY_STRICT=true`。记忆抽取依赖已配置 LLM，召回依赖
已配置嵌入服务，向量依赖 Qdrant。服务缺失时产生错误，不会回退到 pgvector、
词法、内存或规则结果。

依赖缺失属于部署故障，不能替换为本地索引、本地向量、缓存成功响应、规则生成答案
或隐式低质量模式。

## 失败契约

融合能力失败使用稳定错误封装：

```json
{
  "error": {
    "code": "CAPABILITY_UNAVAILABLE",
    "message": "该能力当前不可用：...，请稍后重试",
    "retryable": true
  }
}
```

| 条件 | 后端行为 | 学习者 UI 行为 |
| --- | --- | --- |
| NexusFlow 不可达、超时或返回 5xx | `503 CAPABILITY_UNAVAILABLE`；不发起本地调用 | 显示中文不可用提示和重试建议 |
| LlamaIndex 或嵌入服务不可用 | NexusFlow 失败；学习者后端返回 `503` | 不把空结果或降级检索显示为成功 |
| Qdrant 不可用或没有有依据的证据 | RAG 回答以 `CAPABILITY_UNAVAILABLE` 失败关闭 | 留在当前页面并显示明确重试信息 |
| 稀疏配套索引、重排器或父级扩展失败 | NexusFlow 使搜索失败；不返回本地 BM25 或仅 RRF 替代结果 | 显示相同的明确不可用状态 |
| 请求可选图路由但没有 LightRAG/LLM | NexusFlow 返回 `503`；不构建共现词图 | 显示图检索不可用 |
| NexusFlow 身份缺失或过期 | `401 AUTH_REQUIRED` | 返回登录页 |
| 调用本地 `/api/rag/rebuild` 或 `/api/rag/ingest` | `503 CAPABILITY_UNAVAILABLE` | 隐藏本地索引控制 |
| 长期记忆读取、写入或删除失败 | `503 CAPABILITY_UNAVAILABLE`；不回退到本地 `taifu_memories` | 显示可用性通知 |
| 语音提供方、对象存储或 speech-service 失败 | `503 CAPABILITY_UNAVAILABLE`；不回退到 EdgeTTS、StubASR、静音或本地模型 | 显示语音不可用并允许重试 |
| 可选工作流、图片或模型能力未配置 | `503 CAPABILITY_UNAVAILABLE` | 显示明确不可用通知 |

## 保留代码及原因

- 历史检索单元测试和算法保留在明确标为 `unsupported` 的测试或模块路径中，用于
  迁移对照。融合 RAG 路由不会导入这些代码，学习者生产依赖中也已移除可选的
  FAISS、Milvus 和 LlamaIndex 包。
- PostgreSQL 仍同时保存学习者业务表与 NexusFlow 平台表。融合配置下，
  `code_learning` 不再创建或填充第二份 pgvector/RAG 索引。
- 本地会话摘要和产品自有评估记录仍属于本地业务状态。用户长期记忆通过
  NexusFlow 读写。
- 只有 `QUERY_GRAPH_ROUTE_ENABLED=true` 时才注册可选图路由，并且还需要可工作的
  LightRAG/LLM 后端（`LLAMAINDEX_LIGHTRAG_ENABLED=true` 和
  `LLAMAINDEX_LLM_*`）。历史共现图保持为隔离兼容代码，不属于融合降级。

## 恢复

1. 恢复失败的 NexusFlow 依赖并检查其健康端点。
2. 检查网关搜索/问答和 Agent Hub 记忆端点。
3. 重试学习者请求；第一次成功请求必须来自 NexusFlow，不能来自本地降级。
4. 不得把 `NEXUSFLOW_ENABLED=false`、本地向量模式或本地模型配置重新引入为事故
   临时方案。
