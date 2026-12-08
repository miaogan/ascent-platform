# Agent Hub PostgreSQL 持久化

后端配置为 `driver=postgres` 时，Agent Hub 把 PostgreSQL 作为持久事实来源。DSN
缺失、连接池无法连接或迁移失败时，不会回退到进程内存。显式 `driver=memory` 仅
用于本地开发和测试。

## 后端与配置

现有环境变量构成完整公开契约：

| 后端 | Driver 变量 | DSN 变量 | 表 |
| --- | --- | --- | --- |
| Custom SubAgents | `AGENT_HUB_REGISTRY_DRIVER` | `AGENT_HUB_REGISTRY_DATABASE_URL` | `custom_agents` |
| HITL approvals | `AGENT_HUB_APPROVAL_DRIVER` | `AGENT_HUB_STATE_DATABASE_URL` | `agent_approvals` |
| Audit trail | `AGENT_HUB_AUDIT_DRIVER` | `AGENT_HUB_STATE_DATABASE_URL` | `audit_logs` |
| MCP sessions | `AGENT_HUB_MCP_SESSION_DRIVER` | `AGENT_HUB_STATE_DATABASE_URL` | `mcp_sessions` |

Registry 与状态数据可以共享一个 PostgreSQL 实例/数据库，也可以使用独立 DSN。共享
DSN 的已启用后端在一个进程中共享一个有界连接池。DSN 只能来自环境变量或部署
Secret；不得把凭据放入 Compose、ConfigMap、源码、日志、健康响应或 issue 评论。

`APP_ENV=prod` 要求四个 driver 全部使用 PostgreSQL。任一 driver 仍为 `memory`
都会导致启动失败。开发环境支持设置 `APP_ENV=dev` 并显式选择 `memory`。

额外调优：

| 变量 | 默认值 | 含义 |
| --- | --- | --- |
| `AGENT_HUB_DATABASE_POOL_MIN_SIZE` | `1` | Warm connections per DSN |
| `AGENT_HUB_DATABASE_POOL_MAX_SIZE` | `10` | 每个进程、每个 DSN 的最大连接数 |
| `AGENT_HUB_DATABASE_CONNECT_TIMEOUT_SECONDS` | `5` | Connection/acquire timeout |
| `AGENT_HUB_REGISTRY_RECONCILE_SECONDS` | `2` | 跨副本自定义 SubAgent 收敛周期 |

连接池必须按 PostgreSQL 连接上限规划。使用一个 DSN 时，由于 registry、审批、审计
和会话存储共享同一池，每个 Agent Hub 副本最多使用
`AGENT_HUB_DATABASE_POOL_MAX_SIZE` 个连接。独立 DSN 会创建独立池。为迁移、管理和
其他服务保留余量；不能简单把最大值乘以副本数耗尽服务器上限。

## 启动、迁移与就绪

迁移是 `services/agent-hub/src/nexusflow_agents/migrations/` 下的版本化 SQL 文件。
启动时，进程会：

1. 打开并预热连接池。
2. 获取 PostgreSQL advisory 事务锁。
3. 创建或校验 `agent_hub_schema_migrations`。
4. 应用未执行迁移，并校验已应用文件的 checksum。
5. 释放锁。
6. 在开始提供流量前加载自定义 SubAgent。

因此并发副本会串行执行迁移，不会争用 DDL。重复运行同一镜像具备幂等性。修改已经
应用的迁移会使启动失败；应新增迁移。

审计月分区使用独立的按 schema advisory 事务锁。同时启动或同时跨月边界的副本会
串行创建当前和下一分区，不会在
`CREATE TABLE IF NOT EXISTS ... PARTITION OF` 上竞争。

`/healthz` 只是进程存活状态，进程能提供 HTTP 时保持 `200`。`/readyz` 检查每个
已启用后端、PostgreSQL 连接和必需迁移版本。依赖不可用时返回 `503`，并给出各后端
driver/就绪字段和有界错误码，绝不返回 DSN 或凭据。

MCP 会话数据库故障同样显式：返回 HTTP `503`、`code=mcp_session_unavailable`、
失败操作和有界 driver 错误码，绝不转换为不存在的会话（`404`）或空租户。共享
数据库检查失败后，已启用 MCP 会话后端的 `/readyz` 在连接恢复前返回 `503`。

审批和审计写入保留有界运行错误处理，数据库中断不会把已授权请求变成无法解释的
异常。`/readyz` 仍报告后端不可用，使负载均衡器移除副本。审批决策本身使用数据库侧
状态条件，因此只有第一次决策生效。

## 自定义 SubAgent 一致性

PostgreSQL 是 Registry 的权威来源。每个副本按
`AGENT_HUB_REGISTRY_RECONCILE_SECONDS` 对账完整自定义 Agent 集，在本地调度器和
`subagent.<name>` 工具桥中删除已删除 Agent 并刷新变更定义。轮询失败会保留最后
已知良好本地集，但数据库检查会使就绪失败。成功重启会在接纳流量前加载数据库内容。

