# 05 · 上传、解析、任务进度、画像与能力证据

- 场景 ID：`ERIS21-05`
- 类别：简历闭环
- 目标功能：从学习者入口上传真实文本简历，等待 NexusFlow 入库，再生成画像并读取能力证据。

## 前置条件

- 身份、RAG、处理 worker 和模型能力可用

## 测试数据

- 唯一简历文件 eris21-resume-*.txt
- 正文只含合成测试经历

## 执行步骤

1. 上传合成简历到 /api/resumes。
2. 轮询 index-status 直到成功或失败。
3. 触发异步画像并轮询任务。
4. 读取最新画像和简历版本详情。
5. 从画像页截图并删除简历。

## 预期结果

- 上传和解析返回 200。
- NexusFlow 入库状态最终为 succeeded。
- 画像任务完成，且画像包含技能或项目证据。
- 删除后本地简历版本不再存在。

## 实际结果

**结论：PASS**

- 简历 ecea861f…，任务 cf6612f7…，画像 9d1e4e3e…

| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | resume upload 200 | {"resume_id":"ecea861f1eb64467a7672fb0f77e6b96","file_name":"eris21-e5dea57e66-resume.txt","chars":253,"sections":1,"source_type":"txt","image_count":1} |
| PASS | resume id returned |  |
| PASS | resume indexed | {'synced': True, 'task_id': 'cf6612f7-b6b8-4a84-b545-960e19e69636', 'kb_id': 'f75168d3-2c52-42a2-8520-85890b637665', 'status': 'succeeded', 'error': '', 'status_source': 'poll', 'updated_at': '2026-12-05T05:36:41Z'} |
| PASS | index task id returned |  |
| PASS | profile job accepted | {"job_id":"4b93c89845b349d5809ce80370c354e8","status":"running"} |
| PASS | profile job completed | {'job_id': '4b93c89845b349d5809ce80370c354e8', 'document_id': 'ecea861f1eb64467a7672fb0f77e6b96', 'file_name': 'eris21-e5dea57e66-resume.txt', 'chars': 253, 'sections': 1, 'status': 'completed', 'error': '', 'result': {'skills': [{'name': 'Python', 'source_quote': '技能：Python、Go、PostgreSQL、Redis、Docker、FastAPI、React', 'source_quotes': [{'quote': '技能：Python、Go、PostgreSQL、Redis、Docker、FastAPI、React', |
| PASS | latest profile 200 | {"skills":[{"name":"Python","source_quote":"技能：Python、Go、PostgreSQL、Redis、Docker、FastAPI、React","source_quotes":[{"quote":"技能：Python、Go、PostgreSQL、Redis、Docker、FastAPI、React","resume_id":"ecea861f1eb64467a7672fb0f77e6b96","file_name":"eris21-e5dea57e66-resume.txt","captured_at":"2026-12-05T05:36:41. |
| PASS | profile id returned |  |
| PASS | evidence summary 200 | {"data_scale":{"questions":1643,"attempts":2,"interview_runs":0,"exam_runs":4,"documents":1,"profiles":1,"reports":2,"ai_calls":0},"tables":39,"rag":{"built":false,"embedder":"nexusflow","dim":0,"engine":"nexusflow","chunk_count":0,"question_chunks":0,"tutorial_chunks":0,"built_at":"","stale":false, |
| PASS | resume version readable | {"resume_id":"ecea861f1eb64467a7672fb0f77e6b96","file_name":"eris21-e5dea57e66-resume.txt","source_type":"txt","chars":253,"sections":1,"created_at":"2026-12-05T05:36:41.895452+00:00","has_profile":true,"interview_avg":null,"exam_total":null,"judged_count":0,"profile":{"skills":[{"name":"Python","so |

## 截图

[![profile-with-evidence](05-resume-profile-closure/01-profile-with-evidence.png)](05-resume-profile-closure/01-profile-with-evidence.png)

截图：`05-resume-profile-closure/01-profile-with-evidence.png` — profile-with-evidence
[![resume-profile-evidence](05-resume-profile-closure/02-resume-profile-evidence.png)](05-resume-profile-closure/02-resume-profile-evidence.png)

截图：`05-resume-profile-closure/02-resume-profile-evidence.png` — resume-profile-evidence

## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 删除上传的 eris21- 简历及其 NexusFlow 索引任务。
