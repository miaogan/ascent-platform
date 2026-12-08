# 08 · 课程、练习、搜索、教练引用与代码沙箱

- 场景 ID：`ERIS21-08`
- 类别：学习闭环
- 目标功能：验证学习内容、题库检索、教练 Agent 证据引用和隔离代码执行形成可核验闭环。

## 前置条件

- RAG 与沙箱服务可用
- 管理员有 * 权限

## 测试数据

- 一次 Python 表达式执行
- 教练问题包含标记 eris21-c4d3cf244e

## 执行步骤

1. 读取课程列表和学习进度。
2. 生成练习并检索题库。
3. 运行教练 Agent 并检查引用轨迹。
4. 在沙箱执行 Python 并检查 stdout。
5. 打开学习、教练和沙箱页面截图。

## 预期结果

- 课程、练习和题库返回真实记录。
- 教练运行包含工具步骤及可用引用，失败时明确说明。
- 沙箱输出 42 且没有宿主本地回退。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | courses 200 | [{"id":"fe-js-mdn","title":"MDN · JavaScript 指南","direction":"前端","level":"入门","url":"https://developer.mozilla.org/zh-CN/docs/Web/JavaScript","why":"语言基础是前端所有题的地基，官方中文文档最稳"},{"id":"fe-react","title":"React 官方文档 · 学习 React","direction":"前端","level":"入门","url":"https://zh-hans.react.dev/learn","why": |
| PASS | learn progress 200 | {"last_chapter_id":null,"chapters":{}} |
| PASS | practice paper 200 | {"session_id":"ps_d9c0d793","questions":[{"id":"aieng-044","kind":"single","language":"","direction":"AI 工程","difficulty":"basic","essentiality":"must_know","prompt":"什么是 AI Agent？它与单次 LLM 调用的核心区别？","options":[{"key":"A","text":"两者完全相同"},{"key":"B","text":"Agent 只能做文本分类"},{"key":"C","text":"Agent 能自 |
| PASS | question search 200 | {"items":[],"total":0,"mode":"like","notice":""} |
| PASS | coach evidence indexed | {'content_hash': '516023df10f4c6c4777f654dc042ad82ee6bcfd82f9f70348732de91839567e7', 'created_at': '2026-12-05T04:59:54Z', 'error_msg': '', 'file_name': 'eris21-c4d3cf244e.md', 'file_size': 222, 'file_type': 'md', 'kb_id': 'kb_sys_tutorials', 'metadata': {'chapter_id': 'eris21-learning', 'content_hash': '516023df10f4c6c4777f654dc042ad82ee6bcfd82f9f70348732de91839567e7', 'file_name': 'eris21-c4d3cf |
| PASS | question evidence indexed | {'content_hash': '0cfdfe63a9c66da8a305f915e005b25d47954492aaa2ad3565362bd15cc97911', 'created_at': '2026-12-05T05:00:00Z', 'error_msg': '', 'file_name': 'eris21-c4d3cf244e-question.md', 'file_size': 240, 'file_type': 'md', 'kb_id': 'kb_sys_questions', 'metadata': {'content_hash': '0cfdfe63a9c66da8a305f915e005b25d47954492aaa2ad3565362bd15cc97911', 'direction': '后端', 'file_name': 'eris21-c4d3cf244e- |
| PASS | coach agent 200 | {"id":"cr-bc6e3e6a5b5040fd","question":"如何验证 Redis 故障时身份校验和限流不会 fail-open？","goal":"规划如何验证 Redis 故障时身份校验与限流不会 fail-open","status":"completed","steps":[{"kind":"plan","goal":"规划如何验证 Redis 故障时身份校验与限流不会 fail-open","steps":[{"tool":"read_shortfalls","reason":"先了解用户当前在 Redis、鉴权、限流方面的薄弱点，确定验证重点","args":{}},{"tool":"search_tutorials","reason":"检索 Redis 故障降级与 fail-open/fail-closed 相关教程，获取验证方法","args":{"qu |
| PASS | coach returned execution trace | {'id': 'cr-bc6e3e6a5b5040fd', 'question': '如何验证 Redis 故障时身份校验和限流不会 fail-open？', 'goal': '规划如何验证 Redis 故障时身份校验与限流不会 fail-open', 'status': 'completed', 'steps': [{'kind': 'plan', 'goal': '规划如何验证 Redis 故障时身份校验与限流不会 fail-open', 'steps': [{'tool': 'read_shortfalls', 'reason': '先了解用户当前在 Redis、鉴权、限流方面的薄弱点，确定验证重点', 'args': {}}, {'tool': 'search_tutorials', 'reason': '检索 Redis 故障降级与 fail-open/fail-closed 相 |
| PASS | coach returned evidence citations | {'id': 'cr-bc6e3e6a5b5040fd', 'question': '如何验证 Redis 故障时身份校验和限流不会 fail-open？', 'goal': '规划如何验证 Redis 故障时身份校验与限流不会 fail-open', 'status': 'completed', 'steps': [{'kind': 'plan', 'goal': '规划如何验证 Redis 故障时身份校验与限流不会 fail-open', 'steps': [{'tool': 'read_shortfalls', 'reason': '先了解用户当前在 Redis、鉴权、限流方面的薄弱点，确定验证重点', 'args': {}}, {'tool': 'search_tutorials', 'reason': '检索 Redis 故障降级与 fail-open/fail-closed 相 |
| PASS | sandbox execute 200 | {"success":true,"stdout":"42\n","stderr":"","output_json":"42\n","sandbox_id":"sbx-1203509080","error":"","notice":null} |
| PASS | sandbox stdout is 42 | {"success":true,"stdout":"42\n","stderr":"","output_json":"42\n","sandbox_id":"sbx-1203509080","error":"","notice":null} |

## 截图

[![learning-catalog](08-learning-and-sandbox/01-learning-catalog.png)](08-learning-and-sandbox/01-learning-catalog.png)

截图：`08-learning-and-sandbox/01-learning-catalog.png` — learning-catalog
[![coach-agent](08-learning-and-sandbox/02-coach-agent.png)](08-learning-and-sandbox/02-coach-agent.png)

截图：`08-learning-and-sandbox/02-coach-agent.png` — coach-agent
[![sandbox-playground](08-learning-and-sandbox/03-sandbox-playground.png)](08-learning-and-sandbox/03-sandbox-playground.png)

截图：`08-learning-and-sandbox/03-sandbox-playground.png` — sandbox-playground
[![learning-api-evidence](08-learning-and-sandbox/04-learning-api-evidence.png)](08-learning-and-sandbox/04-learning-api-evidence.png)

截图：`08-learning-and-sandbox/04-learning-api-evidence.png` — learning-api-evidence

## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 课程和练习只读；沙箱临时目录由服务自动清理。
- 教练证据任务清理 HTTP 200。
- 题库证据任务清理 HTTP 200。
