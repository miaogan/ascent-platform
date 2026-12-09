# RAG 一键演示与验收

本页是 NexusFlow Web-only RAG 演示的权威运行说明。入口始终从仓库根目录执行：

本页验证的是当前已落地的演示和检索评测。RAGAS 标准指标、evaluator、报告门禁
和提示词治理的现状与目标分别见
[RAGAS 完整闭环](./rag-evaluation-closed-loop.md)、
[全链路提示词治理](./prompt-governance.md) 和
[评测与提示词全链路关联](./rag-eval-prompt-traceability.md)。

```bash
python scripts/quickstart.py                 # 默认 demo；启动后导入数据并自检
python scripts/quickstart.py --mode smoke    # 只启动基础设施和服务
python scripts/quickstart.py --mode demo     # 导入演示数据并执行真实 RAG 自检
python scripts/quickstart.py --mode eval     # 再运行四组 120 条金标评测
```

## 演示边界

- Web 入口：`http://127.0.0.1:8080`
- NexusFlow 控制台：`http://127.0.0.1:8080/admin/engine/`
- Gateway：`http://127.0.0.1:18080`
- 演示知识库：`示例知识库`
- 固定本地演示账号：`demo-viewer` 与 `demo-editor`，密码均为
  `Demo@12345`。两者只用于本机演示，不得用于共享或生产环境。
- 管理员密码由 `nexus-flow/deploy/.env` 的 `SEED_ADMIN_PASSWORD` 生成，只从该
  gitignored 文件读取。
- 新签发的演示 API Key 明文写入
  `nexus-flow/deploy/secrets/demo-api-key.txt`，该目录已被 Git 忽略。

默认 demo 会启动 `local-models` profile，使用 `BAAI/bge-m3` 做真实语义向量、
使用 `bm25` 做关键词基线，并按请求可选调用
`BAAI/bge-reranker-v2-m3`。模型来自 Hugging Face，分别为 MIT 与
Apache-2.0 许可。权重缓存位于 Compose 的 `hf-cache` 命名卷；镜像与缓存齐备后
可离线启动。

本地模型默认以 `HF_HUB_OFFLINE=true` 启动，避免演示时被不稳定的公网下载卡住。
首次填充缓存时显式运行 `python scripts/quickstart.py --mode demo --download-models`；
缓存缺失且未允许下载时，容器快速失败并提示模型不可用。

## 数据 manifest

[`examples/demo/manifest.json`](../examples/demo/manifest.json) 是演示数据的唯一清单，
记录：

- 来源、许可证、生成方式、文档 ID、语言、版本与分类；
- 目标知识库与租户；
- 可回答问题、预期引用文档；
- Markdown、CSV、确定性 PDF、版本冲突、多跳与租户负样本；
- 人工评审状态。当前清单明确记录独立第二评审者尚未到位，不会把自动检查冒充
  两名人类评审。

导入脚本读取该 manifest，不再扫描目录猜测文件。PDF 在本地由
`examples/demo/docs/09-demo-faq.txt` 确定性生成，不下载外部素材。

重复执行 `demo` 会复用同名知识库、已完成文档任务、用户、工作流、审批、Webhook
和 API Key。只有在文档任务尚不存在时才上传；因此重复执行不会堆叠同一文档。
如需从零恢复，使用：

```bash
python scripts/quickstart.py --down    # 停止并保留卷
python scripts/quickstart.py --clean   # 停止并删除本地命名卷，破坏数据
```

## 面试演示路径

1. 打开 `http://127.0.0.1:8080/admin/engine/files`，确认 `01` 到 `12` 文档均为
   `COMPLETED`，其中 `09-demo-faq.pdf` 与 `08-retrieval-metrics.csv` 展示 PDF
   和表格路径。
2. 打开 `search`，选择 `vector + bm25`，查询“当前版本的重排默认超时是多少？”，
   展示当前 v2 文档命中以及 `rerank_model` 可选项。
3. 打开 `chat`，提问同一问题，展示正文角标、结构化 `citations`、`trace_id` 与
   运行轨迹。再问“董事会下一次线下会议在哪个城市举行？”，展示无证据拒答。
4. 在长期记忆接口或相应页面展示新增、语义召回与删除。自检脚本使用的临时记忆
   会在证据保存后删除。
5. 打开 `approvals` 与 `audit`，展示支付审批、审批人、理由、资源 ID 与
   `demo-trace-approved`。
6. 运行 `demo_selfcheck.py` 的故障演练：停止 Qdrant，使用唯一查询确认
   `503 CAPABILITY_UNAVAILABLE`，恢复 Qdrant 并确认真实检索重新成功。缓存不能
   作为恢复证据。

## 自动证据

`python scripts/quickstart.py --mode demo` 会运行：

```bash
python nexus-flow/scripts/seed_demo_data.py
python nexus-flow/scripts/demo_selfcheck.py
```

自检覆盖：

