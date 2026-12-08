# 04 · 改密、停用、恢复与旧令牌失效

- 场景 ID：`ERIS21-04`
- 类别：身份与权限
- 目标功能：用一次性用户验证账号状态变化能立即阻止旧令牌并允许恢复后的新登录。

## 前置条件

- 管理员可创建用户和修改状态

## 测试数据

- 用户名/密码/标记全部使用 eris21- 前缀
- 测试结束后删除一次性用户

## 执行步骤

1. 创建一次性学生用户并登录。
2. 修改密码并重放旧访问令牌。
3. 管理员停用账号并拒绝登录。
4. 管理员恢复账号并用新密码登录。
5. 删除一次性用户。

## 预期结果

- 改密后旧令牌返回 401。
- 停用后登录被拒绝。
- 恢复后新密码可登录。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | temporary user created | {"user":{"id":"6f67ade9-edfa-46d0-b9b6-676db3c01367","tenant_id":"code_learning","username":"eris21-user-834d86c5","roles":["student"],"departments":["eris21"],"status":"active","created_at":"2026-12-05T05:07:39Z","updated_at":"2026-12-05T05:07:39Z"}} |
| PASS | temporary user login | {"access_token":"<redacted> |
| PASS | password change accepted |  |
| PASS | old token invalid after password change |  |
| PASS | temporary user disabled | {"user":{"id":"6f67ade9-edfa-46d0-b9b6-676db3c01367","tenant_id":"code_learning","username":"eris21-user-834d86c5","roles":["student"],"departments":["eris21"],"status":"disabled","created_at":"2026-12-05T05:07:39Z","updated_at":"2026-12-05T05:07:39Z"}} |
| PASS | disabled login rejected | {"error":"user disabled"} |
| PASS | temporary user restored | {"user":{"id":"6f67ade9-edfa-46d0-b9b6-676db3c01367","tenant_id":"code_learning","username":"eris21-user-834d86c5","roles":["student"],"departments":["eris21"],"status":"active","created_at":"2026-12-05T05:07:39Z","updated_at":"2026-12-05T05:07:39Z"}} |
| PASS | restored login succeeds |  |

## 截图

[![account-state](04-account-state/01-account-state.png)](04-account-state/01-account-state.png)

截图：`04-account-state/01-account-state.png` — account-state

## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 通过 DELETE /v1/users/{id} 清理一次性用户。
- 用户清理 HTTP 200; id=6f67ade9…
