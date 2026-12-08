# 本地多副本高可用验证

本地高可用配置验证多副本下的应用正确性。它不是生产集群，也不证明中间件高可用。

## 拓扑

使用两个 Compose 项目：

- `epic-blend-ha`：NexusFlow 服务和共享中间件，使用网络 `epic-blend-ha`。
- `epic-blend-ha-apps`：学习者后端/前端和 Nginx 边缘。

端口 `8080` 的单节点栈保持独立。高可用模式使用端口 `18080`，以及独立的学习者
数据 PostgreSQL 卷和数据库。

需要多副本的应用：

- gateway
- auth service
- user service
- query service
- processing worker
- learner backend
- learner frontend

PostgreSQL、Redis、RabbitMQ、Qdrant 和对象存储共享。会话、撤销、限流、幂等或任务
领取状态都不能依赖请求停留在某一个副本。

## 启动与停止

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action up -Replicas 2
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action status -Replicas 2
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action verify -Replicas 2
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action down
```

`down` 保留命名卷。只有明确希望丢失本地数据时，才使用脚本提供的清理/删除操作。

## 已验证内容

2026-12-03 的本地运行启动 24 个容器，并确认每个必需应用服务都有两个健康副本。

| 领域 | 证据 |
| --- | --- |
| 身份 | 登录、`/v1/me`、`/api/me`、刷新、登出、改密和停用令牌均可跨副本工作。 |
| 令牌失效 | 登出或改密后，旧 access 和 refresh 令牌返回 `401`。 |
| 共享限流 | 一个 6 RPM Key 在两个网关间只产生一次成功和七次 `429`；租户突发分散到两个网关但配额没有翻倍。 |
| Redis 中断 | 网关和学习者后端均返回 `503`；Redis 恢复后流量恢复。 |
| 滚动替换 | 十二个目标副本逐个终止；替代副本变为健康，持续探测未发现未处理 5xx。 |
| 数据库初始化 | 两个空学习者后端同时启动；PostgreSQL advisory lock 只产生一次 schema/seed 初始化。 |
| 上传与 Webhook | 通过一个后端上传的文件可从另一个后端读取；重复 `task.completed` 投递只产生一个持久事件。 |
| 产品 E2E | RAG、沙箱、空操作工作流、上传/解析、前端和 `/admin/engine/` 均可通过单一入口工作。 |

## 故障命令

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action rolling -Replicas 2
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action redis-fault -Replicas 2
```

滚动演练终止准确的本地容器名，并由夹具重新创建预期任务。Compose 不提供
Kubernetes controller 语义；这种补偿不能描述为生产滚动发布。

Redis 演练暂停共享 Redis，验证失败关闭响应，恢复 Redis，然后检查受保护流量恢复
为 `200`。

## 重跑容量测试

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action capacity
```

夹具会在单副本和双副本下运行相同的四并发路径。解释结果时需同时考虑成功请求、
`429` 数、延迟、CPU/RSS、PostgreSQL 连接和 Redis 客户端。由 `429` 主导的更高
请求率不代表额外容量。

当前结果见[容量](capacity.md)。

## 已知限制

- 中间件为单实例，未做故障切换。
- Docker Desktop 横向扩展不能替代 Kubernetes 就绪、PDB、反亲和或滚动更新行为。
- 容量负载使用本地模型或无外部模型推理，不能预测托管模型延迟或配额。
- 真实模型延迟下的长连接 SSE 和工作流行为仍需专门的生产类测试。
- 服务令牌委托调用仍需最终用户审计归因。
