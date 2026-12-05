# 13 · API Key、用户、内容门禁、连接器与反馈详情

- 场景 ID：`ERIS21-13`
- 类别：平台管理
- 目标功能：验证内嵌控制台的管理 API 可完成一次性 API Key、用户、内容门禁、连接器和反馈审阅操作。

## 前置条件

- 管理员拥有 * 权限
- 内容门禁与连接器存储可用

## 测试数据

- 一次性 API Key/用户/连接器均使用 eris21- 前缀

## 执行步骤

1. 创建 API Key 并立即吊销。
2. 创建一次性用户并读取用户列表。
3. 运行正常/敏感文本门禁扫描。
4. 创建一次性连接器并删除。
5. 读取审计、反馈和工作流画布页面。

## 预期结果

- API Key、用户和连接器写入后读回可见。
- 门禁对敏感文本返回 block/review/mask。
- 审计/反馈/画布入口返回真实页面或明确权限错误。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | API key created | {"api_key":{"id":"1cb12bae-7402-48f9-912e-3bf911193a66","tenant_id":"code_learning","name":"eris21-9dfe862af2-key","key_prefix":"nf-sk-a4c63c","allowed_kb_ids":[],"scopes":["search:use"],"rate_limit_rpm":30,"status":"ACTIVE","expires_at":"2026-12-06T05:45:19.384894753Z","last_used_at":null,"created_ |
| PASS | API key revoked | {"api_key":{"id":"1cb12bae-7402-48f9-912e-3bf911193a66","tenant_id":"code_learning","name":"eris21-9dfe862af2-key","key_prefix":"nf-sk-a4c63c","allowed_kb_ids":[],"scopes":["search:use"],"rate_limit_rpm":30,"status":"REVOKED","expires_at":"2026-12-06T05:45:19.384894Z","last_used_at":null,"created_by |
| PASS | admin user created | {"user":{"id":"62fa110f-517c-4acc-9e6e-2ddba65a36f7","tenant_id":"code_learning","username":"eris21-9dfe862af2-user","roles":["student"],"departments":["eris21"],"status":"active","created_at":"2026-12-05T05:45:19Z","updated_at":"2026-12-05T05:45:19Z"}} |
| PASS | user directory readable | {"total":2,"users":[{"id":"1403f7f2-5761-4863-851c-f673b84ce96e","tenant_id":"code_learning","username":"eris21-7e3fd0635f-user","roles":["student"],"departments":["eris21"],"status":"active","created_at":"2026-12-05T05:44:49Z","updated_at":"2026-12-05T05:44:49Z"},{"id":"62fa110f-517c-4acc-9e6e-2ddb |
| PASS | guardrail allows benign text | {"action":"allow","categories":null,"masked_text":"","mode":"enforce","policy_version":"2026-11-30.1","truncated":false} |
| PASS | guardrail flags policy text | {"action":"block","categories":[{"category":"porn","score":1,"detector":"rules"}],"masked_text":"","mode":"enforce","policy_version":"2026-11-30.1","truncated":false} |
| PASS | connector created | {"config":{"urls":["http://backend:8000/health"],"max_pages":1,"allow_private":true},"created_at":"2026-12-05T05:45:19.471366441Z","id":"58d1c993-a25f-47a4-b806-21e389b85364","kb_id":"default","last_error":"","name":"eris21-9dfe862af2-connector","schedule_cron":"","status":"IDLE","sync_cursor":{},"type":"web_crawler","updated_at":"2026-12-05T05:45:19.471366441Z"} |
| PASS | connector sync accepted | HTTP 202 |
| PASS | guardrail audit knowledge base created | {"knowledge_base":{"id":"cb7c7af3-50f0-465c-95b5-dc6ad82f2a06","tenant_id":"code_learning","name":"eris21-9dfe862af2-audit-kb","description":"ERIS-21 guardrail audit fixture","created_at":"2026-12-05T05:45:19Z","updated_at":"2026-12-05T05:45:19Z","role":"kb:admin","status":"ACTIVE","created_by":"6e4 |
| PASS | guardrail blocks RAG chat | {"conversation_id":"abe67a4168d745dcba066277a14e9e9b","message_id":"bc7c7cd853684501a4af7d35a6df342a","answer":"抱歉，该内容不符合平台内容规范，无法提供回答。","citations":[],"trace_id":null,"created_at":"2026-12-05T05:45:19.524085+00:00","usage":null,"blocked":true} |
| PASS | audit query returns blocked-chat event | {"events":[{"id":"aud-dd57f3dcc14a","ts":1796449519.510077,"action":"guardrail.input_block","tenant_id":"code_learning","user_id":"6e4b8f51-86cc-4543-a3fd-08d6dec8e0f4","trace_id":"","resource":"chat","risk":"read","decision":"block","status":"blocked","detail":{"categories":["porn"],"policy_version":"2026-11-30.1"}},{"id":"aud-368c28694f35","ts":1796449489.507787,"action":"guardrail.input_block","tenant_id":"code_learning","user_id":"6e4b8f51-86cc-4543-a3fd-08d6dec8e0f4","trace_id":"","resource |
| PASS | feedback list 200 | {"count":1,"feedback":[{"id":"ff617968-9f1c-4c90-991c-c77357918f5f","tenant_id":"code_learning","user_id":"6e214773-8fb1-4887-9cb6-d41cb7133d02","subject_id":"e5a080de7effb5ef8ab1562b5f86b5d0","trace_id":"e5a080de7effb5ef8ab1562b5f86b5d0","name":"user.rating","rating":-1,"query":"Redis 持久化","meta":{ |
| PASS | connector removed | delete HTTP 200, readback HTTP 404 |
| PASS | admin user removed | delete HTTP 200, readback HTTP 404 |

## 截图

[![admin-users](13-platform-admin/01-admin-users.png)](13-platform-admin/01-admin-users.png)

截图：`13-platform-admin/01-admin-users.png` — admin-users
[![01 failure](13-platform-admin/01-failure.png)](13-platform-admin/01-failure.png)

截图：`13-platform-admin/01-failure.png` — 01 failure
[![admin-guardrail](13-platform-admin/02-admin-guardrail.png)](13-platform-admin/02-admin-guardrail.png)

截图：`13-platform-admin/02-admin-guardrail.png` — admin-guardrail
[![admin-audit](13-platform-admin/03-admin-audit.png)](13-platform-admin/03-admin-audit.png)

截图：`13-platform-admin/03-admin-audit.png` — admin-audit
[![admin-feedback](13-platform-admin/04-admin-feedback.png)](13-platform-admin/04-admin-feedback.png)

截图：`13-platform-admin/04-admin-feedback.png` — admin-feedback
[![platform-admin-evidence](13-platform-admin/05-platform-admin-evidence.png)](13-platform-admin/05-platform-admin-evidence.png)

截图：`13-platform-admin/05-platform-admin-evidence.png` — platform-admin-evidence

## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 吊销 API Key、删除一次性用户和连接器。
- 连接器清理 HTTP 200。
- 门禁审计知识库清理 HTTP 200。
- 一次性用户清理 HTTP 200。
- API Key 复查/清理 HTTP 200。
