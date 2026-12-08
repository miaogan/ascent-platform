# 本地单节点部署走查

本文记录一次**真实执行**的本地单节点部署与验收：命令、实际输出、验收结果和页面
截图都来自 2026-12-08 在 Windows + Docker Desktop 上对当前仓库 `main` 的实跑，
不是设计稿、mock 页面或历史截图。它是[部署](deployment.md)的操作展开，不替代
部署文档中的配置归属、升级回滚和拓扑对比。

两种本地拓扑都不是生产配方；生产必须补齐 TLS、域名与 CORS、密钥管理、托管数据
服务、资源限制、备份恢复演练和容量测试。

## 适用范围

- 拓扑：本地单节点融合栈，入口 `http://127.0.0.1:8080`。
- 模式：只支持融合运行时。NexusFlow 提供身份、检索、嵌入、模型、工作流、沙箱和
  长期记忆；学习者应用不启动独立栈，也不做本地降级。
- 不覆盖：多副本高可用夹具（见[高可用验证](ha.md)）、数字人本地运行、生产上线。

## 前置条件

- 使用 Linux 容器的 Docker Desktop。
- Windows PowerShell 5.1 或 PowerShell 7。
- Python 3（用于生成 RS256 密钥）。
- 组合栈至少 6 GiB 可用内存；本次机器为 31 GiB 内存、Docker 分配 16 GiB / 16 核。
- 回环端口 `8080`（学习者入口）与 `18080`（NexusFlow 网关映射）空闲。

## 步骤一：初始化本地配置

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/setup-local.ps1
```

实际输出：

```text
Local configuration is ready.
  NexusFlow env: <repo>/nexus-flow/deploy/.env
  Public key:    <repo>/nexus-flow/deploy/secrets/jwt_public_keys.json
  Fusion env:    <repo>/code-learning/backend/.env.fusion
Secret values were not printed.
```

脚本是幂等的：只创建被 Git 忽略的本机文件，不覆盖已有值，也不打印密钥。生成内容
包括 `nexus-flow/deploy/.env`、RS256 签名私钥与公钥 JSON、
`code-learning/backend/.env` 与 `code-learning/backend/.env.fusion`。需要重新生成
时，先有意移走本地文件再重跑。

## 步骤二：启动融合栈

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action up
```

该命令依次对 NexusFlow 与学习者应用执行 `docker compose up -d --build`，并为
NexusFlow 启用 `local-models` profile。实际输出结尾：

```text
 Image ascent-single-backend Built
 Image ascent-single-frontend Built
 Container ascent-single-backend-1 Healthy
 Container ascent-single-frontend-1 Started
Ascent is starting at http://127.0.0.1:8080
Run: powershell -NoProfile -File ./scripts/local.ps1 -Action status
```

本次首次构建耗时约 24 分钟，共构建 15 个镜像（NexusFlow 13 个 + 学习者前后端
2 个）。耗时主要来自容器内从 PyPI 拉取依赖；镜像缓存命中后重启会快很多。

## 步骤三：读取初始管理员密码

初始管理员用户名为 `admin`，密码由初始化脚本随机生成并写入
`nexus-flow/deploy/.env` 的 `SEED_ADMIN_PASSWORD`。请在本地读取，不要提交、打印
或写入文档。首次登录后必须修改密码。

## 步骤四：健康检查与状态

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action status
Invoke-WebRequest http://127.0.0.1:8080/health
```

`status` 会列出两个 Compose 项目的容器并请求 `/health`。本次实际响应：

```json
{
  "status": "ok",
  "version": "0.4.0",
  "ai_configured": true,
  "db": "postgresql",
  "db_status": "up",
  "redis_status": "up",
  "db_replica": "na",
  "rag_embedder": "nexusflow",
  "ai_provider": "nexusflow",
  "ai_model": "deepseek-chat",
  "ai_json_mode": "none"
}
```

![未认证访问 /health 的真实响应](assets/local-deployment/01-health-endpoint.png)

数据面容器（PostgreSQL、Redis、RabbitMQ、Qdrant）与全部应用服务均显示
`healthy`；本地嵌入与重排容器（`local-models` profile）随栈启动。

## 步骤五：登录与入口核对

打开 `http://127.0.0.1:8080`，使用 `admin` 与生成的密码登录。

![学习者登录页（未填写凭据）](assets/local-deployment/02-login-page.png)

登录成功后进入学习者工作台，顶部栏出现即表示 RS256 Cookie 会话已建立。

![登录后的学习者工作台](assets/local-deployment/03-workbench-after-login.png)

学习者画像页由融合栈提供，用于确认学习者后端与共享数据面连通。

![学习者画像页](assets/local-deployment/04-learner-profile.png)

## 步骤六：验收清单实测

