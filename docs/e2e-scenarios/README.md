# Ascent 全链路 E2E 验收

本目录前 22 个场景由 `tests/e2e/eris21_full_e2e.py` 对融合栈和 HA 栈实际运行生成；
第 23 个场景由 `nexus-flow/scripts/rag_web_e2e.py` 对 ERIS-46 一键演示栈实际运行生成。
截图由 Playwright 捕获真实页面或本轮真实 HTTP 请求/响应证据页；没有使用设计稿、
历史截图、mock 页面或手工拼接结果。

## 运行基线

- 分支：`test/eris-21-full-e2e`
- Evidence harness commit：`ebf71591728b649f8bb52957e08968bf67604dc8`
- Evidence harness subject：test(e2e): capture persona evolution states
- 索引生成时间（UTC）：`2026-12-05T07:03:34.131519+00:00`
- 单机入口：`http://127.0.0.1:8080`
- HA 入口：`http://127.0.0.1:18080`
- 数字人公开入口：`http://127.0.0.1:4173/demo`
- 场景总数：23
- PASS：**23**
- FAIL：**0**
- BLOCKED：**0**
- 真实截图：69 张

执行时先完成单机场景，再停止单机模型容器并单独启动双副本 HA，避免同一 8 GiB GPU
上两套 embedding/rerank 与 ASR 模型互相争抢。每一场景可独立复跑，最终状态以各场景
文档中的断言和截图为证据。

## 三个产品入口

| 入口 | 路由 | 身份/权限 | 主要 API |
| --- | --- | --- | --- |
| Ascent 学习者入口 | `/`、`/profile`、`/interview`、`/mirror`、`/exam`、`/report`、`/history`、`/eval`、`/evidence`、`/polish`、`/versions`、`/archive`、`/jd`、`/leap`、`/practice`、`/sandbox`、`/pioneer`、`/guozijian`、`/search`、`/coach`、`/learn`、`/learn/:chapterId`、`/settings`、`/admin/console` | HttpOnly RS256 JWT Cookie；管理员由 `permissions=["*"]` 判定；内嵌控制台再经 Nginx 门禁 | `/api/auth/*`、`/api/me`、`/api/resumes*`、`/api/profiles*`、`/api/evidence*`、`/api/interviews*`、`/api/exams*`、`/api/practice*`、`/api/mirror*`、`/api/reports*`、`/api/history*`、`/api/courses*`、`/api/learn*`、`/api/search*`、`/api/coach*`、`/api/sandbox*`、`/api/eval*`、`/api/leap-archive*`、`/api/radar*`、`/api/taifu*` |
| NexusFlow 内嵌控制台 | `/admin/engine/`、`/admin/engine/files`、`/admin/engine/tasks`、`/admin/engine/search`、`/admin/engine/chat`、`/admin/engine/workflow`、`/admin/engine/approvals`、`/admin/engine/audit`、`/admin/engine/guardrail`、`/admin/engine/sandbox`、`/admin/engine/subagents`、`/admin/engine/users`、`/admin/engine/api-keys`、`/admin/engine/webhooks`、`/admin/engine/connectors`、`/admin/engine/feedback` | Nginx `auth_request` 管理门禁；非管理员/未登录统一 404 | `/admin/engine/api/v1/auth/*`、`/me`、`/system/capabilities`、`/knowledge-bases*`、`/files*`、`/tasks*`、`/search`、`/chat*`、`/memories*`、`/agents*`、`/workflows*`、`/webhooks*`、`/api-keys*`、`/users*`、`/guardrail*`、`/connectors*`、`/feedback*`、`/audit*`、`/audio*`、`/assets*`、`/sandbox*`；`/admin/engine/wf/v1/workflows/*` |
| 数字人公开案例 | `/demo` | 公开绿色素材；不调用浏览器语音合成 | 同源 `/tts/capabilities`、`/tts/audio/speech` |

### 学习者路由覆盖归属

- `ERIS21-02/03/04`：`/settings` 与登录、刷新、登出、改密、停用/恢复。
- `ERIS21-05`：`/`、`/profile`；`ERIS21-06`：`/interview`、`/report`、`/history`。
- `ERIS21-07`：`/mirror`、`/exam`、`/practice`、`/versions`、`/archive`。
- `ERIS21-06/07/22`：`/report` 的目标岗位、报告与辅助看板。
- `ERIS21-08`：`/learn`、`/learn/:chapterId`、`/search`、`/coach`、`/sandbox`。
- `ERIS21-22`：`/eval`、`/evidence`、`/polish`、`/leap`、`/pioneer`、`/guozijian`。
- `ERIS21-19`：`/admin/console` 与 `/admin/engine/` 权限边界；其余控制台路由归 `ERIS21-07/09/10/11/12/13`。

