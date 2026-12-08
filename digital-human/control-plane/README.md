# Digital Human 控制面

`control-plane/` 是独立的 Go `ldtflow` 编排与控制面实验链。它原来嵌套在主后端
目录中，但拥有自己的 `go.mod`，也不需要由 FastAPI 主后端导入，因此现在作为
数字人顶层的独立模块维护。

它负责拉起 Python 运行时宿主、校验跨语言服务契约并暴露仅回环的控制通道，
默认监听 `127.0.0.1:8765`。它不由 `../scripts/start-dev.*` 启动；桌面开发默认只
需要 `frontend` 和 `backend`。

## 构建与测试

```powershell
cd digital-human/control-plane
go test ./...
go vet ./...
```

运行时契约和配置位于主后端。例如从本目录执行 dry-run 时，需要显式把
`--root ../backend` 指向对应项目根：

```powershell
go run ./cmd/ldtflow --root ../backend --dry-run
```

模块路径 `ldt/orchestrator` 是既有 Go 导入标识符，不是当前目录名；改变它会影响
所有 Go 包导入，因此本次迁移只调整文件系统边界和引用，不改变业务行为。
