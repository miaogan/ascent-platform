# 06 · JD 对位、面试、报告和历史记录

- 场景 ID：`ERIS21-06`
- 类别：求职闭环
- 目标功能：用一次性画像跑 JD 证据补齐、真实面试回合、诊断报告、历史与 Markdown 导出。

## 前置条件

- 简历与画像场景已生成有效画像
- 模型链路可用

## 测试数据

- 唯一 JD 来源标记 eris21-platform-engineer
- 合成面试回答，不包含个人信息

## 执行步骤

1. 提交 JD 并核对证据和缺口。
2. 创建面试并提交一轮回答。
3. 提前结束面试生成会话快照。
4. 生成诊断报告并导出 Markdown。
5. 读取历史记录并截图。

## 预期结果

- JD 对位返回目标岗位、关键词和缺口。
- 面试返回答题评分或下一题。
- 报告引用面试 run，历史中可见且可导出 Markdown。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | JD match 200 | {"target_role":"高级平台工程师","role_fit":{"target_role":"高级平台工程师","role_source":"interview","role_source_label":"本次面试设定","model":null,"items":[],"missing_must":[],"first_fix":[],"conclusion":null,"notice":"暂无该岗位的能力模型"},"keywords":[{"name":"平台工程","matched_alias":"平台工程","source_quote":"岗位：高级平台工程师\n职责：使用 Py |
| PASS | JD keywords found | {'target_role': '高级平台工程师', 'role_fit': {'target_role': '高级平台工程师', 'role_source': 'interview', 'role_source_label': '本次面试设定', 'model': None, 'items': [], 'missing_must': [], 'first_fix': [], 'conclusion': None, 'notice': '暂无该岗位的能力模型'}, 'keywords': [{'name': '平台工程', 'matched_alias': '平台工程', 'source_quote': '岗位：高级平台工程师\n职责：使用 Python 和 Go 构建 API；维护 PostgreSQL、Redis 与 Doc…', 'user_level': 0, 'evidence_ |
| PASS | interview create 200 | {"run_id":"d588f72b57434ca4ae7285a9c3c4d229","settings":{"target_role":"高级平台工程师","years_experience":"5-10年","market":"国内","company_size":"大厂","direction":"后端","sub_direction":"","focus_gaps":["平台工程","RAG 架构","Agent 编排与可靠性"]},"question":{"id":"iq-1","kind":"technical","prompt":"你在国内大厂做平台工程：请设计一套面向多业务线的内部开发者平台（IDP）核心能力，说明服务目录、自助发布、权限与配额如何落地，并给出容量与采纳率指标。","hint":"按问题—方案—指标—踩坑作答，讲清边界与回滚。","parent_id": |
| PASS | interview answer evaluated | {"score":3.5,"comment":"只讲了存储选型与幂等、降级等通用后端要点，未触及服务目录、自助发布、权限配额与采纳率指标，属答非所问。改进点：按问题—方案—指标结构逐项回应题目要求的能力与量化目标。","next_question":{"id":"iq-2","kind":"technical","prompt":"设计一个面向企业知识库的 RAG 架构：从文档切分、向量化、Qdrant 检索到引用溯源，说明召回与重排策略，并给出离线评测指标与线上延迟预算。","hint":"按问题—方案—指标—踩坑作答，说明取舍代价。","parent_id":null},"run_status":"running","answered_count":1,"total":9,"interview_avg":3.5} |
| PASS | interview finish 200 | {"run_id":"d588f72b57434ca4ae7285a9c3c4d229","status":"completed","settings":{"target_role":"高级平台工程师","years_experience":"5-10年","market":"国内","company_size":"大厂","direction":"后端","sub_direction":"","focus_gaps":["平台工程","RAG 架构","Agent 编排与可靠性"]},"questions":[{"id":"iq-1","kind":"technical","prompt": |
| PASS | report generated | {"id":"rep-68fa20a312","run_ids":["d588f72b57434ca4ae7285a9c3c4d229"],"interview_avg":3.5,"exam_total":null,"shortfalls":[{"name":"技术基础","severity":"high","evidence":"Q1 · 3.5/10","diagnosis":"基础概念掌握零散，Q1仅3.5/10，说明对核心原理理解不牢，无法准确解释关键机制，缺乏系统知识框架。","actions":["列出Q1错题涉及的概念清单","逐个概念手写定义并对照资料","用自测题复述原理并录音检查"],"courses":[{"id":"fe-js-mdn","title":"MDN · JavaScript 指南","direction":"前端","level":"入门","url" |
| PASS | report markdown exported | # 能力诊断报告

- 报告编号：`rep-68fa20a312`
- 生成时间：2026-12-05T04:59:42.968774+00:00
- 面试均分：3.5/10
- 笔试总分：—/100
- 关联测评：d588f72b57434ca4ae7285a9c3c4d229

## 短板总览

/ # / 短板 / 严重度 / 证据 /
/---/---/---/---/
/ 1 / 技术基础 / 高 / Q1 · 3.5/10 /
/ 2 / 技术基础（重点题） / 高 / Q1 · 3.5/10 /

## 1. 技术基础（严重度：高）

- 证据：Q1 · 3.5/10（题目 iq |
| PASS | history 200 | {"items":[{"id":"d588f72b57434ca4ae7285a9c3c4d229","kind":"interview","score":3.5,"shortfall_count":2,"created_at":"2026-12-05T04:59:40.243536+00:00","interview_settings":{"target_role":"高级平台工程师","years_experience":"5-10年","market":"国内","company_size":"大厂","direction":"后端","sub_direction":"","focus_ |
| PASS | interview appears in history | ['d588f72b57434ca4ae7285a9c3c4d229'] |

## 截图

[![career-report](06-career-jd-interview-report/01-career-report.png)](06-career-jd-interview-report/01-career-report.png)

截图：`06-career-jd-interview-report/01-career-report.png` — career-report
[![jd-interview-report](06-career-jd-interview-report/02-jd-interview-report.png)](06-career-jd-interview-report/02-jd-interview-report.png)

截图：`06-career-jd-interview-report/02-jd-interview-report.png` — jd-interview-report

[![01 evidence](06-career-jd-interview-report/01-evidence.png)](06-career-jd-interview-report/01-evidence.png)

截图：`06-career-jd-interview-report/01-evidence.png` — 01 evidence
## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 删除本轮面试历史；简历与画像由简历场景清理。
- 面试历史清理 HTTP 204。
