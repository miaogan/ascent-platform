# 成对发布清单与回滚

## 合并仓库模型

`ascent-platform` 是 Ascent 唯一的开发、发布和部署仓库。两个组件目录是仓库中的
普通目录树，不是子模块或嵌套仓库。

合并历史把两套源历史保存在各自目录前缀下：

- `code_learning/`: 287 path-scoped commits ending at `f7692da`
- `NexusFlow/`: 121 path-scoped commits ending at `61f489a`
- Merge commit `3a66f2b` has those two imported tips as its parents.

原分支提交 `2f0db9e` 和 `a568f36` 标识公开快照使用的内容。它们对应的源仓库另行
归档，Ascent 发布不会改写或更新这些仓库。

在全新克隆中验证合并谱系：

```powershell
git rev-list --parents -n 1 3a66f2b
git merge-base --is-ancestor source/code-learning-epic-blend main
git merge-base --is-ancestor source/nexusflow-epic-blend main
git log --oneline source/code-learning-epic-blend --
git log --oneline source/nexusflow-epic-blend --
git ls-tree -r --name-only source/code-learning-epic-blend | Select-String '^code_learning/'
git ls-tree -r --name-only source/nexusflow-epic-blend | Select-String '^NexusFlow/'
```

`source/...` 引用是公开仓库中的附注归档标签。它们使路径范围导入可以在全新克隆中
审计，而无需重建两个内部 Git 仓库。

## Ascent 0.1.0 源码快照

| 组件 | 源分支 | 源提交 |
| --- | --- | --- |
| `code_learning` | `epic/blend` | `2f0db9e` |
| `NexusFlow` | `epic/blend` | `a568f36` |

公开提交哈希不同，因为发布前已从两套源历史移除敏感路径。上表的源提交标识准确
指定了本次发布提供的原始内容。

## 发布必填字段

每个生产候选必须记录：

- Ascent 公开提交和 tag；
- 两个组件的源提交；
- 所有应用镜像的 tag 和不可变摘要；
- schema/迁移版本以及迁移应用顺序；
- Compose 文件、profile、覆盖层顺序和渲染后的非敏感配置；
- 活动 JWT Key ID 和公钥位置；
- 外部服务以及模型/嵌入/重排版本；
- 每个迁移、配置和部署产物的校验和或摘要；
- 测试与容量证据路径；
- 回滚负责人和恢复点。

不得把可漂移的 `latest` 作为唯一发布标识。

## Compose 组合

本地单节点：

1. NexusFlow: `nexus-flow/deploy/docker-compose.yml`
2. Learner: `code-learning/docker-compose.yml`
3. Fusion overlay: `code-learning/docker-compose.fusion.yml`
4. Local HTTP overlay: `deploy/compose.local.yml`

本地高可用：

1. NexusFlow: `nexus-flow/deploy/docker-compose.yml`
2. NexusFlow HA overlay: `nexus-flow/deploy/docker-compose.ha.yml`
3. Learner: `code-learning/docker-compose.yml`
4. Fusion overlay: `code-learning/docker-compose.fusion.yml`
5. Learner HA overlay: `code-learning/docker-compose.ha.yml`

高可用覆盖层是备选部署配置，不是生产高可用认证。

## 数据库迁移顺序

1. 备份 PostgreSQL，并验证恢复副本可以被列出和读取。
2. 启动 PostgreSQL 并等待就绪。
3. 启动 NexusFlow 身份/schema 所有者，确认 schema 幂等创建。
4. 启动学习者后端，确认 advisory lock 保护的 schema/seed 完成。
5. 运行知识库与 Webhook 订阅对账。
6. 在接纳常规流量前运行最小 E2E。

破坏性 DDL、完整索引重建、密钥删除和队列清空需要独立维护决策，并记录恢复点。

## 必需密钥

- PostgreSQL 密码；
- 种子管理员密码；
- Agent Hub 管理员令牌；
- Webhook 事件令牌；
- Webhook 加密密钥；
- RS256 活动 Key ID、公钥文件和仅认证服务持有的签名密钥；
- 学习者后端 Webhook 密钥、启用时的服务令牌和应用密钥；
- 按需使用的模型、嵌入、重排、对象存储和可观测性凭据。

密钥只能放在密钥管理器或被忽略的本地文件中，绝不能进入 Git、镜像、issue 评论或
日志。

## 上线

1. 渲染并比较 Compose 配置。
2. 在使用新密钥签名前发布新校验密钥集。
3. 部署兼容的平台服务。
4. 部署学习者后端和前端。
5. 运行健康、登录、令牌失效、上传、Webhook、检索、沙箱、工作流和管理控制台
   检查。
6. 观察错误率、认证 `503`、队列深度、DLQ、数据库连接、Redis 客户端和
   p95/p99 延迟。

## 回滚

1. 把应用镜像切回上一组已知良好版本。
2. 保留当前数据库和持久队列，不删除审计或身份表。
3. 继续启用 RS256 和失败关闭撤销。如果旧镜像无法验证当前算法，应将其作为维护
   窗口决策处理，不能禁用验证。
4. 保留旧公钥，直到所有使用该公钥签发的令牌过期。
5. 重跑登录、`/api/me`、上传、Webhook、检索、沙箱、工作流和 Redis 故障检查。

## 当前发布限制

- 不声明生产容量。
- 本地夹具不包含中间件高可用。
- 未证明生产 TLS、域名和 CORS 配置。
- 服务令牌委托用户审计归因仍未解决。
- 本次发布未测量真实模型成本和延迟。