### 权限与失败边界

- 统一身份使用 RS256/JWKS；改密、停用、登出后的旧访问/刷新令牌必须立即失效。
- Redis 不可用时，依赖吊销/限流的受保护请求必须 fail-closed，不静默放行。
- Qdrant、LlamaIndex、embedding、rerank 或模型失败时返回
  `503 CAPABILITY_UNAVAILABLE`，不回退 legacy BM25、共现图、RRF-only 或本地索引。
- `/admin/engine/` 的未授权访问伪装为 404；管理员会话可无二次登录进入。
- 语音 provider 缺失或故障时返回结构化 `CAPABILITY_UNAVAILABLE`，不使用静音、
  fake ASR、EdgeTTS 或浏览器 `speechSynthesis`。

## 功能矩阵

| 场景 | 说明 | 类别 | 结论 | 截图 |
| --- | --- | --- | --- | --- |
| ERIS21-01 | [统一入口、健康检查与关键依赖状态](01-platform-health.md) | 平台基础 | **PASS** | 1 |
| ERIS21-02 | [学习者登录、内嵌控制台与数字人公开入口](02-entry-and-login.md) | 身份与入口 | **PASS** | 6 |
| ERIS21-03 | [登录、刷新、登出与无效令牌](03-identity-lifecycle.md) | 身份与权限 | **PASS** | 1 |
| ERIS21-04 | [改密、停用、恢复与旧令牌失效](04-account-state.md) | 身份与权限 | **PASS** | 1 |
| ERIS21-05 | [上传、解析、任务进度、画像与能力证据](05-resume-profile-closure.md) | 简历闭环 | **PASS** | 2 |
| ERIS21-06 | [JD 对位、面试、报告和历史记录](06-career-jd-interview-report.md) | 求职闭环 | **PASS** | 3 |
| ERIS21-07 | [笔试、镜试、练习、报告版本和历史归档](07-exam-mirror-history.md) | 求职闭环 | **PASS** | 4 |
| ERIS21-08 | [课程、练习、搜索、教练引用与代码沙箱](08-learning-and-sandbox.md) | 学习闭环 | **PASS** | 4 |
| ERIS21-09 | [知识库、文件入库、混合检索与严格失败关闭](09-rag-knowledge-base.md) | RAG | **PASS** | 1 |
| ERIS21-10 | [问答引用与长期记忆新增、召回、删除](10-rag-chat-memory.md) | RAG | **PASS** | 1 |
| ERIS21-11 | [SubAgent 持久化、DAG、循环、审批与取消](11-subagent-workflow.md) | Agent 与工作流 | **PASS** | 2 |
| ERIS21-12 | [事件订阅、真实投递与重复事件幂等](12-webhook-idempotency.md) | Agent 与工作流 | **PASS** | 2 |
| ERIS21-13 | [API Key、用户、内容门禁、连接器与反馈详情](13-platform-admin.md) | 平台管理 | **PASS** | 6 |
| ERIS21-14 | [Kokoro 文本合成与非静音 WAV](14-speech-tts.md) | 语音 | **PASS** | 3 |
| ERIS21-15 | [原生 tts -> asr DAG 与 asset_id 资源传递](15-speech-tts-asr-dag.md) | 语音 | **PASS** | 2 |
| ERIS21-16 | [Provider 不可用与非法输入的结构化错误](16-speech-unavailable.md) | 语音 | **PASS** | 2 |
| ERIS21-17 | [公开 /demo 的文本→TTS→口型/表情→页面输出](17-digital-human-public-case.md) | 数字人与公开案例 | **PASS** | 1 |
| ERIS21-18 | [人格飞升、审阅、发布、回滚与版本](18-persona-evolution-versioning.md) | 数字人与公开案例 | **PASS** | 11 |
| ERIS21-19 | [内嵌管理入口、未授权 404 与公开树边界](19-admin-boundary.md) | 管理入口与缺口 | **PASS** | 6 |
| ERIS21-20 | [HA 跨副本身份、共享限流与业务请求](20-ha-cross-replica.md) | 平台基础与身份 | **PASS** | 1 |
| ERIS21-21 | [HA 滚动替换、Redis 故障与 Webhook 幂等](21-ha-fault-recovery.md) | 平台基础与工作流 | **PASS** | 1 |
| ERIS21-22 | [评估、证据、修文、跃迁、先锋与国子监辅助入口](22-secondary-learning-surfaces.md) | 学习闭环 | **PASS** | 7 |
| ERIS46-23 | [一键演示环境中的 Web 混合检索与重排](23-rag-demo-acceptance.md) | RAG 与一键演示 | **PASS** | 1 |

