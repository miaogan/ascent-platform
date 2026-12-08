# 20 · HA 跨副本身份、共享限流与业务请求

- 场景 ID：`ERIS21-20`
- 类别：平台基础与身份
- 目标功能：通过稳定 edge 访问双副本服务，验证身份、令牌失效和 API Key 限流跨副本一致。

## 前置条件

- HA 项目具备两个 Gateway/Auth/User/Query/Worker 副本
- HA edge 在 18080

## 测试数据

- 临时用户与 API Key 使用 eris21- 前缀
- 由现有 verify_local_ha.py 实际执行

## 执行步骤

1. 运行双副本启动检查。
2. 执行 verify_local_ha.py。
3. 记录跨副本响应头、限流状态和资源清理。

## 预期结果

- 所有应用副本健康且 edge /health 返回 200。
- 跨副本请求命中至少两个副本。
- 共享限流不被副本数放大，旧令牌在任一副本立即失效。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | HA verifier completed |  |
| PASS | HA report has checks | {'ok': True, 'base_url': 'http://127.0.0.1:18080', 'checks': [{'name': 'edge.health', 'ok': True, 'status': 200, 'replica': '93dcac94043b', 'detail': ''}, {'name': 'identity.admin_login', 'ok': True, 'status': 200, 'replica': '30fc118d4901', 'detail': ''}, {'name': 'code_learning.login', 'ok': True, 'status': 200, 'replica': '93dcac94043b', 'detail': ''}, {'name': 'rag.seed_upload', 'ok': True, 's |
| PASS | cross-replica identity and rate-limit checks | ['edge.health', 'identity.admin_login', 'code_learning.login', 'rag.seed_upload', 'rag.seed_indexed', 'rag.seeded_search', 'rag.search_has_nexusflow_hits', 'business.me.cross_replica', 'gateway.me.cross_replica', 'rag.search', 'rag.seed_cleanup', 'rag.local_index_disabled', 'memory.list_via_nexusflow', 'sandbox.execute', 'workflow.noop', 'resume.upload_parse', 'resume.read_after_upload', 'resume.cleanup', 'api_key.create', 'rate_limit.api_key_shared', 'api_key.cleanup', 'identity.user_create', 'identity.temp_user_login', 'identity.token_across_gateways', 'identity.logout', 'identity.logout_immediate_cross_replica', 'identity.login_before_password_change', 'identity.change_password', 'identity.password_invalidates_access', 'identity.password_invalidates_refresh', 'identity.login_after_password_change', 'identity.user_cleanup', 'memory.extract_via_nexusflow', 'memory.list_after_extract', 'memory.content_visible_to_owner', 'memory.cleanup', 'webhook.subscription_create', 'webhook.event_ingest', 'webhook.event_ingest', 'webhook.delivery_success', 'webhook.duplicate_idempotent', 'webhook.subscription_cleanup', 'edge.embedded_console', 'identity.admin_login', 'rate_limit.tenant_shared'] |

## 截图

[![ha-cross-replica](20-ha-cross-replica/01-ha-cross-replica.png)](20-ha-cross-replica/01-ha-cross-replica.png)

截图：`20-ha-cross-replica/01-ha-cross-replica.png` — ha-cross-replica

## 复跑与自动化

- 自动化入口：`powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action verify -Replicas 2`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- HA harness 清理一次性用户、API Key、知识库和上传任务。
