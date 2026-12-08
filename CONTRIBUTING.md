# 为 Ascent 贡献代码

## 开始之前

- 行为变更和会影响部署的变更应先通过 issue 或提案说明，再开始实现。
- 不得提交密钥、真实简历、客户文档、数据库转储、模型凭据、私钥或机器相关路径。
- `code-learning/`、`nexus-flow/` 和 `digital-human/` 是三个顶层项目目录。
  当前产品/模块显示名分别为学习者产品、NexusFlow 和“数字人 / Digital Human”；
  现有构建、Compose 和测试路径依赖这些目录名。
- 保持安全模型不变：只有认证服务签发 JWT；校验方只接收公钥；Redis 撤销查询
  失败时必须保持失败关闭。

## 命名与路径

新增或移动目录、文档、资源、脚本和源码前，请先阅读[命名规范](docs/naming.md)。
内容与部署路径使用小写 `kebab-case`；Go、Python 和 TypeScript 源文件遵循各自
语言与框架约定。产品根、API 路由、数据库名、环境变量、Compose 资源、生成文件和
已公开命令属于兼容契约，不得以清理外观为由改名。

修改受 Git 跟踪的路径后运行 `python ./scripts/check-naming.py` 和
`python ./scripts/check-naming-migration.py`。

## 开发

创建聚焦单一目标的开发分支，不要把无关工作区改动带入提交。

常用检查：

```powershell
python ./scripts/check-public.py
python ./scripts/check-docs.py
python ./scripts/check-naming.py
python ./scripts/check-naming-migration.py
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action config

cd code-learning/backend
python -m pytest -q
python -m ruff check app tests

cd ../../nexus-flow/backend
go test ./...
go vet ./...

cd ../web
npm ci
npm test
npm run build
```

完整矩阵不适用时，运行与改动对应的最小测试集，并明确说明哪些检查未运行。
部署、身份、持久化、队列和多副本改动还必须运行相应故障与集成检查。

## 拉取请求

拉取请求应包含：

- 用户可见行为和受影响的边界；
- 迁移或兼容性说明；
- 实际运行的检查命令及结果；
- UI/API 变更在有用时附截图或 API 证据；
- 新增数据、模型、图片或随仓库分发依赖对应的许可与来源更新。

不得在 issue、拉取请求、日志、截图或测试夹具中放置凭据或个人信息。示例必须
使用清晰标记的合成数据。

## 提交

使用有逻辑边界的提交。文档、安全、数据和运行时行为构成同一运行单元时，应放在
同一提交中说明。不要把无关清理混入候选发布。

## 公开发布检查清单

发布前执行：

1. 运行 `scripts/check-public.py`。
2. 运行 `scripts/check-docs.py`。
3. 运行 `scripts/check-naming.py`。
4. 运行 `scripts/check-naming-migration.py`。
5. 渲染所有文档中给出的 Compose 命令。
6. 验证全新检出目录能够按 README 完成操作。
7. 记录组件提交和镜像摘要。
8. 核验第三方声明和数据来源。
9. 确认发布说明不会把本地基准结果描述为生产保证。