- 已完成的上传、解析、索引任务；
- vector、BM25、hybrid 与 rerank；
- RAG 回答引用及引用正文；
- 无答案拒答；
- 主租户 / 隔离租户可见性；
- 长期记忆新增、召回、删除；
- 审批和审计数据；
- Qdrant 不可用时 `503 CAPABILITY_UNAVAILABLE`，恢复后检索成功。

聊天检索默认使用 `RAG_SCORE_THRESHOLD=0.02` 过滤低分邻近片段；没有达到阈值的
可引用证据时回答必须拒答。聊天证据判断使用
`RAG_RERANK_MODEL=BAAI/bge-reranker-v2-m3`；独立检索基线仍可不启用重排，
以便区分关键词、语义、混合和混合+重排。该阈值是本地演示配置，不代表生产语料上的
通用最优值。HyDE 默认关闭，避免模型先编造一个假设答案再把它“检索”成证据。

本地运行证据写入被 Git 忽略的 `nexus-flow/eval/demo_selfcheck.json`。不要把该文件
中的运行时 ID 或本机信息直接作为长期公开证据；issue 结果只保留脱敏摘要。

## 检索评测

金标集为 [`eval/golden.jsonl`](../eval/golden.jsonl)，当前 120 条，覆盖：

- 精确事实与同义改写；
- 多跳问题；
- CSV 表格；
- v1/v2 版本冲突；
- 跨租户负样本；
- 不可回答与敏感问题；
- PDF FAQ 和安全/运维边界。

四组评测分别运行：

```bash
cd nexus-flow
python eval/rag_eval.py --base-url http://127.0.0.1:18080 \
  --kb-name 示例知识库 --mode keyword --k 5 --report eval/report-keyword.json
python eval/rag_eval.py --base-url http://127.0.0.1:18080 \
  --kb-name 示例知识库 --mode semantic --k 5 --report eval/report-semantic.json
python eval/rag_eval.py --base-url http://127.0.0.1:18080 \
  --kb-name 示例知识库 --mode hybrid --k 5 --report eval/report-hybrid.json
python eval/rag_eval.py --base-url http://127.0.0.1:18080 \
  --kb-name 示例知识库 --mode hybrid-rerank --k 5 --with-chat \
  --report eval/report-hybrid-rerank.json
```

指标包括 `Recall@k`、`MRR`、`nDCG@k`、引用精确率、无答案拒答率与租户隔离通过率。
正例指标只统计有金标来源的问题；负样本不会通过“召回为空”拉高 Recall。

这些是本地合成语料评测，不是生产质量证明。发布结果必须同时写明模型、维度、
manifest 版本、k、数据集规模和失败样例。不要用单个示例、缓存命中或绿色 CI 代替
真实检索指标。

## 未完成项与恢复

- 两名独立人类评审尚未完成；manifest 明确标记为
  `pending_independent_second_reviewer`。补齐时需保留两人标识、分歧和裁决记录，
  并重新冻结金标版本。
- 外部 LLM 凭据缺失时，chat 引用、拒答和记忆抽取不能通过。使用 `--mode smoke`
  只能证明服务启动，不能宣称 RAG 验收完成。
- GPU、本地 embedding/rerank 权重或外部模型不可达时，严格检索必须失败关闭；恢复
  模型能力后重新运行 `--mode demo`，不要跳过失败项。

## 模型依赖

| 组件 | 固定名称 | 许可 | 本地来源 |
| --- | --- | --- | --- |
| Embedding | `BAAI/bge-m3` | MIT | TEI `local-embedding`，`hf-cache` 卷 |
| Rerank | `BAAI/bge-reranker-v2-m3` | Apache-2.0 | TEI `local-rerank`，`hf-cache` 卷 |
| 生成 | 由 `RAG_LLM_MODEL` 指定 | 由模型提供方决定 | OpenAI 兼容外部端点 |

不可变 revision、缓存卷与离线失败策略记录在
[`examples/demo/model-dependencies.json`](../examples/demo/model-dependencies.json)。
切换 embedding 模型或维度后必须重建 Qdrant 集合；不能混用旧向量与新的模型指纹。

## 常见故障

| 现象 | 检查 | 恢复 |
| --- | --- | --- |
| 8080 返回登录页但 Gateway 不通 | `http://127.0.0.1:18080/healthz` | 查看 `gateway` 与 `auth-service` 日志 |
| 检索 503 `CAPABILITY_UNAVAILABLE` | Qdrant、embedding、LlamaIndex 健康 | 修复依赖后使用唯一查询绕过缓存重试 |
| 文档任务 `FAILED` | 任务 `error_msg`、MinerU 与对象卷 | 修复后重跑 demo；不要直接改状态 |
| rerank 未应用 | `RERANK_URL`、`RERANK_MODEL`、local-rerank 日志 | 启动 `--profile local-models` 或清空请求中的 rerank |
| 评分低于阈值 | 报告中的失败样例和 manifest 版本 | 调整数据/配置后重新跑全量，不要降低阈值掩盖回归 |
