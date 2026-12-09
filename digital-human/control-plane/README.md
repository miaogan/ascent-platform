# Digital Human 控制面

`control-plane/` 是独立的 Go `ldtflow` 编排与控制面实验链。它原来嵌套在主后端
目录中，但拥有自己的 `go.mod`，也不需要由 FastAPI 主后端导入，因此现在作为
数字人顶层的独立模块维护。

它负责拉起 Python 运行时宿主、校验跨语言服务契约并暴露仅回环的控制通道，
默认监听 `127.0.0.1:8765`。它不由 `../scripts/start-dev.*` 启动；桌面开发默认只
需要 `frontend` 和 `backend`。

## 当前状态（2026-12-09）

这是「把控制层与数据面从 Python 迁往 Go」的 P0 切片：跨语言控制通道已完成并有
测试守护。P1 已按战略调整重启，先做 `shm_ring` 原型验证收益，再决定全量迁移节奏。
详见[Go 编排迁移决策记录](../docs/research/go-orchestration-decision.md)。

因此：

- 本模块当前**仍不参与日常启动链路**，不产生用户可见功能；P1.2 编排阶段完成后才会接入；
- 本模块的 HTTP 控制面与 `backend/services/control/main.py` 高度重合，且两者
  默认都绑定 `127.0.0.1:8765`——**不可同时启动**，日常开发用后者；
- 修改本模块前先读决策记录里的「实施路径」与「复核条件」。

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