[部署](deployment.md)给出 8 项最低检查。本次按原意逐项实测，并把身份、检索、问答
和门禁拆成更细的断言，共 12 项，**全部通过**。

| # | 检查项 | 结果 | 实测要点 |
| --- | --- | --- | --- |
| 1 | `/health` 返回 200 | 通过 | `status=ok`，`db_status=up`，`redis_status=up` |
| 2 | 学习者登录成功 | 通过 | `POST /api/auth/login` 返回 200，写入 `nf_at`、`nf_rt` Cookie |
| 3 | 学习者与平台身份一致 | 通过 | `/api/me` 的 `id` 与 `/admin/engine/api/v1/me` 的 `user_id` 相同 |
| 4a | 知识库创建 | 通过 | `POST /admin/engine/api/v1/knowledge-bases` 返回 200 与 `knowledge_base.id` |
| 4b | 文档上传被接受 | 通过 | `POST /admin/engine/api/v1/files` 返回 202 与 `task_id` |
| 4c | 处理任务完成 | 通过 | 轮询 `/v1/tasks/{task_id}` 达到 `COMPLETED` |
| 5a | 混合检索有依据 | 通过 | vector + bm25 路由返回分块，`embedding_model` 为 `BAAI/bge-m3` |
| 5b | RAG 问答带引用 | 通过 | `/v1/chat` 返回 `answer` 与 `citations` |
| 5c | 能力清单可读 | 通过 | `/v1/system/capabilities` 返回 200 |
| 6 | 沙箱执行 Python | 通过 | `POST /api/sandbox/execute` 返回 `stdout: "42\n"` |
| 7 | 空操作工作流完成 | 通过 | `validate` 返回 `valid: true`，`run` 返回 `status=COMPLETED` |
| 8 | 管理门禁生效 | 通过 | 带会话访问 `/admin/engine/` 返回 200，匿名访问返回 404 |

验收过程创建的一次性知识库已通过 `DELETE /v1/knowledge-bases/{id}` 删除。

### 手工复现命令

以下命令使用 Cookie 罐保存登录态；`$PW` 为本地读取的管理员密码。

```bash
BASE=http://127.0.0.1:8080
GW=$BASE/admin/engine/api

# 登录并保存 Cookie
curl -sS -c cookies.txt -H 'Content-Type: application/json' \
  -d "{\"email\":\"admin\",\"password\":\"$PW\"}" $BASE/api/auth/login

# 身份一致性
curl -sS -b cookies.txt $BASE/api/me
curl -sS -b cookies.txt $GW/v1/me

# 知识库 + 上传 + 任务
KB=$(curl -sS -b cookies.txt -H 'Content-Type: application/json' \
  -d '{"name":"walkthrough-kb","description":"disposable"}' \
  $GW/v1/knowledge-bases | python -c 'import json,sys;print(json.load(sys.stdin)["knowledge_base"]["id"])')
printf '# walkthrough\n\n严格检索失败时返回 CAPABILITY_UNAVAILABLE。\n' > walkthrough.md
TASK=$(curl -sS -b cookies.txt -F "kb_id=$KB" -F 'file=@walkthrough.md;type=text/markdown' \
  $GW/v1/files | python -c 'import json,sys;print(json.load(sys.stdin)["task_id"])')
curl -sS -b cookies.txt "$GW/v1/tasks/$TASK?kb_id=$KB"

# 检索与问答（问答需要 Bearer 令牌）
curl -sS -b cookies.txt -H 'Content-Type: application/json' \
  -d "{\"query\":\"walkthrough\",\"kb_id\":\"$KB\",\"routes\":[{\"type\":\"vector\",\"top_k\":10},{\"type\":\"bm25\",\"top_k\":10}],\"final_top_n\":5}" \
  $GW/v1/search
TOKEN=$(grep nf_at cookies.txt | awk '{print $7}')
curl -sS -b cookies.txt -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d "{\"message\":\"严格检索失败时会发生什么？\",\"kb_id\":\"$KB\"}" $GW/v1/chat

# 沙箱与空操作工作流
curl -sS -b cookies.txt -H 'Content-Type: application/json' \
  -d '{"runtime":"python","code":"print(6 * 7)\n","timeout_seconds":10}' \
  $BASE/api/sandbox/execute
curl -sS -b cookies.txt -H 'Content-Type: application/json' \
  -d '{"dag":{"name":"noop","nodes":[{"id":"start","type":"noop"}],"edges":[]}}' \
  $GW/v1/workflows/run

# 管理门禁：带会话 200，匿名 404
curl -sS -o /dev/null -w '%{http_code}\n' -b cookies.txt $BASE/admin/engine/
curl -sS -o /dev/null -w '%{http_code}\n' $BASE/admin/engine/

# 清理
curl -sS -X DELETE -b cookies.txt $GW/v1/knowledge-bases/$KB
```

