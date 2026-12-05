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
| PASS | API key created | {"api_key":{"id":"732d72cc-0caa-416a-876c-3f28e69df1f2","tenant_id":"code_learning","name":"eris21-c4d3cf244e-key","key_prefix":"nf-sk-da74e1","allowed_kb_ids":[],"scopes":["search:use"],"rate_limit_rpm":30,"status":"ACTIVE","expires_at":"2026-12-06T05:00:55.337490199Z","last_used_at":null,"created_ |
| PASS | API key revoked | {"api_key":{"id":"732d72cc-0caa-416a-876c-3f28e69df1f2","tenant_id":"code_learning","name":"eris21-c4d3cf244e-key","key_prefix":"nf-sk-da74e1","allowed_kb_ids":[],"scopes":["search:use"],"rate_limit_rpm":30,"status":"REVOKED","expires_at":"2026-12-06T05:00:55.33749Z","last_used_at":null,"created_by" |
| PASS | admin user created | {"user":{"id":"fe74e163-3ff1-484b-af23-b982a6a29210","tenant_id":"code_learning","username":"eris21-c4d3cf244e-user","roles":["student"],"departments":["eris21"],"status":"active","created_at":"2026-12-05T05:00:55Z","updated_at":"2026-12-05T05:00:55Z"}} |
| PASS | user directory readable | {"total":1,"users":[{"id":"fe74e163-3ff1-484b-af23-b982a6a29210","tenant_id":"code_learning","username":"eris21-c4d3cf244e-user","roles":["student"],"departments":["eris21"],"status":"active","created_at":"2026-12-05T05:00:55Z","updated_at":"2026-12-05T05:00:55Z"}]} |
| PASS | guardrail allows benign text | {"action":"allow","categories":null,"masked_text":"","mode":"enforce","policy_version":"2026-11-30.1","truncated":false} |
| PASS | guardrail flags policy text | {"action":"block","categories":[{"category":"porn","score":1,"detector":"rules"}],"masked_text":"","mode":"enforce","policy_version":"2026-11-30.1","truncated":false} |
| PASS | connector created | {"config":{"urls":["http://backend:8000/health"],"max_pages":1,"allow_private":true},"created_at":"2026-12-05T05:00:55.450911545Z","id":"81e8beab-1722-4470-a58e-e2c22fc42911","kb_id":"default","last_error":"","name":"eris21-c4d3cf244e-connector","schedule_cron":"","status":"IDLE","sync_cursor":{},"type":"web_crawler","updated_at":"2026-12-05T05:00:55.450911545Z"} |
| PASS | connector sync accepted | HTTP 202 |
| PASS | audit endpoint | HTTP 200 |
| PASS | feedback list 200 | {"count":1,"feedback":[{"id":"ff617968-9f1c-4c90-991c-c77357918f5f","tenant_id":"code_learning","user_id":"6e214773-8fb1-4887-9cb6-d41cb7133d02","subject_id":"e5a080de7effb5ef8ab1562b5f86b5d0","trace_id":"e5a080de7effb5ef8ab1562b5f86b5d0","name":"user.rating","rating":-1,"query":"Redis 持久化","meta":{ |

## 截图

[![admin-users](13-platform-admin/01-admin-users.png)](13-platform-admin/01-admin-users.png)

截图：`13-platform-admin/01-admin-users.png` — admin-users
[![admin-guardrail](13-platform-admin/02-admin-guardrail.png)](13-platform-admin/02-admin-guardrail.png)

截图：`13-platform-admin/02-admin-guardrail.png` — admin-guardrail
[![admin-feedback](13-platform-admin/03-admin-feedback.png)](13-platform-admin/03-admin-feedback.png)

截图：`13-platform-admin/03-admin-feedback.png` — admin-feedback
[![platform-admin-evidence](13-platform-admin/04-platform-admin-evidence.png)](13-platform-admin/04-platform-admin-evidence.png)

截图：`13-platform-admin/04-platform-admin-evidence.png` — platform-admin-evidence

[![01 failure](13-platform-admin/01-failure.png)](13-platform-admin/01-failure.png)

截图：`13-platform-admin/01-failure.png` — 01 failure
## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 吊销 API Key、删除一次性用户和连接器。
- 连接器清理 HTTP 200。
- 一次性用户清理 HTTP 200。
- API Key 复查/清理 HTTP 200。
