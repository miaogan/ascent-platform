# 决策记录：Go 编排迁移

> 记录日期：2026-12-09。状态：**二次决策：战略调整，重启 P1；先做 `shm_ring` 原型验证，
> 再按数据决定全量迁移节奏**。这是一份工程取舍记录，不是法律意见。
>
> 本页只记录决策与依据，不含实施进度；实施过程见对应任务的提交与测试证据。

## 1. 决策问题

`control-plane/` 是一次「把实时媒体管线的控制层与数据面从 Python 迁往 Go」的架构迁移的
P0 切片。本页回答：**P1（Go 直接接管进程编排与数据面）是否继续投入，以什么节奏投入**。

## 2. 这个需求原本要实现什么

产品是一个本地实时虚拟主播 / AI 替身系统，四种模式共用一条进程链：

| 模式 | 谁在说 | 画面 | 声音链路 | 延迟目标 |
| --- | --- | --- | --- | --- |
| MIRROR 替身 | 本地用户 | 摄像头 → 换脸 | 麦克风 → RVC → 用户音色 | 说话到出声 ≤ 200ms |
| AVATAR 自主 | 分身自己 | 静态人像 → 口型驱动 | 文本 → LLM → TTS → 用户音色 | 说完到开口 ≈ 1.2s |
| SINGING | 分身唱 | 静态人像 → 口型 | SVC/SVS 歌声转换 | — |
| DUET | 用户与分身 | 换脸 + 口型 | RVC + 歌声 | — |

约束是笔记本显存有限，四种模式分时复用同一张卡，`switch_mode()` 先停旧链路、清队列、
释放 CUDA，再起新链路，切换约 3–6 秒。架构评审记录的技术难点是口型错位、双向漂移
补偿和按播放时刻采样，并留有对照实验（旧实现 −900ms → 新实现 0.0ms）。

迁移的**目标形态**写在
[服务契约](../../backend/contracts/services.json) 的 `lang → target_lang` 字段里：13 个
服务中 6 个要从 Python 迁到 Go——`svc.orchestrator`（进程拉起、模式互斥、崩溃判定）、
`svc.host`（过渡桥接）、`svc.capture`、`svc.audio_in`、`svc.sync`（主时钟）、
`svc.output`（虚拟设备）；5 个 GPU 模型服务（`svc.video` / `svc.audio` / `svc.avatar` /
`svc.dialogue` / `svc.singing`）保持 Python 不动；`svc.api` 与 `svc.gateway` 本来就是或
保持 Go。

配套约束有两条：`svc.sync` 是全链路唯一主时钟（`pts_ns` 派生自单调时钟，接收端禁止
取系统时间）；降级分级为 `fatal` / `degrade_video` / `degrade_audio`。

## 3. 为什么拆成 P0 / P1

Go 无法创建 Python 的 `mp.Queue` / `mp.Value`——那是 Python 运行时对象，只能由 Python
创建后通过 spawn 继承给子服务。因此无法一步到位把 orchestrator 换成 Go。

- **P0（已完成）**：Go 拉起一个极薄的 Python 宿主
  [`services/runtime.py`](../../backend/services/runtime.py)，宿主复用现有 `supervisor.py`
  不改媒体面与模型面，只额外暴露一条语言中立的 JSON-Lines 控制通道（回环 TCP +
  一次性 token 握手）。见 [`internal/proto`](../../control-plane/internal/proto/proto.go)
  与 [`internal/host`](../../control-plane/internal/host/host.go)。
- **P1**：把队列换成 `shm_ring` + 共享内存描述符，消掉 Python 宿主，Go 直接接管编排与
  数据面。契约里 `svc.host` 标了 `transitional: true`，注明 P1 后其职责并入
  `svc.orchestrator`（Go）。

## 4. 事实基线（决策依据，不随结论变化）

