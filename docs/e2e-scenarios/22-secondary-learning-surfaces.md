# 22 · 评估、证据、修文、跃迁、先锋与国子监辅助入口

- 场景 ID：`ERIS21-22`
- 类别：学习闭环
- 目标功能：验证学习者在主流程之外仍可实际读取评估、证据、跃迁档案、技术雷达和简历润色数据。

## 前置条件

- 场景 5 已生成可复用画像与简历
- NexusFlow 与模型能力可用

## 测试数据

- 可复用 eris21- 合成简历
- 只读评估/雷达数据
- 一次性润色建议集

## 执行步骤

1. 读取模型评估与 token 使用汇总。
2. 读取能力证据与跃迁档案。
3. 读取先锋技术、任务、周报与学习清单。
4. 从场景 5 简历生成修文建议。
5. 打开评估、证据、修文、跃迁、先锋与国子监页面。

## 预期结果

- 所有辅助 API 返回 200 且结构可解析。
- 修文建议来自真实简历并返回一次性 polish_id。
- 六个辅助页面均可在真实会话中打开。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | eval summary 200 | {"window_days":7,"total":422,"success_rate":0.7607,"p50_ms":11,"p95_ms":3556,"by_kind":{"llm":38,"ingest":28,"workflow":27,"chat":5,"asr":8,"tts":9,"search":301,"sandbox":6},"by_model":{"deepseek-chat":{"total":38,"success_rate":1.0,"p95_ms":4663},"nexusflow":{"total":368,"success_rate":0.7337,"p95_ms":1045},"large-v3-turbo":{"total":7,"success_rate":0.5714,"p95_ms":120001},"kokoro":{"total":9,"su |
| PASS | eval token usage 200 | {"window_days":7,"total_calls":422,"success_calls":321,"prompt_tokens":22527,"completion_tokens":14109,"total_tokens":36636,"avg_tokens_per_call":86.82,"ttft_samples":0,"ttft_p50_ms":0,"ttft_p95_ms":0,"ttft_p99_ms":0,"by_model":{"deepseek-chat":{"calls":38,"prompt_tokens":22167,"completion_tokens":14082,"total_tokens":36249,"ttft_samples":0,"ttft_p50_ms":0,"ttft_p95_ms":0},"nexusflow":{"calls":368 |
| PASS | evidence summary 200 | {"data_scale":{"questions":1643,"attempts":2,"interview_runs":0,"exam_runs":4,"documents":1,"profiles":1,"reports":2,"ai_calls":0},"tables":39,"rag":{"built":false,"embedder":"nexusflow","dim":0,"engine":"nexusflow","chunk_count":0,"question_chunks":0,"tutorial_chunks":0,"built_at":"","stale":false,"embedder_kind":"nexusflow","notice":"RAG 索引由 NexusFlow 统一管理","vector_mode":"nexusflow","vector_engi |
| PASS | leap archive 200 | {"role_gap":{"role_fit":{"target_role":"高级平台工程师","role_source":"interview","role_source_label":"本次面试设定","model":null,"items":[],"missing_must":[],"first_fix":[],"conclusion":null,"notice":"暂无该岗位的能力模型"},"notice":"暂无该岗位的能力模型"},"engineering":{"projects":[{"name":"订单服务","role":"后端工程师","period":"2021-2026","bullets":["峰值每秒 1200 请求","失败率从 1.8% 降至 0.2%","建立可回滚发布流程"],"evidence_count":1,"status":"active"}, |
| PASS | radar technologies 200 | {"items":[{"tech_slug":"hackernews:50770044","name":"Show HN: Rust Commander","direction":"AI 工程","sub_direction":"通用 AI","source_key":"<redacted>","url":"https://github.com/hbbio/rc","summary":"Show HN: Rust Commander","summary_zh":"","verdict":"skip","verdict_label":"跳过","relevance":2,"adoption":1,"maturity":1,"effort":3,"reasons":["岗位相关度 2/5（方向「AI 工程」属站内学习方向）","行业采用度 1/5（star 约 1、7 日增速约 0、跨源 1  |
| PASS | radar jobs 200 | {"items":[],"total":0} |
| PASS | radar latest run 200 | {"run_id":21,"trigger":"schedule","started_at":"2026-12-05T04:00:56.593017+00:00","finished_at":"2026-12-05T04:01:14.203558+00:00","degraded":true,"techs_seen":35,"sources":[{"source_key":"<redacted>","status":"ok","items":10,"latency_ms":804,"message":""},{"source_key":"<redacted>","status":"ok","items":5,"latency_ms":2645,"message":""},{"source_key":"<redacted>","status":"ok","items":10,"latency_ms":1505 |
| PASS | radar weekly 200 | {"new_techs":120,"prev_new_techs":0,"rounds":9,"directions":[{"direction":"AI 工程","count":104},{"direction":"研发工程实践","count":9},{"direction":"算法与数据结构","count":3},{"direction":"中间件与运维","count":1},{"direction":"前端","count":1}]} |
| PASS | radar watchlist 200 | {"slugs":[]} |
| PASS | reusable resume listed | [{"resume_id":"ecea861f1eb64467a7672fb0f77e6b96","file_name":"eris21-e5dea57e66-resume.txt","source_type":"txt","chars":253,"sections":1,"created_at":"2026-12-05T05:36:41.895452+00:00","has_profile":true,"interview_avg":null,"exam_total":null,"judged_count":0}] |
| PASS | polish suggestions 200 | {"polish_id":"pg-792ea379815646b7","resume_id":"ecea861f1eb64467a7672fb0f77e6b96","target_role":"高级软件工程师","resume_text":"张启航\n高级软件工程师\n技能：Python、Go、PostgreSQL、Redis、Docker、FastAPI、React\n工作经历\n2021-2026 星河科技 后端工程师\n- 设计 PostgreSQL 与 Redis 驱动的订单服务，峰值每秒 1200 请求。\n- 将异步任务处理改为幂等消费，失败率从 1.8% 降至 0.2%。\n- 使用 Docker 和 GitHub Actions 建立可回滚发布流程。\n项目：可观测知识库，使用 FastAPI、Qdrant、OpenTelemetry 构建带引用检索。\n测试标记：eris21-e5dea57e66\n","file_name":"eris21-e5dea57e66-resume.txt","suggestions":[{"id":"ps-1","section":"s |
| PASS | leap diagnose 200 | {"text":"## 最大短板\n档案里没有目标岗位“高级平台工程师”的能力模型，因此无法逐项对照岗位要求；这是最关键的缺口。现有经历偏业务后端与单点工具：订单服务有峰值 1200 QPS、失败率 1.8%→0.2%、可回滚发布，可观测知识库用了 FastAPI/Qdrant/OpenTelemetry，但缺少平台工程核心证据——多租户、资源调度、SLA/SLO 体系、容量与成本治理、平台化抽象与自助服务。表达侧完全空白：0 次面试作答，无法验证“问题—方案—指标—踩坑”的叙述能力。RAG 索引未构建（chunk 为 0），知识库项目难以在追问中展开。\n\n## 7 天补强顺序\n1. 第 1 天：明确高级平台工程师的岗位能力模型，列出必须项与缺口。\n2. 第 2–3 天：把订单服务重写成平台视角案例，补 SLO、容量评估、故障演练与回滚决策依据。\n3. 第 4 天：为可观测知识库 |

## 截图

[![model-evaluation](22-secondary-learning-surfaces/01-model-evaluation.png)](22-secondary-learning-surfaces/01-model-evaluation.png)

截图：`22-secondary-learning-surfaces/01-model-evaluation.png` — model-evaluation
[![evidence-dashboard](22-secondary-learning-surfaces/02-evidence-dashboard.png)](22-secondary-learning-surfaces/02-evidence-dashboard.png)

截图：`22-secondary-learning-surfaces/02-evidence-dashboard.png` — evidence-dashboard
[![resume-polish](22-secondary-learning-surfaces/03-resume-polish.png)](22-secondary-learning-surfaces/03-resume-polish.png)

截图：`22-secondary-learning-surfaces/03-resume-polish.png` — resume-polish
[![leap-archive](22-secondary-learning-surfaces/04-leap-archive.png)](22-secondary-learning-surfaces/04-leap-archive.png)

截图：`22-secondary-learning-surfaces/04-leap-archive.png` — leap-archive
[![technology-radar](22-secondary-learning-surfaces/05-technology-radar.png)](22-secondary-learning-surfaces/05-technology-radar.png)

截图：`22-secondary-learning-surfaces/05-technology-radar.png` — technology-radar
[![radar-jobs](22-secondary-learning-surfaces/06-radar-jobs.png)](22-secondary-learning-surfaces/06-radar-jobs.png)

截图：`22-secondary-learning-surfaces/06-radar-jobs.png` — radar-jobs
[![secondary-surfaces-evidence](22-secondary-learning-surfaces/07-secondary-surfaces-evidence.png)](22-secondary-learning-surfaces/07-secondary-surfaces-evidence.png)

截图：`22-secondary-learning-surfaces/07-secondary-surfaces-evidence.png` — secondary-surfaces-evidence

## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 仅生成一次性内存建议集；简历由场景 5 的最终清理删除。
