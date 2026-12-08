# 09 · 知识库、文件入库、混合检索与严格失败关闭

- 场景 ID：`ERIS21-09`
- 类别：RAG
- 目标功能：创建一次性知识库，上传文档并等待入库，验证向量/稀疏/图检索和依赖故障时的 fail-closed。

## 前置条件

- Qdrant、LlamaIndex、embedding、rerank 可用

## 测试数据

- 一次性知识库：eris21-c4d3cf244e-kb
- 文档标记：eris21-c4d3cf244e

## 执行步骤

1. 通过内嵌控制台 API 创建知识库。
2. 上传带唯一标记的 Markdown 并等待任务完成。
3. 分别执行 vector、bm25 和可选 graph 检索。
4. 暂停 Qdrant 后重试检索并观察 503。
5. 恢复 Qdrant 后再次检索并删除知识库。

## 预期结果

- 文件和知识库创建返回成功。
- 向量与稀疏检索命中唯一标记。
- Qdrant 不可用时返回 CAPABILITY_UNAVAILABLE，恢复后重新成功。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | knowledge base created | {"knowledge_base":{"id":"81b9d762-69fe-4b9a-b5a1-923948736860","tenant_id":"code_learning","name":"eris21-c4d3cf244e-kb","description":"ERIS-21 disposable KB","created_at":"2026-12-05T05:00:21Z","updated_at":"2026-12-05T05:00:21Z","role":"kb:admin","status":"ACTIVE","created_by":"6e4b8f51-86cc-4543- |
| PASS | knowledge base id returned |  |
| PASS | document upload accepted | {"content_hash":"516023df10f4c6c4777f654dc042ad82ee6bcfd82f9f70348732de91839567e7","created":true,"message":"task accepted","object_key":"code_learning/81b9d762-69fe-4b9a-b5a1-923948736860/upload/ebc4171f-6de3-43c9-a8dc-a72aeb6e5c1e/eris21-c4d3cf244e.md","status":"PENDING","task_id":"63d72df8-5108-4 |
| PASS | document indexed | {'content_hash': '516023df10f4c6c4777f654dc042ad82ee6bcfd82f9f70348732de91839567e7', 'created_at': '2026-12-05T05:00:21Z', 'error_msg': '', 'file_name': 'eris21-c4d3cf244e.md', 'file_size': 222, 'file_type': 'md', 'kb_id': '81b9d762-69fe-4b9a-b5a1-923948736860', 'metadata': {'content_hash': '516023df10f4c6c4777f654dc042ad82ee6bcfd82f9f70348732de91839567e7', 'file_name': 'eris21-c4d3cf244e.md', 'file_size': '222', 'file_type': 'md', 'file_url': 'http://minio:9000/nexusflow/code_learning/81b9d762- |
| PASS | vector retrieval grounded | {'status': 200, 'code': '', 'trace_id': '20a336183559567b4c2ba10d4280feed', 'body': {'chunks': [{'chunk_id': '53b7b90b-dc4e-517c-852f-b1d106e0da94', 'content': '# eris21-c4d3cf244e\n\nERIS21 来源校验标记：eris21-c4d3cf244e。\n\nAscent 通过 NexusFlow、LlamaIndex 与 Qdrant 提供可引用的混合检索，严格模式下向量、稀疏和重排任一失败都必须关闭。', 'meta': {'chunk_count': '1', 'chunk_index': '0', 'chunk_window': '0-0', 'embedding_model': 'BAAI/bge-m3', 'file_name': 'eris21-c4d3cf244e.md', 'header_path': '/', 'kb_id': '81b9d762-69fe-4b9a-b5a1-923948 |
| PASS | bm25 retrieval grounded | {'status': 200, 'code': '', 'trace_id': '7c5c58a375f18f6d51f510490f7fe4c6', 'body': {'chunks': [{'chunk_id': '53b7b90b-dc4e-517c-852f-b1d106e0da94', 'content': '# eris21-c4d3cf244e\n\nERIS21 来源校验标记：eris21-c4d3cf244e。\n\nAscent 通过 NexusFlow、LlamaIndex 与 Qdrant 提供可引用的混合检索，严格模式下向量、稀疏和重排任一失败都必须关闭。', 'meta': {'chunk_count': '1', 'chunk_index': '0', 'chunk_window': '0-0', 'embedding_model': 'BAAI/bge-m3', 'file_name': 'eris21-c4d3cf244e.md', 'header_path': '/', 'kb_id': '81b9d762-69fe-4b9a-b5a1-923948 |
| PASS | graph retrieval | LightRAG graph route returned results |
| PASS | Qdrant fault injected |  |
| PASS | Qdrant outage fails closed | HTTP 503 code=CAPABILITY_UNAVAILABLE {"error":{"code":"CAPABILITY_UNAVAILABLE","message":"检索依赖不可用，请稍后重试","retryable":true}} |
| PASS | retrieval recovers after Qdrant resumes | {"chunks":[{"chunk_id":"53b7b90b-dc4e-517c-852f-b1d106e0da94","content":"# eris21-c4d3cf244e\n\nERIS21 来源校验标记：eris21-c4d3cf244e。\n\nAscent 通过 NexusFlow、LlamaIndex 与 Qdrant 提供可引用的混合检索，严格模式下向量、稀疏和重排任一失败都必须关闭。","meta":{"chunk_count":"1","chunk_index":"0","chunk_window":"0-0","embedding_model":"BAAI/bge-m3","file_name":"eris21-c4d3cf244e.md","header_path":"/","kb_id":"81b9d762-69fe-4b9a-b5a1-923948736 |

## 截图

[![rag-routes-and-fail-closed](09-rag-knowledge-base/01-rag-routes-and-fail-closed.png)](09-rag-knowledge-base/01-rag-routes-and-fail-closed.png)

截图：`09-rag-knowledge-base/01-rag-routes-and-fail-closed.png` — rag-routes-and-fail-closed

## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 删除本轮创建的知识库及其索引和文件。
- 知识库清理 HTTP 200。
