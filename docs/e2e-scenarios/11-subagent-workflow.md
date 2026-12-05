# 11 · SubAgent 持久化、DAG、循环、审批与取消

- 场景 ID：`ERIS21-11`
- 类别：Agent 与工作流
- 目标功能：创建一次性 SubAgent，运行 no-op、循环和人工审批 DAG，并验证重复审批与取消语义。

## 前置条件

- Agent Hub 注册与工作流服务可用
- 动态注册开关已启用

## 测试数据

- SubAgent 名称 eris21-agent-*
- DAG 名称均含 eris21-

## 执行步骤

1. 创建 SubAgent 并读取持久化记录。
2. 调用 SubAgent 并删除。
3. 保存/校验 DAG 并运行 no-op。
4. 运行 loop 并读取子运行。
5. 运行 human_approval，批准后重复决策，再运行一个可取消 DAG。

## 预期结果

- SubAgent 可创建、读取、调用和删除。
- DAG 保存和运行成功，循环生成子运行。
- 审批挂起后可恢复，重复决策返回 409，取消有终态。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | SubAgent created | {"registered":"eris21-1afe1da73a-agent","tenant_id":"code_learning","kind":"llm","ttl_seconds":0} |
| PASS | SubAgent persisted | {"name":"eris21-1afe1da73a-agent","tenant_id":"code_learning","kind":"llm","capabilities":["agent.call"],"endpoint":"","priority":10,"healthy":true,"failures":0,"ttl_seconds":0,"version":"1.0","risk":"read","created_by":"6e4b8f51-86cc-4543-a3fd-08d6dec8e0f4","model":"","tools":[],"skills":["eris21.e |
| PASS | SubAgent call completed | {"ok":true,"agent":"eris21-1afe1da73a-agent","data":{"agent":"eris21-1afe1da73a-agent","capability":"agent.call","answer":"eris21-#1afe1da73a","steps":[],"kb_ids":[]},"error":"","latency_ms":269.07,"degraded":false,"attempts":1} |
| PASS | DAG definition saved | {"definition":{"id":"wf-9603fdd5de638e4c","tenant_id":"code_learning","name":"eris21-1afe1da73a-saved","description":"ERIS-21 disposable workflow","category":"chat","dag":{"name":"eris21-1afe1da73a-noop","nodes":[{"id":"start","type":"noop"}],"edges":[]},"status":"draft","version":0,"created_by":"6e4b8f51-86cc-4543-a3fd-08d6dec8e0f4","created_at":"2026-12-05T05:21:59.215562397Z","updated_at":"2026 |
| PASS | DAG validation 200 | {"order":["start"],"valid":true} |
| PASS | no-op DAG completed | {"run_id":"run-1796448119230162644","status":"COMPLETED","dag":"eris21-1afe1da73a-noop","order":["start"],"results":[{"node_id":"start","output":{"status":"ok"},"duration":42731}],"output":{"nodes.start":{"status":"ok"},"start.status":"ok"}} |
| PASS | loop DAG completed | {"run_id":"run-1796448119242159727","status":"COMPLETED","dag":"eris21-1afe1da73a-loop","order":["loop"],"results":[{"node_id":"loop","output":{"count":3,"failed":0,"results":[{"index":0,"status":"COMPLETED","output":{"index":0,"item":"a","nodes.noop":{"status":"ok"},"noop.status":"ok"}},{"index":1,"status":"COMPLETED","output":{"index":1,"item":"b","nodes.noop":{"status":"ok"},"noop.status":"ok"} |
| PASS | loop sub-runs persisted | {"runs":[{"id":"run-1796448119242159727:loop:1","dag":{"name":"eris21-1afe1da73a-inner","nodes":[{"id":"noop","type":"noop"}],"edges":[]},"input":{"index":1,"item":"b"},"meta":{"TenantID":"code_learning","UserID":"6e4b8f51-86cc-4543-a3fd-08d6dec8e0f4","TraceID":"532fc9cb5655e377ff8452515bd09758","RequestID":""},"status":"COMPLETED","order":["noop"],"results":[{"node_id":"noop","output":{"status":" |
| PASS | approval resume completed | {"run_id":"run-1796448119266193368","status":"COMPLETED","dag":"eris21-1afe1da73a-approval","order":["gate","after"],"results":[{"node_id":"gate","output":{"approved":true,"by":"6e4b8f51-86cc-4543-a3fd-08d6dec8e0f4","reason":"ERIS-21 automated evidence"},"duration":31565},{"node_id":"after","output":{"status":"ok"},"duration":15702}],"output":{"after.status":"ok","gate.approved":true,"gate.by":"6e |
| PASS | duplicate decision rejected | {"error":"run is not waiting for approval","status":"COMPLETED"} |
| PASS | in-flight cancellation target reached | http node started=True |
| PASS | workflow cancellation accepted | {"run_id":"eris21-1afe1da73a-cancel-c29f001a","status":"CANCELED"} |
| PASS | in-flight run persisted as CANCELED | {"error":"context canceled","result":{"run_id":"eris21-1afe1da73a-cancel-c29f001a","status":"CANCELED","dag":"eris21-1afe1da73a-cancel","order":["wait"],"results":[{"node_id":"wait","duration":9460026,"error":"http node: request failed: Get \"http://host.docker.internal:51480/slow/4d9636fe603e47b786fe36a6fc55f4ff\": context canceled"}],"output":{}}} |
| PASS | transient DAG retry completed on attempt 3 | {"run_id":"run-1796448119324611002","status":"COMPLETED","dag":"eris21-1afe1da73a-retry","order":["flaky"],"results":[{"node_id":"flaky","output":{"headers":{"Content-Length":"26","Content-Type":"application/json","Date":"Sat, 05 Dec 2026 05:21:59 GMT","Server":"BaseHTTP/0.6 Python/3.13.9"},"json":{"attempt":3,"ok":true},"status":200,"text":"{\"ok\": true, \"attempt\": 3}"},"duration":161195769}], |

## 截图

[![workflow-canvas](11-subagent-workflow/01-workflow-canvas.png)](11-subagent-workflow/01-workflow-canvas.png)

截图：`11-subagent-workflow/01-workflow-canvas.png` — workflow-canvas
[![agent-and-workflow](11-subagent-workflow/02-agent-and-workflow.png)](11-subagent-workflow/02-agent-and-workflow.png)

截图：`11-subagent-workflow/02-agent-and-workflow.png` — agent-and-workflow

## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 删除一次性 SubAgent 和工作流定义。
- SubAgent 删除 HTTP 200。
- 工作流定义删除 HTTP 200。
