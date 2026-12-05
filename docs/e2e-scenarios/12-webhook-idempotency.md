# 12 · 事件订阅、真实投递与重复事件幂等

- 场景 ID：`ERIS21-12`
- 类别：Agent 与工作流
- 目标功能：创建一次性 Webhook 订阅，把 task.completed 通过内部事件入口投递两次，核对投递与落库只发生一次。

## 前置条件

- 网关内部事件 token、加密密钥和共享 PostgreSQL 可用

## 测试数据

- 事件/任务 ID 使用 eris21-webhook-*
- 订阅结束后删除

## 执行步骤

1. 生成一次性订阅密钥。
2. 创建 task.completed 订阅。
3. 通过 /v1/internal/events 重复投递同一事件。
4. 轮询投递记录并查询 PostgreSQL 行数。
5. 删除订阅和事件记录。

## 预期结果

- 订阅创建成功，两次事件接收均返回 202。
- 两次投递均为 SUCCESS。
- 数据库只保存一条任务事件，重复内容不产生重复行。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | webhook subscription created | {"secret":"<redacted>","webhook":{"id":"8e60b021-9e81-4bcb-a2fe-d0434bf5dbff","tenant_id":"code_learning","name":"eris21-85271890e8-webhook","target_url":"http://backend:8000/api/webhooks/nexusflow/task-completed","events":["task.completed"],"is_active":true,"created_at":"2026-12-05T05:07:26.696319Z","updated_at":"2026-12- |
| PASS | event ingest accepted | {"accepted":true,"event_id":"eris21-85271890e8-event"} |
| PASS | event ingest accepted | {"accepted":true,"event_id":"eris21-85271890e8-event"} |
| PASS | both webhook deliveries succeeded | [{'id': '1ccc6941-9c46-4094-ad3f-1d7c04e354a1', 'tenant_id': 'code_learning', 'webhook_id': '8e60b021-9e81-4bcb-a2fe-d0434bf5dbff', 'event_type': 'task.completed', 'payload': {'id': 'eris21-85271890e8-event', 'data': {'kb_id': 'default', 'status': 'succeeded', 'task_id': 'eris21-85271890e8-task', 'file_name': 'eris21-85271890e8.md'}, 'type': 'task.completed', 'tenant_id': 'code_learning', 'created_at': '2026-12-05T05:07:26.709171982Z'}, 'attempt_count': 1, 'http_status': 204, 'response_body': '' |
| PASS | duplicate webhook stored once | database count='1', stderr= |

## 截图

[![webhook-idempotency](12-webhook-idempotency/01-webhook-idempotency.png)](12-webhook-idempotency/01-webhook-idempotency.png)

截图：`12-webhook-idempotency/01-webhook-idempotency.png` — webhook-idempotency

[![01 evidence](12-webhook-idempotency/01-evidence.png)](12-webhook-idempotency/01-evidence.png)

截图：`12-webhook-idempotency/01-evidence.png` — 01 evidence
## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 删除一次性订阅与对应 nf_task_events 行。
- Webhook 订阅清理 HTTP 200。
- 已删除本轮 webhook 任务事件行。
