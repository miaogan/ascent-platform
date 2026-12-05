# 07 · 笔试、镜试、练习、报告版本和历史归档

- 场景 ID：`ERIS21-07`
- 类别：求职闭环
- 目标功能：验证客观题、练习判分、反向镜试、版本页和历史归档均可从真实数据进入。

## 前置条件

- 已有可复用画像和最近报告

## 测试数据

- 合成镜试问题与练习数据
- 唯一标记：eris21-c4d3cf244e

## 执行步骤

1. 创建笔试并读取题目。
2. 生成练习题单并提交一题答案。
3. 执行镜试问答接口。
4. 读取历史、版本和归档页面。

## 预期结果

- 笔试创建成功并返回题目。
- 练习判分返回明确正确/错误与解析。
- 镜试接口返回复盘卡片，历史与版本页可达。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | exam created | {"run_id":"a963fa7de12a44bab724b33d80ee9124","questions":[{"id":"be-q7","kind":"single","direction":"后端","prompt":"FastAPI 中给 POST 接口声明 JSON 请求体，最推荐的做法是？","options":[{"key":"A","text":"在函数体内手动调用 request.json() 解析"},{"key":"B","text":"把每个字段写成普通函数参数"},{"key":"C","text":"用单个字符串参数接收整个 JSON"},{"key":"D", |
| PASS | practice paper 200 | {"session_id":"ps_0e34d99f","questions":[{"id":"iq380-094","kind":"single","language":"java","direction":"后端","difficulty":"intermediate","essentiality":"must_know","prompt":"诊断线程过多导致的上下文切换开销时，以下哪个工具或指标最直接用于观察上下文切换次数？","options":[{"key":"A","text":"vmstat 的 cs 列"},{"key":"B","text":"jstack 的线程转储"},{ |
| PASS | practice questions present |  |
| PASS | practice answer graded | {"question_id":"iq380-094","correct":true,"correct_answer":["A"],"explanation":"参考答案指出用 vmstat（cs 列）、pidstat 看上下文切换次数。top 看线程数只是辅助，不直接反映切换次数；jstack 和 jmap 分别用于线程转储和堆分析，不直接统计上下文切换。"} |
| PASS | resume versions 200 |  |
| PASS | history 200 |  |
| PASS | mirror ask 200 | {"id":"8886a120a25b4ee49b36f994d6100c7f","resume_id":"827067901a6249289509441309c8491b","file_name":"eris21-c4d3cf244e-resume.txt","question":"eris21-c4d3cf244e 请追问平台故障时的权衡。","answer":"围绕平台故障时的权衡，我会从三个层面回答。第一，故障时的可用性取舍：简历中订单服务由 PostgreSQL 与 Redis 驱动，峰值每秒 1200 请求，因此故障场景下需要明确 Redis 不可用时是否降级读、是否回源 PostgreSQL，以及降级窗口内的一致性边界；这部分具体降级策略简历未写明，属于〈待补充〉，应补充“Redis 故障时的降级路径与一致性取舍”。第二，异步任务的失败权衡：简历写明“将异步任务处理改为幂等消 |

## 截图

[![practice-with-evidence](07-exam-mirror-history/01-practice-with-evidence.png)](07-exam-mirror-history/01-practice-with-evidence.png)

截图：`07-exam-mirror-history/01-practice-with-evidence.png` — practice-with-evidence
[![resume-versions](07-exam-mirror-history/02-resume-versions.png)](07-exam-mirror-history/02-resume-versions.png)

截图：`07-exam-mirror-history/02-resume-versions.png` — resume-versions
[![archive-index](07-exam-mirror-history/03-archive-index.png)](07-exam-mirror-history/03-archive-index.png)

截图：`07-exam-mirror-history/03-archive-index.png` — archive-index
[![exam-practice-mirror](07-exam-mirror-history/04-exam-practice-mirror.png)](07-exam-mirror-history/04-exam-practice-mirror.png)

截图：`07-exam-mirror-history/04-exam-practice-mirror.png` — exam-practice-mirror

## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 镜试卡片和本轮历史由账号隔离；可识别的记录执行删除。
- 镜试卡片清理 HTTP 204。
