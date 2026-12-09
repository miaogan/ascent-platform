# 决策记录：Go 编排迁移（已终止）

> 记录日期：2026-12-09。状态：**迁移终止，Go `control-plane/` 已删除**。
> 本页只保留历史决策、取舍和证据索引，不描述当前可执行入口。

## 最终结论

ERIS-45 根据产品决策把数字人收敛为 Web-only 产品：浏览器通过 HTTP/WebSocket/SSE
访问 FastAPI 后端，Python 继续承载采集、媒体、口型、形象、唱歌、人格和记忆相关
能力。Go `ldtflow`、`ldt/orchestrator`、跨语言 JSON-Lines 控制通道、Go SHM 探针和
对应 CI job 已从受跟踪树删除。

这次删除不改变业务 API、数据库对象、持久化对象键或浏览器媒体能力。历史实现可
通过 Git 历史追溯，但不再属于当前启动链、验证门槛或架构边界。

## 曾评估的方案

历史上的目标是把部分进程编排和实时数据面从 Python 迁到 Go：

- 由 Go 拉起 Python 运行时宿主，再逐步接管服务生命周期；
- 用共享内存环减少 720p 视频帧经过 `mp.Queue` pickle 的拷贝；
- 让 Go 探针验证它能读取 Python 创建的共享内存布局；
- 最终替换 Python 宿主并处理两套控制面的端口冲突。

这套方案没有接入 `scripts/start-dev.*` 主链路，也没有证明相对现有 Python 控制面
的性能收益。引入第二套语言、独立 `go.mod`、跨语言协议、CI、端口和文档维护成本，
与 Web-only 收敛目标不符。

## 保留项

- `backend/libs/shm_ring.py` 和纯 Python 基准继续保留；它们是可复用的实验原型，
  但尚未接入生产链路。
- `backend/services/supervisor.py` 和保留的 Python 本地诊断入口不受影响。
- [shm_ring 历史基准](../evidence/backend-runtime/shm-ring-bench.md)保留，用于说明
  当时的测量结果和限制。
- Git 历史保留完整删除记录，便于审计或以后另行立项。

## 复核条件

只有出现新的产品决策、明确收益数据和独立验收标准时，才应重新评估跨语言编排。
不得从本历史记录推断当前存在 Go 服务、Go 探针或桌面端。

## 相关文档

- [当前架构摘要](../current/architecture.md)
- [当前服务与接口边界](../current/service-contracts.md)
- [数字人文档导航](../README.md)
- [命名迁移清单](../../../docs/naming-migration.md)
