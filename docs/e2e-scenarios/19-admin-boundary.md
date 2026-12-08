# 19 · 内嵌管理入口、未授权 404 与公开树边界

- 场景 ID：`ERIS21-19`
- 类别：管理入口与缺口
- 目标功能：验证未登录访问管理台伪装为 404，管理员可进入，同时未知页面返回产品 404。

## 前置条件

- 单机融合栈已启动

## 测试数据

- 匿名访问 /admin/engine/
- 管理员浏览器会话
- 不存在的公开页面

## 执行步骤

1. 匿名请求管理入口并记录状态。
2. 登录后打开内嵌管理入口。
3. 打开不存在的学习者页面。

## 预期结果

- 匿名访问管理入口返回 404，不泄露管理入口存在性。
- 管理员可看到并使用内嵌控制台。
- 公开未知页面返回产品内 404 页面。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | anonymous admin request hidden as 404 | HTTP 404 |
| PASS | anonymous browser hidden as 404 | status=404 |
| PASS | authenticated admin entry 200 | HTTP 200 |
| PASS | authenticated console content rendered | {'url': '<entry>/admin/engine/', 'title': 'NexusFlow · 文件向量化工作流', 'screenshot': '19-admin-boundary/02-authenticated-admin-console.png', 'body_text': 'N\n\nNexusFlow\n\nCONSOLE\n\n概览\n文件管理\n任务中心\n检索测试\n智能问答\n工作流编排\n沙箱 Playground\n数据连接器\n审批中心\n审计日志\n内容门禁\nSubAgent 管理\n反馈审阅\n用户管理\nAPI Key\nWebhook\n分布式文件向量化工作流 · V4.0\nGo · Python · OpenSandbox\n\nCODE_LEARNING · ADMIN\n\n知识库\n系统教程库\n管理员\n管理\n已鉴权\n登出\ |
| PASS | public not-found page rendered | {'url': '<entry>/eris21-2a7fd4ab3b-missing-page', 'title': '逃跑计划 · 外包工程师的跃迁工作台', 'screenshot': '19-admin-boundary/03-public-not-found.png', 'body_text': '↗\n逃跑计划\n外包工程师的跃迁工作台\nGitHub\n检索\n讲席\n修文\n学堂\n演武\n沙箱\n镜试\n对岗\n跃迁\n先锋\n国子监\n战绩\n卷宗\n校勘\n引擎\n设置\n连续 1 天 · 本周 1/7\n数据按账号隔离保存\n学员\n退出登录\n流程\n✓\n投卷\n✓\n立传\n召对\n科考\n医案\n\n—\n404 / 未注册路由\n\n这里没有你要的页面\n\n这个地址不存在，可能是链接过期或拼写有误\n\n◇\n\n也可以从下面的入口回到熟悉的地方\n\n回首页\n傅', 'console_errors': []} |

## 截图

[![anonymous-admin-404](19-admin-boundary/01-anonymous-admin-404.png)](19-admin-boundary/01-anonymous-admin-404.png)

截图：`19-admin-boundary/01-anonymous-admin-404.png` — anonymous-admin-404
[![authenticated-admin-console](19-admin-boundary/02-authenticated-admin-console.png)](19-admin-boundary/02-authenticated-admin-console.png)

截图：`19-admin-boundary/02-authenticated-admin-console.png` — authenticated-admin-console
[![public-not-found](19-admin-boundary/03-public-not-found.png)](19-admin-boundary/03-public-not-found.png)

截图：`19-admin-boundary/03-public-not-found.png` — public-not-found
[![admin-boundary-evidence](19-admin-boundary/04-admin-boundary-evidence.png)](19-admin-boundary/04-admin-boundary-evidence.png)

截图：`19-admin-boundary/04-admin-boundary-evidence.png` — admin-boundary-evidence

[![01 failure](19-admin-boundary/01-failure.png)](19-admin-boundary/01-failure.png)

截图：`19-admin-boundary/01-failure.png` — 01 failure

[![02 failure](19-admin-boundary/02-failure.png)](19-admin-boundary/02-failure.png)

截图：`19-admin-boundary/02-failure.png` — 02 failure
## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 只读场景。
