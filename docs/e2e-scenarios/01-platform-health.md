# 01 · 统一入口、健康检查与关键依赖状态

- 场景 ID：`ERIS21-01`
- 类别：平台基础
- 目标功能：验证单机融合栈的用户入口、后端健康、平台组件能力和共享依赖是否同时可用。

## 前置条件

- 单机融合栈已启动
- 本地 .env 中存在测试管理员凭据

## 测试数据

- 入口：http://127.0.0.1:8080
- 本次标记：eris21-c4d3cf244e

## 执行步骤

1. 请求统一入口 /health。
2. 读取 /admin/engine/api/v1/system/capabilities。
3. 核对 PostgreSQL、Redis、LlamaIndex/Qdrant 和模型能力的实际状态。

## 预期结果

- /health 返回 200，且 db_status=up、redis_status=up。
- 平台能力接口返回 200，并列出组件状态。
- 锁定依赖在证据中如实显示，不以空成功替代不可用。

## 实际结果

**结论：PASS**

- 依赖状态：db=up, redis=up
- 平台组件：guardrail, llm_chat, parser, queue, sandbox, speech, state_store, vector_index

| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | entry /health 200 |  |
| PASS | PostgreSQL up | {'status': 'ok', 'version': '0.4.0', 'ai_configured': True, 'db': 'postgresql', 'db_status': 'up', 'redis_status': 'up', 'db_replica': 'na', 'rag_embedder': 'nexusflow', 'ai_provider': 'nexusflow', 'ai_model': 'deepseek-chat', 'ai_json_mode': 'none'} |
| PASS | Redis up | {'status': 'ok', 'version': '0.4.0', 'ai_configured': True, 'db': 'postgresql', 'db_status': 'up', 'redis_status': 'up', 'db_replica': 'na', 'rag_embedder': 'nexusflow', 'ai_provider': 'nexusflow', 'ai_model': 'deepseek-chat', 'ai_json_mode': 'none'} |
| PASS | platform capabilities 200 |  |
| PASS | capability inventory non-empty | {'guardrail': {'driver': 'rules-local', 'degraded': False, 'detail': '/etc/nexusflow/guardrail/policy.json'}, 'llm_chat': {'driver': 'extractive-fallback', 'degraded': True}, 'parser': {'driver': 'mock', 'degraded': True}, 'queue': {'driver': 'rabbitmq', 'degraded': False}, 'sandbox': {'driver': 'local', 'degraded': True}, 'speech': {'driver': 'speech-service', 'degraded': False, 'detail': 'http://speech-service:8083'}, 'state_store': {'driver': 'redis', 'degraded': False}, 'vector_index': {'driver': 'memory', 'degraded': True}} |

## 截图

[![health-and-dependencies](01-platform-health/01-health-and-dependencies.png)](01-platform-health/01-health-and-dependencies.png)

截图：`01-platform-health/01-health-and-dependencies.png` — health-and-dependencies

## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 只读场景，没有创建测试对象。