| 项 | 事实 |
| --- | --- |
| P0 跨语言通道 | 已实现，有单测，CI job `digital-human-control-plane` 跑 `go test ./...` 与 `go vet ./...` |
| P0 接入启动链路 | 未做。`scripts/start-dev.*` 只起 `uvicorn services.api.main:app`（8766）+ vite（5173） |
| P0 实跑验证（2026-12-09） | `go build` / `go test` / `go vet` / `--dry-run` 全过；`--no-services` 启动成功，契约加载 13 服务/9 主题，Python 宿主回连握手成功；`/api/health`、`/api/config` 返回 200，`set_pitch` 真实改状态，未知端点 404、非法命令 400、错误方法 405、`/api/shutdown` 优雅退出。**未验证**真正拉起 13 服务产出画面 |
| Go HTTP 控制面 | [`internal/api/server.go`](../../control-plane/internal/api/server.go) 复刻了已有的 Python FastAPI 控制面 `services/control/main.py`；两者默认都绑 `127.0.0.1:8765`，同时启动会端口冲突 |
| A-0「连接器是坏的」 | **已修复**。[`libs/queues.py`](../../backend/libs/queues.py) 用 `mp.Queue` + `mp.Value` + 进程内 `deque` 双通道实现，并有[跨进程测试](../../backend/tests/test_ipc_queue.py) |
| `shm_ring`（决策时） | 不存在。`libs/packets.py` 曾有一句指向 `libs.shm_ring` 的注释，但该文件在全部 git 历史里都没出现过。`queues.py` 注释明确写零拷贝共享内存是契约预留项 |
| 原始迁移方案文档 | 不在公开树。代码三处引用「迁移方案 §4.3」，但[导入来源](../current/import-provenance.md)说明公开树只导入 `alt_cunningham@39f1a41` 的过滤快照，历史 Agent 交接记录和机器相关开发报告被有意排除 |
| P1 推进记录（决策时） | 无。相关代码只有两次改名/重组提交（`67d1f9b`、`8264fa9`），无功能演进；无验收证据 |
| 人读契约的状态标注 | 曾把 `svc.capture` / `svc.sync` 误标「P1 已完成」，但 `impl` 仍是 Python 文件、Go 侧无实现；已于 2026-12-09 纠正为「P1 未开始」 |

## 5. 决策变更记录

### 第一次决策（2026-12-09 上午）：终止 P1

依据：迁移的原始技术动机（跨进程连接器坏了）已被 A-0 修复解决；P1 的核心收益
（零拷贝共享内存）被当时实现评估为「开销可接受、非必需」；P1 无方案文档、无验收标准、
无推进记录。结论是保留 P0 代码作参考，不继续投入。

### 第二次决策（2026-12-09 上午，本次）：战略调整，重启 P1

**变更依据**：技术判断不变，但技术栈方向调整为统一 Go，接受重写 4 个在跑数据面服务的
成本。这是对架构方向的战略决策，不是对「pickle 是否够用」的重新评估。

**实施节奏**：不直接全量铺开。先用 `shm_ring` 原型验证零拷贝收益与跨进程语义，拿到
真实基准数据后再决定全量迁移的排期与范围。原因是 P1 原方案文档缺失，契约只给出
`target_lang` 目标，缺少可验收的阶段定义——原型同时承担「补齐技术前提」和「用数据
定义范围」两个作用。

**风险接受**：原型阶段不动现有 4 个服务，生产链路保持 `mp.Queue`；全量迁移前必须
有基准数据、回滚方案和逐服务验收标准，缺一不进入下一阶段。

## 6. 实施路径

| 阶段 | 内容 | 进入下一阶段的条件 |
| --- | --- | --- |
| P1.0 原型 ✅ | `libs/shm_ring.py`：固定槽位共享内存环，队列只传描述符；跨进程正确性测试；与 `mp.Queue` + pickle 的 720p 帧基准对比；Go 侧 `internal/shm` + `cmd/shmprobe` 验证跨语言读取 | 原型测试通过（6/6）；基准数据落盘；跨语言验证通过（1/1）；收益显著（见[证据](../evidence/backend-runtime/shm-ring-bench.md)） |
| P1.1 数据面 | 按基准结果逐个迁移 `svc.capture` / `svc.audio_in` / `svc.sync` / `svc.output` 到 Go | 每个服务单独可回滚，且保持 0.0ms 漂移补偿结果 |
| P1.2 编排 | 消掉 `svc.host`，其职责并入 Go `svc.orchestrator` | Go 编排器能完整管住 13 服务生命周期与模式互斥 |
| P1.3 收尾 | 处理两套控制面同端口问题；更新契约与启动链路 | `start-dev.*` 接入；端到端证据产出画面 |

## 7. 复核与终止条件

以下任一情况出现时，本决策应再次评估：

- 原型基准显示 `shm_ring` 相对 `mp.Queue` 无显著收益，且无法被其他阶段复用；
- 跨进程语义（丢旧不丢新、spawn 兼容、生命周期清理）无法稳定保证；
- 全量迁移会破坏现有 0.0ms 漂移补偿结果且无替代方案；
- 战略方向再次调整。

## 8. 相关文档

- [数字人文档导航](../README.md)
- [当前架构摘要](../current/architecture.md)
- [服务契约](../current/service-contracts.md)
- [架构现状核对](architecture-review.md)
- [数字人路线图](digital-twin-roadmap.md)
- [导入来源](../current/import-provenance.md)
- [许可说明](../../../docs/licensing.md)
