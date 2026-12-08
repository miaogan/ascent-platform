# 10 · 问答引用与长期记忆新增、召回、删除

- 场景 ID：`ERIS21-10`
- 类别：RAG
- 目标功能：在一次性知识库上完成带引用问答，并通过 NexusFlow 写入、读取、删除长期记忆。

## 前置条件

- 知识库、检索与记忆 Agent 可用

## 测试数据

- 知识库/文档/记忆均使用 eris21-c4d3cf244e
- 合成偏好内容，不含真实个人信息

## 执行步骤

1. 创建一次性知识库并上传文档。
2. 通过学习者 RAG 接口执行问答并记录引用。
3. 向记忆 Agent 抽取测试偏好。
4. 列出本人记忆并通过统一入口删除。

## 预期结果

- 回答返回非空文本和至少一条白名单引用。
- 新记忆可被本人读取，删除后不可见。
- 临时知识库和索引对象全部清理。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | disposable KB created | {"knowledge_base":{"id":"86301b77-41f8-4bf0-b932-b5345f2d00f3","tenant_id":"code_learning","name":"eris21-c4d3cf244e-chat","description":"ERIS-21 chat memory KB","created_at":"2026-12-05T05:00:38Z","updated_at":"2026-12-05T05:00:38Z","role":"kb:admin","status":"ACTIVE","created_by":"6e4b8f51-86cc-45 |
| PASS | document ready for Q&A | {'content_hash': '516023df10f4c6c4777f654dc042ad82ee6bcfd82f9f70348732de91839567e7', 'created_at': '2026-12-05T05:00:38Z', 'error_msg': '', 'file_name': 'eris21-c4d3cf244e.md', 'file_size': 222, 'file_type': 'md', 'kb_id': '86301b77-41f8-4bf0-b932-b5345f2d00f3', 'metadata': {'chapter_id': 'eris21-rag', 'content_hash': '516023df10f4c6c4777f654dc042ad82ee6bcfd82f9f70348732de91839567e7', 'file_name': |
| PASS | RAG chat 200 | {"conversation_id":"e62dbeee96b84e5cb6f88cf58a34b5c6","message_id":"6d24dd584cc347a6bb42601371e167d1","answer":"根据资料 [1]，在文档 eris21-c4d3cf244e 中，严格模式下向量、稀疏和重排任一失败时都必须关闭。","citations":[{"chunk_id":"f26ed293-8a1d-5fef-a5dc-535772424180","content":"# eris21-c4d3cf244e\n\nERIS21 来源校验标记：eris21-c4d3cf244e。\n\nAscent 通过 NexusFlow、LlamaIndex 与 Qdrant 提供可引用的混合检索，严格模式下向量、稀疏和重排任一失败都必须关闭。","score":0.016393,"meta":{"chapter_id":"eris21-rag","chunk_count":"1","chunk_index":"0","chunk_window":"0-0","embedding_ |
| PASS | RAG chat returned citations | {'conversation_id': 'e62dbeee96b84e5cb6f88cf58a34b5c6', 'message_id': '6d24dd584cc347a6bb42601371e167d1', 'answer': '根据资料 [1]，在文档 eris21-c4d3cf244e 中，严格模式下向量、稀疏和重排任一失败时都必须关闭。', 'citations': [{'chunk_id': 'f26ed293-8a1d-5fef-a5dc-535772424180', 'content': '# eris21-c4d3cf244e\n\nERIS21 来源校验标记：eris21-c4d3cf244e。\n\nAscent 通过 NexusFlow、LlamaIndex 与 Qdrant 提供可引用的混合检索，严格模式下向量、稀疏和重排任一失败都必须关闭。', 'score': 0.016393, 'meta': {'chapter_id': 'eris21-rag', 'chunk_count': '1', 'chunk_index': '0', 'chunk_windo |
| PASS | memory extraction 200 | {"created":2,"merged":0,"memories":[{"id":"e2a129274fc5400f899f07a55d5e0479","content":"用户要求记住标识符 eris21-c4d3cf244e。","kind":"fact","expires_at":null,"created_at":"2026-12-05T05:00:46.846380+00:00","updated_at":"2026-12-05T05:00:46.846380+00:00","account_id":"6e4b8f51-86cc-4543-a3fd-08d6dec8e0f4","persona_id":"_default","team_id":"_default","profile":"private","shareable":false,"score":0.0},{"id": |
| PASS | memory list through learner API 200 | {"items":[{"id":"e2a129274fc5400f899f07a55d5e0479","content":"用户要求记住标识符 eris21-c4d3cf244e。","created_at":"2026-12-05T05:00:46.846380+00:00"},{"id":"bd40a57442204b568652e7f2f4b4d391","content":"用户偏好回答时先给结论，再列证据与下一步。","created_at":"2026-12-05T05:00:46.846380+00:00"}]} |
| PASS | new memory visible to owner | created=['e2a129274fc5400f899f07a55d5e0479', 'bd40a57442204b568652e7f2f4b4d391'], listed=['bd40a57442204b568652e7f2f4b4d391', 'e2a129274fc5400f899f07a55d5e0479'] |
| PASS | memory recall conversation 200 | {"reply":"这次回答涉及系统内部配置，已拦截。请换个问法，或直接看教程里的对应章节。","citations":[],"materials_used":3,"dropped_citations":0,"summary_used":false,"memories_used":2,"memories_added":0,"detail":null,"notice":"","created_at":"2026-12-05T05:00:47.979817+00:00"} |

## 截图

[![rag-chat-and-memory](10-rag-chat-memory/01-rag-chat-and-memory.png)](10-rag-chat-memory/01-rag-chat-and-memory.png)

截图：`10-rag-chat-memory/01-rag-chat-and-memory.png` — rag-chat-and-memory

## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 删除临时知识库、任务和本轮创建的长期记忆。
- 记忆清理 e2a12927… HTTP 200。
- 记忆清理 bd40a574… HTTP 200。
- 临时知识库清理 HTTP 200。
