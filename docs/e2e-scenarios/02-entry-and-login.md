# 02 · 学习者登录、内嵌控制台与数字人公开入口

- 场景 ID：`ERIS21-02`
- 类别：身份与入口
- 目标功能：确认 Ascent 学习者入口、NexusFlow 内嵌控制台入口和数字人公开入口都从真实运行态可达。

## 前置条件

- 单机融合栈已启动
- 数字人 Vite preview 与 Kokoro 服务已启动

## 测试数据

- 管理员账号 admin
- 公开 /demo 使用绿色素材与 Kokoro

## 执行步骤

1. 打开学习者登录页并记录初始页面。
2. 通过统一入口登录并打开工作台。
3. 打开 /admin/engine/ 检查内嵌控制台。
4. 打开数字人 /demo 检查公开案例入口。

## 预期结果

- 登录页和登录后工作台均返回真实页面。
- 内嵌控制台使用同一 HttpOnly 登录态，不需要二次密码。
- 数字人公开案例显示素材来源与语音运行态。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | Ascent login rendered |  |
| PASS | Ascent workbench rendered |  |
| PASS | embedded NexusFlow console rendered |  |
| PASS | digital human /demo rendered |  |

## 截图

[![ascent-login](02-entry-and-login/01-ascent-login.png)](02-entry-and-login/01-ascent-login.png)

截图：`02-entry-and-login/01-ascent-login.png` — ascent-login
[![ascent-workbench](02-entry-and-login/02-ascent-workbench.png)](02-entry-and-login/02-ascent-workbench.png)

截图：`02-entry-and-login/02-ascent-workbench.png` — ascent-workbench
[![embedded-nexusflow-console](02-entry-and-login/03-embedded-nexusflow-console.png)](02-entry-and-login/03-embedded-nexusflow-console.png)

截图：`02-entry-and-login/03-embedded-nexusflow-console.png` — embedded-nexusflow-console
[![digital-human-public-entry](02-entry-and-login/04-digital-human-public-entry.png)](02-entry-and-login/04-digital-human-public-entry.png)

截图：`02-entry-and-login/04-digital-human-public-entry.png` — digital-human-public-entry
[![entry-summary](02-entry-and-login/05-entry-summary.png)](02-entry-and-login/05-entry-summary.png)

截图：`02-entry-and-login/05-entry-summary.png` — entry-summary

[![01 failure](02-entry-and-login/01-failure.png)](02-entry-and-login/01-failure.png)

截图：`02-entry-and-login/01-failure.png` — 01 failure
## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 只读与浏览器导航，没有创建业务对象。