TTL 与行一起存储。过期行在 Registry 对账时清理，之后不再加载。键为
`(tenant_id, name)`，因此不同租户中的同名 Agent 不会互相覆盖。并发 upsert 和
delete 以最终数据库状态为准；下一次对账会移除本地残留。

周期性对账会更新注册定义，但不重置运行时健康连续计数。因此健康探测失败会跨对账
周期累计，不健康的远端 SubAgent 达到配置阈值后退出路由。

实现有意使用周期对账而非 `LISTEN/NOTIFY`：它更容易通过连接池运行，且收敛边界是
硬性、可度量的。需要更短边界时降低
`AGENT_HUB_REGISTRY_RECONCILE_SECONDS`，并考虑增加的查询负载。

## 数据库初始化与权限

使用专用数据库时，在应用外创建应用角色和数据库，然后只授予服务需要的权限：

```sql
CREATE ROLE agent_hub LOGIN PASSWORD :'agent_hub_password';
CREATE DATABASE agent_hub OWNER agent_hub;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE agent_hub TO agent_hub;
GRANT USAGE, CREATE ON SCHEMA public TO agent_hub;
```

首次部署需要对目标 schema 具有 `CREATE`，以创建迁移表、应用表、索引和审计分区。
加固后的分角色方案可以使用迁移角色运行迁移，并让运行时角色只对四张 Agent Hub
表持有 `SELECT`、`INSERT`、`UPDATE` 和 `DELETE`。运行时角色没有未来 DDL 权限时，
先以独立预部署迁移任务应用新迁移，再上线新镜像。

`audit_logs` 按月做范围分区。进程会预创建当前和下一月，并每小时执行保留维护。
保留策略使用 `DROP TABLE` 时，迁移角色需要拥有分区子表或具备等价权限。既有非分区
`audit_logs` 仍通过删除行运行，要获得分区保留能力需要计划表迁移。

## 备份与恢复

使用环境或 `.pgpass` 提供的凭据执行一致的 `pg_dump` 逻辑备份，不得在提交命令中
嵌入密码：

```bash
pg_dump --format=custom --no-owner --file=agent-hub.dump "$AGENT_HUB_BACKUP_DSN"
pg_restore --clean --if-exists --no-owner --dbname="$AGENT_HUB_RESTORE_DSN" agent-hub.dump
```

必须备份四张表以及 `agent_hub_schema_migrations`；只恢复 `custom_agents` 会丢失
审批、审计历史和 MCP 会话元数据。时间点恢复应使用 PostgreSQL 集群 WAL 归档，
先恢复到新实例，再在切换流量前验证 `/readyz` 和 Agent 读写路径。每次修改迁移的
发布前，至少测试一次恢复到隔离数据库。

## 升级与回滚

1. 执行备份并确认恢复访问。
2. 针对 staging 副本启动一个新副本或预部署迁移任务。
3. 确认 `/readyz` 报告所有已启用后端和迁移版本。
4. 上线新镜像。新副本就绪前，已有副本继续服务。
5. 在两个副本上执行创建/更新/列表/删除以及审批/会话读取。

各副本的客户端 checksum 必须与镜像匹配。旧镜像能理解当前 schema 时，应用回滚是
安全的。迁移默认只向前，不得删除 `agent_hub_schema_migrations` 行。若发布与旧镜像
不兼容，先使用升级前备份或恢复快照回滚数据库，再恢复旧镜像。

## 本地复现

运行隔离的临时 PostgreSQL 实例：

```bash
docker run --rm -d --name agent-hub-pg \
  -e POSTGRES_USER=nexusflow \
  -e POSTGRES_PASSWORD=agent-hub-test-only \
  -e POSTGRES_DB=agent_hub_test \
  -p 127.0.0.1:55432:5432 postgres:16-alpine

cd nexus-flow/services/agent-hub
AGENT_HUB_TEST_DATABASE_URL='postgresql://nexusflow:agent-hub-test-only@127.0.0.1:55432/agent_hub_test' \
REQUIRE_AGENT_HUB_POSTGRES_TESTS=1 \
  python -m pytest tests/test_postgres_state.py -q -rs

docker rm -f agent-hub-pg
```

`AGENT_HUB_TEST_DATABASE_URL` 缺失时集成文件会跳过，该跳过不等于 PostgreSQL
测试通过。集成测试覆盖并发/重复启动、全字段 CRUD 与租户隔离、重启持久化、API 与
SQL 变更在另一副本收敛、`/v1/call`、TTL 清理、并发 upsert/delete、并发审计分区
创建、审批/审计/会话跨副本可见性，以及数据库不可达行为。
