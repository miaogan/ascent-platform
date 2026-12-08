# 03 · 登录、刷新、登出与无效令牌

- 场景 ID：`ERIS21-03`
- 类别：身份与权限
- 目标功能：验证身份令牌从签发到刷新、吊销和拒绝的完整生命周期。

## 前置条件

- 统一身份服务与 Redis 可用
- 测试管理员凭据有效

## 测试数据

- 临时租户标识：code_learning
- 不记录任何令牌明文

## 执行步骤

1. 通过统一入口登录并读取 /api/me。
2. 通过内嵌控制台读取 /v1/me。
3. 使用 refresh_token 换取新令牌。
4. 登出旧访问令牌并重放 /v1/me。
5. 使用构造的无效令牌访问受保护接口。

## 预期结果

- 登录、身份读取和刷新返回 200。
- 登出后的旧访问令牌返回 401。
- 无效令牌返回 401，不进入业务接口。

## 实际结果

**结论：PASS**

- 管理员权限：None

| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | gateway login 200 | {"access_token":"<redacted> |
| PASS | gateway /v1/me 200 | {"departments":[],"email":"","permissions":["*"],"roles":["admin"],"status":"active","tenant_id":"code_learning","user_id":"6e4b8f51-86cc-4543-a3fd-08d6dec8e0f4","username":"admin"} |
| PASS | learner /api/me 200 | {"id":"6e4b8f51-86cc-4543-a3fd-08d6dec8e0f4","email":"","display_name":"学员","role":"admin","permissions":["*"],"is_admin":true,"key_mode":"own","ai_capability":"full","ai_base_url":"","ai_model":"","ai_json_mode":"json_object","ai_masked_key":"<redacted>","ai_updated_at":"","ai_quota_used":0,"ai_quota_limit": |
| PASS | refresh 200 | {"access_token":"<redacted> |
| PASS | logout 200 | {"ok":true} |
| PASS | logged-out token rejected | {"error":"token revoked"} |
| PASS | invalid token 401 | {"error":"invalid token"} |

## 截图

[![identity-lifecycle](03-identity-lifecycle/01-identity-lifecycle.png)](03-identity-lifecycle/01-identity-lifecycle.png)

截图：`03-identity-lifecycle/01-identity-lifecycle.png` — identity-lifecycle

## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 令牌只在内存中使用，场景结束即丢弃。
