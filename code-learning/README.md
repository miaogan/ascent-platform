# Code Learning

`code-learning` 是 **Ascent** 中面向学习者的应用。目录名遵循仓库的小写
`kebab-case` 规则；产品名称是 Ascent。运行时的租户、产品和指标标识仍使用
`code_learning`，它们不是文件系统路径。

受支持命令见根目录 [README](../README.md) 和
[部署指南](../docs/deployment.md)。本组件没有独立运行时。

## 职责

- 简历上传、带证据的画像、岗位匹配、面试与评估流程、报告、学习计划、练习和管理员
  体验。
- 学习者 PostgreSQL 表以及产品自有评估/会话记录。
- 调用 NexusFlow 完成身份、检索、RAG 问答、嵌入、文档索引、长期记忆、沙箱执行和
  工作流。

## 运行时契约

- 唯一受支持入口是融合单节点栈和融合高可用栈。
- NexusFlow 身份为必需；不存在本地登录或双认证部署。
- PostgreSQL 是权威存储，SQLite 副本/独立模式已禁用。
- RAG、嵌入和长期记忆由 NexusFlow 提供。
- NexusFlow、LlamaIndex、Qdrant 或模型服务不可用时，受影响 API 返回
  `503 CAPABILITY_UNAVAILABLE`；Web UI 显示中文可用性提示和重试建议。
- 其他能力不可用时同样失败关闭，不返回空成功、过期缓存结果或本地规则替代。

参见[能力边界](../docs/capability-boundary.md)。

## 开发

在仓库根目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/setup-local.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action up
```

学习者应用通过 `http://127.0.0.1:8080` 提供；高可用夹具使用
`http://127.0.0.1:18080`。

后端：

```powershell
cd code-learning/backend
python -m pytest -q
python -m ruff check app tests
```

前端：

```powershell
cd code-learning/frontend
npm test
npm run typecheck
npm run lint
npm run build
```

测试环境可以使用与历史算法隔离的旧夹具。融合启动校验会拒绝本地认证、SQLite 副本、
本地 RAG 数据填充和旧向量模式，因此这些夹具不能启动部署。

## 历史材料

`legacy/` 下的文件保留旧 Compose 覆盖层和文档，用于恢复及迁移审查。它们不是受
支持入口，不得用于启动第二套应用栈。