## 步骤七：控制台与能力状态

管理员会话可直接进入内嵌 NexusFlow 控制台，无需二次登录；非管理员与未登录访问
统一返回 404。

![内嵌 NexusFlow 控制台](assets/local-deployment/05-embedded-console.png)

![控制台用户管理页](assets/local-deployment/06-console-users.png)

控制台概览与 `/v1/system/capabilities` 一致，本次实测组件状态如下：

| 组件 | 驱动 | 状态 |
| --- | --- | --- |
| 内容门禁 `guardrail` | `rules-local` | 真实 |
| 消息队列 `queue` | `rabbitmq` | 真实 |
| 状态存储 `state_store` | `redis` | 真实 |
| 语音 `speech` | `speech-service` | 真实 |
| 对话模型 `llm_chat` | `extractive-fallback` | 降级 |
| 文档解析 `parser` | `mock` | 降级 |
| 代码沙箱 `sandbox` | `local` | 降级 |
| 向量索引 `vector_index` | `memory` | 降级 |

也就是说：本地栈没有配置外部 LLM 密钥，问答走抽取式回退；检索仍由本地
`BAAI/bge-m3` 嵌入与 Qdrant 提供，并返回带引用的分块。降级项在控制台中显式标出，
不会被伪装成真实模型能力。

## 步骤八：停止与清理

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action down
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action clean
```

`down` 保留命名卷；`clean` 会删除本地容器与命名卷（破坏本地数据，但不影响高可用
项目）。查看日志：

```powershell
docker compose -f nexus-flow/deploy/docker-compose.yml --env-file nexus-flow/deploy/.env logs -f gateway
docker compose -f code-learning/docker-compose.yml -f code-learning/docker-compose.fusion.yml -f deploy/compose.local.yml --env-file nexus-flow/deploy/.env --project-name ascent-single logs -f backend
```

## 本次观察到的注意事项

1. **入口根路径的 `/v1/me` 不是平台 API。** 学习者入口的 Nginx 只把 `/api/` 代理到
   后端，`/v1/me` 会回落到前端 `index.html`。平台身份端点是
   `/admin/engine/api/v1/me`。[部署](deployment.md)中的对应验收项已据此修正。
2. **删除知识库不会回退租户用量计数。** 本次三个一次性知识库删除后，
   `GET /v1/knowledge-bases/{id}` 返回 404，但 `/v1/usage` 仍把它们计入
   `storage_bytes` 与 `file_count`，控制台概览的"知识库用量"面板也会继续列出。
3. **本地命名卷可能带有既有数据。** 本次卷中已存在系统题库的 `FAILED` 入库任务，
   控制台概览的"失败"计数来自这些既有任务，与本次走查无关。需要干净基线时使用
   `clean` 后重新初始化。
4. **单节点拓扑下网关也占用 `18080`。** `nexusflow-gateway` 映射
   `127.0.0.1:18080->8080`，与高可用夹具入口端口相同；同机同时运行两种拓扑时
   需要错开端口。
5. **首次构建很慢。** 容器内从 PyPI 拉取依赖是主要耗时来源；复现前先确认镜像
   缓存与网络状况。
6. **浏览器控制台有非阻断告警。** 截取过程中出现 1 个 401 与 7 个 404 资源请求
   （未登录态探测与静态资源），不影响上述验收项。

## 截图清单与来源

全部截图由 Playwright 以 `1440x1000` 视口对**本轮真实运行的单节点栈**截取，未使用
设计稿、历史截图、mock 页面或手工拼接；截图不包含密码、令牌或连接串。

| 文件 | 页面 | 说明 |
| --- | --- | --- |
| `assets/local-deployment/01-health-endpoint.png` | `/health` | 未认证健康响应 |
| `assets/local-deployment/02-login-page.png` | `/` | 登录页（未填写凭据） |
| `assets/local-deployment/03-workbench-after-login.png` | `/` | 登录后的工作台 |
| `assets/local-deployment/04-learner-profile.png` | `/profile` | 学习者画像页 |
| `assets/local-deployment/05-embedded-console.png` | `/admin/engine/` | 内嵌控制台概览与组件状态 |
| `assets/local-deployment/06-console-users.png` | `/admin/engine/users` | 控制台用户管理 |

截图的资产护照与来源记录见[资产控制](../assets/README.md)与
`assets/evidence/local-deployment-screenshots.md`。分场景的全链路证据另见
[ERIS-21 E2E 场景](e2e-scenarios/README.md)。

## 复跑方式

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/setup-local.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action up
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action status
```

随后按[步骤六](#步骤六验收清单实测)执行验收。全链路 22 个场景的自动化复跑命令见
[ERIS-21 E2E 场景](e2e-scenarios/README.md#复跑命令)。