## 覆盖映射

- **Agent 与工作流**：[ERIS21-11](11-subagent-workflow.md)、[ERIS21-12](12-webhook-idempotency.md)
- **RAG**：[ERIS21-09](09-rag-knowledge-base.md)、[ERIS21-10](10-rag-chat-memory.md)、[ERIS46-23](23-rag-demo-acceptance.md)
- **学习闭环**：[ERIS21-08](08-learning-and-sandbox.md)、[ERIS21-22](22-secondary-learning-surfaces.md)
- **平台基础**：[ERIS21-01](01-platform-health.md)
- **平台基础与工作流**：[ERIS21-21](21-ha-fault-recovery.md)
- **平台基础与身份**：[ERIS21-20](20-ha-cross-replica.md)
- **平台管理**：[ERIS21-13](13-platform-admin.md)
- **数字人与公开案例**：[ERIS21-17](17-digital-human-public-case.md)、[ERIS21-18](18-persona-evolution-versioning.md)
- **求职闭环**：[ERIS21-06](06-career-jd-interview-report.md)、[ERIS21-07](07-exam-mirror-history.md)
- **简历闭环**：[ERIS21-05](05-resume-profile-closure.md)
- **管理入口与缺口**：[ERIS21-19](19-admin-boundary.md)
- **语音**：[ERIS21-14](14-speech-tts.md)、[ERIS21-15](15-speech-tts-asr-dag.md)、[ERIS21-16](16-speech-unavailable.md)
- **身份与入口**：[ERIS21-02](02-entry-and-login.md)
- **身份与权限**：[ERIS21-03](03-identity-lifecycle.md)、[ERIS21-04](04-account-state.md)

## 复跑命令

单机阶段：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/setup-local.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action up
python tests/e2e/eris21_full_e2e.py --only 1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,22
```

真实 Web RAG 场景：

```powershell
python scripts/quickstart.py --mode demo
python nexus-flow/scripts/rag_web_e2e.py --base-url http://127.0.0.1:8080
```

HA 阶段：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./code-learning/scripts/ha/local_ha.ps1 -Action up -Replicas 2
python tests/e2e/eris21_full_e2e.py --only 20,21
python tests/e2e/reindex_evidence.py
python scripts/check-e2e-scenarios.py
```

数字人 `/demo` 需要额外启动 Kokoro 与 Vite preview：

```powershell
cd digital-human/backend
.\.venv-tts\Scripts\python.exe scripts\serve_kokoro.py --device cpu --offline --warm
cd ..\frontend
npm run preview -- --host 127.0.0.1 --port 4173
```

## 未覆盖与限制

- `无` 保留为 BLOCKED；场景文档包含实际错误、
  截图和下一步，不把 Web 客户端未启动写成通过。
- 截图不证明生产容量、公网 DNS/TLS、外部模型吞吐、云服务可用性或多可用区容灾。
- 本地 HA 验证跨副本正确性与故障恢复，不等同于生产 PostgreSQL/Redis/Qdrant/
  RabbitMQ 高可用承诺。
- 公开 `/demo` 已证明本轮文本→Kokoro WAV→音频驱动口型/表情→页面输出；它仍不是
  NexusFlow 实时对话接入，也不是实时流式 ASR。
- 服务令牌代跑时把审计/用量归属到真实学员仍是已知上线前边界。
- 本轮最终清理删除 2 个身份用户、1 个连接器、4 个已吊销 API Key、52 个工作流执行
  与 5 条工作流审批；知识库、SubAgent 和工作流定义复查均为 0。保留的审计事件只
  用于场景 13 的复核证据，不含凭据、Cookie 或真实个人信息。
