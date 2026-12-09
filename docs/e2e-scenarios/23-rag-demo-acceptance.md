# 23 · 一键演示环境中的 Web 混合检索与重排

- 场景 ID：`ERIS46-23`
- 类别：RAG 与一键演示
- 目标功能：从学习者 Web 登录进入内嵌 NexusFlow 控制台，在显式加载的演示知识库上完成真实向量 + BM25 混合检索和 Cross-Encoder 重排，并验证当前版本来源可见。

## 前置条件

- 仓库根目录执行 `python scripts/quickstart.py --mode demo`，Web、Gateway、本地 embedding/rerank 与演示数据均已就绪。
- `nexus-flow/deploy/.env` 中存在本地演示管理员密码；`SEED_ADMIN_PASSWORD` 不写入证据。
- Python 环境已安装 Playwright，且 Chromium 可启动。

## 测试数据

- 知识库：`示例知识库`
- 查询：`当前版本的重排默认超时是多少？`
- 预期当前版本来源：`07-release-retrieval-v2.md`
- 对照旧版本来源：`06-release-retrieval-v1.md`
- 重排模型：`BAAI/bge-reranker-v2-m3`

## 执行步骤

1. 打开 `http://127.0.0.1:8080/login`，使用本地管理员账号登录。
2. 不进行第二次登录，直接打开 `/admin/engine/search`。
3. 在知识库下拉框中显式选择 `示例知识库`。
4. 输入查询，启用向量与 BM25，最终 TopN 为 5，并填写重排模型。
5. 捕获真实 `POST /admin/engine/api/v1/search` 响应，校验状态、重排标志与来源。
6. 等待页面显示预期来源后保存整页截图。

## 预期结果

- 登录请求成功，内嵌控制台可直接访问。
- 检索接口返回 200，`rerank_applied=true`。
- 结果同时包含 v1/v2 冲突文档，并以 v2 正文给出当前默认超时 8 秒。
- `07-release-retrieval-v2.md` 同时出现在结构化响应和页面可见来源中。
- 截图来自 headless Chromium 的真实页面，不是设计稿或手工拼接图。

## 实际结果

**结论：PASS**

| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | Web 登录与内嵌控制台 | 学习者入口登录成功，直达 `/admin/engine/search` |
| PASS | 演示知识库选择 | 页面知识库选择为 `示例知识库` |
| PASS | 真实混合检索 | HTTP 200，`recall_count=17`，返回 5 个最终片段 |
| PASS | 可选重排 | `rerank_applied=true`，模型为 `BAAI/bge-reranker-v2-m3` |
| PASS | 版本冲突来源 | 同时返回 v1 与 v2，页面正文显示当前 v2 默认超时 8 秒 |
| PASS | 来源可见 | 结构化响应与页面均包含 `07-release-retrieval-v2.md` |
| PASS | 浏览器证据 | 1440×1000 headless Chromium 整页截图，控制台无脚本异常 |

浏览器网络记录中登录页启动时有一次 `/api/me` 401。这是认证前会话探测的预期结果；随后登录与检索均为 200，未影响本场景断言。

## 截图

[![web-hybrid-search](23-rag-demo-acceptance/01-web-hybrid-search.png)](23-rag-demo-acceptance/01-web-hybrid-search.png)

截图：`23-rag-demo-acceptance/01-web-hybrid-search.png` — 示例知识库的向量 + BM25 + rerank 检索结果

## 复跑与自动化

```powershell
python scripts/quickstart.py --mode demo
python nexus-flow/scripts/rag_web_e2e.py --base-url http://127.0.0.1:8080
python scripts/check-e2e-scenarios.py
```

也可以在 `nexus-flow` 目录执行 `make demo-web-e2e`。结构化结果写入被 Git 忽略的 `nexus-flow/eval/rag_web_e2e.json`，截图写入本场景目录。

## 清理结果

- Playwright 浏览器上下文已关闭。
- 浏览器会话 Cookie 不持久化；检索为只读操作，不删除或修改演示文档。
- 本地演示栈与数据卷保留，供面试演示继续使用。